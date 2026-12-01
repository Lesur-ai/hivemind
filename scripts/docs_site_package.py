#!/usr/bin/env python3
"""Package the product documentation site from an exact allowlist of sources.

The tool reads one tree (an exported release tree or a checkout of the public
repository), copies only the files named in ``release/docs-site/sources.toml``
into an isolated build root, builds the site with the hash-locked toolchain,
and writes a deterministic artifact with the identities it was built from.

It refuses, without leaving a partial artifact, when the release identity is
missing or inconsistent, when a file outside the allowlist sits in the docs
directory, when a page is still a skeleton, when a release-bound build still
says the product is unreleased, when the site configuration could make the
generator run unreviewed code, when the built site contains a file that no
allowlisted source or declared generator output accounts for, or when a built
file carries a credential or an operator-local path.

The documentation tree is data. The code and the boundary policy are the
tool's own: in the publication workflow they come from the workflow's commit,
never from the documentation commit being packaged.

It never deploys, pushes or calls a network API. ``identity`` binds a release
to commits without checking anything out, ``build`` writes the artifact,
``verify`` re-checks one against the identity it is asked for, ``preview``
serves one on loopback.
"""

from __future__ import annotations

import argparse
import base64
import bisect
import contextvars
import functools
import hashlib
import html
import html.parser
import http.server
import importlib.metadata
import io
import itertools
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import unicodedata
import xml.parsers.expat
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Sequence
from urllib.parse import unquote_to_bytes, urlsplit

ALLOWLIST_PATH = "release/docs-site/sources.toml"
BOUNDARY_PATH = "release/docs-site/boundary.toml"
TOOL_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MAIN_REF = "refs/remotes/origin/main"
ARTIFACT_NAME = "hivemind-docs-site.tar"
RECEIPT_NAME = "docs-site-receipt.json"
PROVENANCE_NAME = "docs-provenance.json"
SKELETON_MARKER = "doc_status: skeleton"
BINDINGS = ("dry-run", "release")
_SHA = re.compile(r"[0-9a-f]{40}\Z")
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_REF = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]*\Z")
_SEMVER = re.compile(
    r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
    r"(-[0-9A-Za-z-]+(\.[0-9A-Za-z-]+)*)?(\+[0-9A-Za-z-]+(\.[0-9A-Za-z-]+)*)?\Z"
)
_PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s\\;]+)")
_ALLOWLIST_KEYS = {
    "schema_version", "allowlist_id", "site_host", "config", "docs_dir", "version_file",
    "toolchain_pins", "toolchain_lock", "build_excluded", "generated_paths",
    "unreleased_claim_markers", "sources",
}
_BOUNDARY_KEYS = {
    "schema_version", "boundary_id", "allowed_plugins", "allowed_markdown_extensions",
    "local_path_patterns", "secret_rules",
}
# Configuration keys that make the generator execute or inject something the
# allowlist cannot describe.
_FORBIDDEN_CONFIG_KEYS = ("hooks", "INHERIT", "extra_templates", "extra_javascript")
# Unicode dashes fold to an ASCII hyphen so a hyphenated marker cannot hide
# behind a non-breaking hyphen or an en/em dash.
_DASH_FOLD = {code: "-" for code in (
    0x2010, 0x2011, 0x2012, 0x2013, 0x2014, 0x2015, 0x2043, 0x2212, 0x2796, 0xFE58, 0xFE63,
    0xFF0D)}
# The only built files that may be something else than UTF-8 text are the
# images and fonts of `_FILE_FORMATS`, by their name and their first bytes
# together. Everything else that does not decode is refused: an undecodable
# file would otherwise be a file nothing can read for names or paths.
# Compressed content cannot be scanned and has no place in the site.
_COMPRESSED_SUFFIXES = (".gz", ".br", ".zst", ".xz", ".bz2", ".zip", ".tar", ".tgz", ".7z", ".rar")
_COMPRESSED_MAGIC = (b"\x1f\x8b", b"PK\x03\x04", b"PK\x05\x06", b"BZh", b"\xfd7zXZ\x00",
                     b"\x28\xb5\x2f\xfd", b"7z\xbc\xaf\x27\x1c", b"Rar!")
_JSON_SUFFIXES = (".json", ".map")


class PackageError(RuntimeError):
    """A fail-closed refusal that is safe to show to an operator."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


@dataclass(frozen=True)
class Allowlist:
    allowlist_id: str
    site_host: str
    config: str
    docs_dir: str
    version_file: str
    toolchain_pins: str
    toolchain_lock: str
    build_excluded: tuple[str, ...]
    generated_paths: tuple[str, ...]
    unreleased_claim_markers: tuple[str, ...]
    sources: tuple[str, ...]
    sha256: str


@dataclass(frozen=True)
class Boundary:
    boundary_id: str
    allowed_plugins: frozenset[str]
    allowed_markdown_extensions: frozenset[str]
    local_path_patterns: tuple[re.Pattern[str], ...]
    secret_rules: tuple[tuple[str, re.Pattern[str]], ...]
    secret_rules_bytes: tuple[tuple[str, re.Pattern[bytes]], ...]
    sha256: str


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _safe_relative(path: Any, label: str) -> str:
    if (not isinstance(path, str) or not path or path.startswith("/") or "\\" in path
            or unicodedata.normalize("NFC", path) != path
            or any(part in {"", ".", ".."} for part in path.split("/"))
            or any(char in path for char in "*?[]{}")):
        raise PackageError("allowlist", f"{label} is not an exact safe relative path: {path!r}")
    return path


def _str_list(document: dict[str, Any], key: str, code: str = "allowlist") -> tuple[str, ...]:
    value = document.get(key)
    if not isinstance(value, list) or not all(isinstance(item, str) and item for item in value):
        raise PackageError(code, f"{key} must be a list of non-empty strings")
    if len(set(value)) != len(value):
        raise PackageError(code, f"{key} has duplicate entries")
    return tuple(value)


def _strict_toml(path: Path, relative: str, keys: set[str], code: str) -> tuple[dict, bytes]:
    if path.is_symlink() or not path.is_file():
        raise PackageError(code, f"{relative} is missing")
    raw = path.read_bytes()
    try:
        document = tomllib.loads(raw.decode("utf-8", "strict"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise PackageError(code, f"{relative} is not strict UTF-8 TOML") from exc
    unknown, missing = sorted(set(document) - keys), sorted(keys - set(document))
    if unknown or missing:
        raise PackageError(code, f"{relative}: unknown keys {unknown}, missing keys {missing}")
    if document["schema_version"] != 1:
        raise PackageError(code, f"{relative}: schema_version must be exactly 1")
    return document, raw


def load_allowlist(source_root: Path) -> Allowlist:
    document, raw = _strict_toml(
        source_root / ALLOWLIST_PATH, ALLOWLIST_PATH, _ALLOWLIST_KEYS, "allowlist")
    scalars = {}
    for key in ("allowlist_id", "site_host"):
        if not isinstance(document[key], str) or not document[key].strip():
            raise PackageError("allowlist", f"{key} must be a non-empty string")
        scalars[key] = document[key]
    for key in ("config", "docs_dir", "version_file", "toolchain_pins", "toolchain_lock"):
        scalars[key] = _safe_relative(document[key], key)
    sources = _str_list(document, "sources")
    excluded = _str_list(document, "build_excluded")
    prefix = scalars["docs_dir"] + "/"
    for entry in (*sources, *excluded):
        if not _safe_relative(entry, "docs entry").startswith(prefix):
            raise PackageError("allowlist", f"{entry!r} is outside {scalars['docs_dir']}")
    if not sources or list(sources) != sorted(sources, key=lambda item: item.encode("utf-8")):
        raise PackageError("allowlist", "sources must be non-empty and sorted by UTF-8 path")
    if set(sources) & set(excluded):
        raise PackageError("allowlist", "a path is both a source and build-excluded")
    return Allowlist(
        build_excluded=excluded, generated_paths=_str_list(document, "generated_paths"),
        unreleased_claim_markers=_str_list(document, "unreleased_claim_markers"),
        sources=sources, sha256=_sha256(raw), **scalars,
    )


def load_boundary(tool_root: Path | None = None) -> Boundary:
    """The boundary policy of the tool's own tree, never of the tree it packages."""
    root = TOOL_ROOT if tool_root is None else tool_root
    document, raw = _strict_toml(root / BOUNDARY_PATH, BOUNDARY_PATH, _BOUNDARY_KEYS, "boundary")
    rules = document["secret_rules"]
    if (not isinstance(document["boundary_id"], str) or not isinstance(rules, list) or not rules
            or not all(isinstance(rule, dict) and set(rule) == {"id", "pattern"}
                       and isinstance(rule["id"], str) and isinstance(rule["pattern"], str)
                       for rule in rules)):
        raise PackageError("boundary", "secret_rules must be a list of {id, pattern} tables")
    try:
        paths = tuple(re.compile(item, re.IGNORECASE)
                      for item in _str_list(document, "local_path_patterns", "boundary"))
        secrets = tuple((rule["id"], re.compile(rule["pattern"])) for rule in rules)
        # The same rules over raw bytes: word boundaries are then ASCII ones, so
        # a token is found whatever byte follows it, in text or in a binary file.
        raw_secrets = tuple((rule["id"], re.compile(rule["pattern"].encode("ascii")))
                            for rule in rules)
    except (re.error, UnicodeEncodeError) as exc:
        raise PackageError("boundary", f"a boundary pattern does not compile: {exc}") from exc
    if not paths:
        raise PackageError("boundary", "local_path_patterns is empty")
    return Boundary(
        boundary_id=document["boundary_id"],
        allowed_plugins=frozenset(_str_list(document, "allowed_plugins", "boundary")),
        allowed_markdown_extensions=frozenset(
            _str_list(document, "allowed_markdown_extensions", "boundary")),
        local_path_patterns=paths, secret_rules=secrets, secret_rules_bytes=raw_secrets,
        sha256=_sha256(raw))


def load_markers(path: Path) -> tuple[str, ...]:
    """Extra markers supplied at run time; the exported policy names none."""
    document, _raw = _strict_toml(path, path.name, {"schema_version", "markers"}, "boundary")
    return _str_list(document, "markers", "boundary")


def _regular_file(source_root: Path, relative: str) -> bytes:
    path = source_root.joinpath(*relative.split("/"))
    if path.is_symlink() or not path.is_file():
        raise PackageError("sources", f"{relative} is missing or is not a regular file")
    return path.read_bytes()


def read_sources(source_root: Path, allowlist: Allowlist) -> dict[str, bytes]:
    """Return the allowlisted bytes; refuse any other file in the docs directory."""
    docs_root = source_root.joinpath(*allowlist.docs_dir.split("/"))
    if docs_root.is_symlink() or not docs_root.is_dir():
        raise PackageError("sources", f"{allowlist.docs_dir} is missing from the source tree")
    present = set()
    for directory, names, files in os.walk(docs_root, followlinks=False):
        for name in (*names, *files):
            entry = Path(directory, name)
            relative = entry.relative_to(source_root).as_posix()
            if entry.is_symlink():
                raise PackageError("sources", f"{relative} is a symbolic link")
            if entry.is_file():
                present.add(relative)
    unlisted = sorted(present - set(allowlist.sources) - set(allowlist.build_excluded))
    if unlisted:
        raise PackageError(
            "sources", f"files outside the allowlist in {allowlist.docs_dir}: {unlisted}")
    for relative in allowlist.build_excluded:
        _regular_file(source_root, relative)
    return {relative: _regular_file(source_root, relative) for relative in allowlist.sources}


def _normalize(text: str) -> str:
    return " ".join(text.casefold().split())


def scan_pages(allowlist: Allowlist, sources: dict[str, bytes]) -> list[dict[str, str]]:
    """Refuse skeleton pages; return the unreleased-product claims still present."""
    skeletons, claims = [], []
    markers = [(marker, _normalize(marker)) for marker in allowlist.unreleased_claim_markers]
    if not all(needle for _marker, needle in markers):
        # Such a marker would match nothing and be skipped without a word.
        raise PackageError("allowlist", "an unreleased-claim marker is empty once normalized")
    for relative, data in sources.items():
        if not relative.endswith(".md"):
            continue
        try:
            text = data.decode("utf-8", "strict")
        except UnicodeDecodeError as exc:
            raise PackageError("sources", f"{relative} is not UTF-8") from exc
        if any(line.rstrip() == SKELETON_MARKER for line in text.splitlines()):
            skeletons.append(relative)
        normalized = _normalize(text)
        claims.extend({"path": relative, "marker": marker}
                      for marker, needle in markers if needle in normalized)
    if skeletons:
        raise PackageError("skeleton", f"pages still carry `{SKELETON_MARKER}`: {skeletons}")
    return claims


def _load_config(data: bytes) -> dict[str, Any]:
    try:
        import yaml  # provided by the documentation toolchain
    except ImportError as exc:
        raise PackageError("toolchain", "PyYAML from the locked toolchain is required") from exc
    try:
        config = yaml.safe_load(data.decode("utf-8", "strict"))
    except (UnicodeDecodeError, yaml.YAMLError) as exc:
        raise PackageError("config", "the site configuration is not plain safe YAML") from exc
    if not isinstance(config, dict):
        raise PackageError("config", "the site configuration must be a mapping")
    return config


def _names(value: Any, label: str) -> set[str]:
    """Names in a configuration list whose items are strings or one-key mappings."""
    if value is None:
        return set()
    names = set()
    for item in value if isinstance(value, list) else [None]:
        if isinstance(item, dict) and len(item) == 1:
            item = next(iter(item))
        if not isinstance(item, str):
            raise PackageError("config", f"{label} must be a list of names")
        names.add(item)
    return names


def check_config(config: dict[str, Any], allowlist: Allowlist, boundary: Boundary,
                 product_version: str) -> str:
    """Bind the configuration to the host and version; keep it from running code."""
    site_url = config.get("site_url")
    parts = urlsplit(site_url if isinstance(site_url, str) else "")
    if (parts.scheme != "https" or parts.netloc != allowlist.site_host
            or parts.path != "/" or parts.query or parts.fragment):
        raise PackageError(
            "config", f"site_url must be https://{allowlist.site_host}/, got {site_url!r}")
    if config.get("docs_dir") != allowlist.docs_dir:
        raise PackageError("config", f"docs_dir must be {allowlist.docs_dir!r}")
    if config.get("use_directory_urls", True) is not True:
        raise PackageError("config", "use_directory_urls must stay enabled")
    forbidden = [key for key in _FORBIDDEN_CONFIG_KEYS if config.get(key)]
    theme = config.get("theme")
    if isinstance(theme, dict) and theme.get("custom_dir"):
        forbidden.append("theme.custom_dir")
    if forbidden:
        raise PackageError("config", f"the site configuration may not set {forbidden}")
    for key, allowed in (("plugins", boundary.allowed_plugins),
                         ("markdown_extensions", boundary.allowed_markdown_extensions)):
        extra = sorted(_names(config.get(key), key) - allowed)
        if extra:
            raise PackageError("config", f"{key} outside the boundary policy: {extra}")
    styles = _names(config.get("extra_css"), "extra_css")
    unlisted = sorted(item for item in styles
                      if f"{allowlist.docs_dir}/{item}" not in allowlist.sources)
    if unlisted:
        raise PackageError("config", f"extra_css outside the allowlist: {unlisted}")
    extra = config.get("extra")
    declared = extra.get("product_version") if isinstance(extra, dict) else None
    if str(declared) != product_version:
        raise PackageError(
            "identity",
            f"extra.product_version is {declared!r}, expected {product_version!r}")
    return site_url


def check_release_format(*, product_tag: Any, product_sha: Any, docs_sha: Any,
                         main_ref: Any = DEFAULT_MAIN_REF) -> str:
    """Refuse anything that is not an exact release identity; return the version."""
    if not isinstance(product_tag, str) or not product_tag.startswith("v"):
        raise PackageError("identity", f"tag {product_tag!r} is not v<version>")
    match = _SEMVER.match(product_tag[1:])
    if not match or product_tag[1:].startswith("0.0.0"):
        raise PackageError("identity", f"tag {product_tag!r} does not name a release")
    if match.group(4) or match.group(6):
        raise PackageError("identity", "the site documents stable releases only")
    for label, value in (("product commit", product_sha), ("docs commit", docs_sha)):
        if not isinstance(value, str) or not _SHA.match(value):
            raise PackageError("identity", f"{label} must be a full 40-character commit id")
    if not isinstance(main_ref, str) or not _REF.match(main_ref):
        raise PackageError("identity", f"main ref {main_ref!r} is not a plain ref or commit")
    return product_tag[1:]


def check_expected_digest(expected_site_sha256: str | None) -> None:
    if expected_site_sha256 is not None and not _DIGEST.match(expected_site_sha256):
        raise PackageError("identity", "the expected site digest must be 64 lowercase hex digits")


def check_declared_identity(*, binding: str, product_version: str, product_tag: str | None,
                            product_sha: str | None, docs_sha: str | None,
                            version_file: bytes) -> None:
    if binding not in BINDINGS:
        raise PackageError("identity", f"binding must be one of {BINDINGS}")
    if not _SEMVER.match(product_version or "") or product_version.startswith("0.0.0"):
        raise PackageError("identity", f"product version {product_version!r} is not a release")
    recorded = version_file.decode("utf-8", "replace").strip()
    if recorded != product_version:
        raise PackageError(
            "identity", f"VERSION is {recorded!r}, expected {product_version!r}")
    git_identity = (product_tag, product_sha, docs_sha)
    if binding == "dry-run":
        if any(value is not None for value in git_identity):
            raise PackageError("identity", "a dry run cannot carry a release tag or commit")
        return
    if any(value is None for value in git_identity):
        raise PackageError(
            "identity", "a release needs the product tag, its commit and the docs commit")
    if check_release_format(product_tag=product_tag, product_sha=product_sha,
                            docs_sha=docs_sha) != product_version:
        raise PackageError(
            "identity", f"tag {product_tag!r} does not match version {product_version!r}")


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    environment = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    environment.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
                       GIT_NO_REPLACE_OBJECTS="1", GIT_NO_LAZY_FETCH="1",
                       GIT_OPTIONAL_LOCKS="0", LC_ALL="C")
    return subprocess.run(["git", "-C", os.fspath(repo), *args], env=environment,
                          capture_output=True, text=True, check=False)


def check_release_commits(repo: Path, *, product_tag: str, product_sha: str, docs_sha: str,
                          main_ref: str = DEFAULT_MAIN_REF) -> int:
    """Bind tag, release commit and docs commit from the object database alone.

    Nothing is checked out and nothing of the documentation commit is read or
    run: this is what must hold before its tree is materialized. Returns the
    documentation commit time.
    """
    check_release_format(product_tag=product_tag, product_sha=product_sha, docs_sha=docs_sha,
                         main_ref=main_ref)

    def resolved(revision: str, label: str) -> str:
        result = _git(repo, "rev-parse", "--verify", "--quiet", "--end-of-options",
                      f"{revision}^{{commit}}")
        if result.returncode != 0:
            raise PackageError("identity", f"{label} {revision!r} does not resolve to a commit")
        return result.stdout.strip()

    def ancestor(older: str, newer: str) -> bool:
        return _git(repo, "merge-base", "--is-ancestor", older, newer).returncode == 0

    if resolved(f"refs/tags/{product_tag}", "release tag") != product_sha:
        raise PackageError(
            "identity", f"tag {product_tag} does not resolve to the expected product commit")
    if resolved(docs_sha, "docs commit") != docs_sha:
        raise PackageError("identity", "the docs commit is not a commit of this repository")
    if not ancestor(product_sha, docs_sha):
        raise PackageError("identity", "the docs commit does not contain the product release")
    if not ancestor(docs_sha, resolved(main_ref, "main ref")):
        raise PackageError("identity", f"the docs commit is not reachable from {main_ref}")
    return int(_git(repo, "show", "-s", "--format=%ct", docs_sha).stdout.strip())


def check_git_identity(source_root: Path, *, product_tag: str, product_sha: str,
                       docs_sha: str, main_ref: str) -> int:
    """The tree being packaged is exactly the bound documentation commit."""
    epoch = check_release_commits(source_root, product_tag=product_tag, product_sha=product_sha,
                                  docs_sha=docs_sha, main_ref=main_ref)
    top = _git(source_root, "rev-parse", "--show-toplevel")
    if top.returncode != 0 or Path(top.stdout.strip()).resolve() != source_root.resolve():
        raise PackageError("identity", "a release build needs the repository root as source")
    head = _git(source_root, "rev-parse", "--verify", "--quiet", "HEAD^{commit}")
    if head.returncode != 0 or head.stdout.strip() != docs_sha:
        raise PackageError("identity", "the checked-out commit is not the reviewed docs commit")
    status = _git(source_root, "status", "--porcelain", "--untracked-files=all", "--ignored")
    if status.returncode != 0 or status.stdout.strip():
        raise PackageError("identity", "the checkout differs from the reviewed docs commit")
    return epoch


def _installed_version(name: str) -> str | None:
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return None


def check_toolchain(pins: bytes, lock: bytes,
                    installed_version: Callable[[str], str | None]) -> dict[str, str]:
    """The pins must be in the lock and the running environment must match it."""

    def parse(data: bytes) -> dict[str, str]:
        found: dict[str, str] = {}
        for line in data.decode("utf-8", "strict").splitlines():
            match = _PIN.match(line)
            if match:
                found[match.group(1).lower().replace("_", "-")] = match.group(2)
        return found

    pinned, locked = parse(pins), parse(lock)
    if not pinned or b"--hash=sha256:" not in lock:
        raise PackageError("toolchain", "the toolchain pins or the hashed lock are empty")
    drift = {name: (version, locked.get(name)) for name, version in pinned.items()
             if locked.get(name) != version}
    if drift:
        raise PackageError("toolchain", f"pins and lock disagree: {drift}")
    for name, version in locked.items():
        running = installed_version(name)
        if running is None and name in pinned:
            raise PackageError("toolchain", f"{name} is not installed in this environment")
        if running is not None and running != version:
            raise PackageError(
                "toolchain", f"{name} {running} is installed, the lock says {version}")
    return {name: locked[name] for name in sorted(pinned)}


def mkdocs_builder(build_root: Path, site_dir: Path, epoch: int) -> None:
    """Run the locked generator on the isolated build root, offline and strict."""
    environment = {key: os.environ[key] for key in ("PATH", "HOME", "SYSTEMROOT", "TMPDIR")
                   if key in os.environ}
    environment.update(SOURCE_DATE_EPOCH=str(epoch), PYTHONHASHSEED="0", TZ="UTC",
                       PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1")
    # -P and -s keep the build root and the user site off the import path: only
    # the locked environment can supply code to the generator.
    result = subprocess.run(
        [sys.executable, "-P", "-s", "-m", "mkdocs", "build", "--strict", "--clean",
         "--config-file", os.fspath(build_root / "mkdocs.yml"),
         "--site-dir", os.fspath(site_dir)],
        cwd=build_root, env=environment, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        detail = (result.stdout + result.stderr).strip()[-2000:]
        raise PackageError("build", f"the strict site build failed:\n{detail}")


def _page_output(relative_to_docs: str) -> str:
    stem = relative_to_docs[:-3]
    if stem == "index" or stem.endswith("/index"):
        return stem + ".html"
    return stem + "/index.html"


def _check_member_name(name: str) -> None:
    """A site path is plain NFC text: no control character, no odd separator."""
    try:
        name.encode("utf-8", "strict")
        plain = (unicodedata.normalize("NFC", name) == name and "\\" not in name
                 and not name.startswith("/")
                 and all(part not in {"", ".", ".."} for part in name.split("/"))
                 and not any(unicodedata.category(char).startswith("C") for char in name))
    except UnicodeEncodeError:
        plain = False
    if not plain:
        raise PackageError("site", f"unsafe file name in the site: {name!r}")


def _site_files(site_dir: Path) -> dict[str, Path]:
    found = {}
    for directory, names, files in os.walk(site_dir, followlinks=False):
        for name in (*names, *files):
            entry = Path(directory, name)
            if entry.is_symlink():
                raise PackageError("site", f"the built site contains a symbolic link: {name}")
            if entry.is_file():
                relative = entry.relative_to(site_dir).as_posix()
                _check_member_name(relative)
                found[relative] = entry
            elif not entry.is_dir():
                raise PackageError("site", f"the built site contains a special file: {name}")
    return found


def verify_site(site_dir: Path, allowlist: Allowlist, sources: dict[str, bytes], *,
                site_url: str, product_version: str, local_roots: Sequence[Path],
                packaged: bool = False) -> None:
    """Every built file must come from an allowlisted source or a declared output."""
    prefix = allowlist.docs_dir + "/"
    stamped = {"CNAME", PROVENANCE_NAME} if packaged else set()
    if not packaged:
        # A compressed copy whose bytes depend on the local zlib would make the
        # artifact digest platform-specific; sitemap.xml stays.
        (site_dir / "sitemap.xml.gz").unlink(missing_ok=True)
    built = _site_files(site_dir)
    pages = {_page_output(path[len(prefix):]) for path in sources if path.endswith(".md")}
    assets = {path[len(prefix):]: data for path, data in sources.items()
              if not path.endswith(".md")}
    exact = {item for item in allowlist.generated_paths if not item.endswith("/")} | stamped
    prefixes = tuple(item for item in allowlist.generated_paths if item.endswith("/"))
    required = (pages | set(assets) | stamped
                | {"404.html", "sitemap.xml", "search/search_index.json"})
    missing = sorted(required - set(built))
    if missing:
        raise PackageError("site", f"the built site lacks expected files: {missing}")
    unexpected = sorted(
        path for path in built
        if path not in pages and path not in assets and path not in exact
        and not path.startswith(prefixes))
    if unexpected:
        raise PackageError("site", f"built files no allowlisted source explains: {unexpected}")
    for relative, data in assets.items():
        if built[relative].read_bytes() != data:
            raise PackageError("site", f"asset {relative} differs from its allowlisted source")
    home = built["index.html"].read_text(encoding="utf-8")
    if f'<link rel="canonical" href="{site_url}"' not in home:
        raise PackageError("site", f"the home page is not canonical at {site_url}")
    if product_version not in home:
        raise PackageError("site", f"the home page does not show version {product_version}")
    sitemap = built["sitemap.xml"].read_text(encoding="utf-8")
    locations = re.findall(r"<loc>([^<]*)</loc>", sitemap)
    if not locations or any(not item.startswith(site_url) for item in locations):
        raise PackageError("site", f"the sitemap has an entry outside {site_url}")
    try:
        index = json.loads(built["search/search_index.json"].read_text(encoding="utf-8"))
        documents = {str(item["location"]) for item in index["docs"]}
    except (ValueError, KeyError, TypeError) as exc:
        raise PackageError("site", "the search index is unreadable") from exc
    for page in sorted(pages):
        location = page[: -len("index.html")]
        if not any(item == location or item.startswith(location + "#") for item in documents):
            raise PackageError("site", f"the search index does not cover {page}")
    needles = [os.fspath(root).encode("utf-8") for root in local_roots]
    for relative, path in built.items():
        data = path.read_bytes()
        if any(needle in data for needle in needles):
            raise PackageError("site", f"{relative} embeds a local build path")


# ── Reading a built file the way its readers can ──────────────────────────────
#
# What is scanned is never the value a structural parser built: such a parser
# may drop, reorder or reinterpret content that stays in the published bytes
# (a repeated JSON key keeps one value). The views below are the stored text,
# what in-place decoding of each standard escape form makes of it, and what a
# markup tokenizer reads in it, composed to a fixed depth. Every view is added
# to the others, none replaces one: where two readers disagree, both readings
# are scanned. A structural parse is kept for one purpose only, to refuse a
# file (JSON that does not parse or repeats a key, XML that is not well formed).
#
# No limit in this section skips content in silence. Past a limit the content
# is read all the same, or the file is refused, or the limit is the one of the
# format's own grammar and a real reader stops there too. The one exception is
# the depth of composition below, which the runbook states as a residual.
_DECODE_DEPTH = 3


# Bytes become text in one character set, UTF-8, and byte for byte next to it.
# A web reader can apply many others (a `charset` parameter, a `<meta
# charset>`, a byte order mark, a guess, the default of its locale); they have
# invisible characters and shift sequences of their own, and none of them is
# emulated here. So wherever a browser makes something out of bytes the file
# carries, those bytes are accepted only for what the gate can recognise: an
# image or a font of a closed list, by its signature and its declared type
# together, or UTF-8 text. Anything else refuses the file, and wherever a
# character set is declared it must be UTF-8.


class _Unreadable(Exception):
    """The file cannot be read with confidence: it is refused, whatever it holds."""


@dataclass
class _Reading:
    """The file being read: why it is refused, and where the reading stands."""

    reasons: set[str]
    # Whether the values the tokenizers find are checked as the values they
    # are. Not in a reading the gate made by rewriting the text (bytes decoded
    # in place, tags taken out by an expression, the escapes of one language
    # read in another): its values are not what any reader holds. The check
    # that needs no value, `_check_bodies`, does not depend on this.
    checking: bool = True
    depth: int = 0
    seen: set[str] = field(default_factory=set)
    # What the documents embedded in the file read as: scanned like the rest.
    embedded: dict[str, None] = field(default_factory=dict)
    # The file is a script or a source map: see `_check_plain_bodies`.
    code: bool = False


# A reader that refuses still returns what it read: a refusal never replaces a
# finding.
_reading: contextvars.ContextVar[_Reading | None] = contextvars.ContextVar(
    "reading", default=None)


def _refuse(reason: str) -> None:
    state = _reading.get()
    if state is None:  # no file is being read: nothing could carry the refusal
        raise _Unreadable(reason)
    state.reasons.add(reason)


# Control characters that are not white space, and DEL. In UTF-8 text they
# show nothing; to another character set they are data (the zero bytes of
# UTF-16) or a change of state (the escape sequences of ISO-2022-JP).
_CONTROL_BYTES = re.compile(rb"[\x00-\x08\x0b\x0e-\x1f\x7f]")
# A character set named for a document: a `charset` parameter or attribute, a
# style sheet's `@charset`, an XML encoding declaration. Looked for in every
# reading of the file, so that a declaration inside an embedded document counts,
# and one written in a string of a script once its escapes are read.
_CHARSET = re.compile(
    r"""(?i)(?:\bcharset\s*+=\s*+|@charset\s++|<\?xml\b[^>]*?\bencoding\s*+=\s*+)["']?+\s*+"""
    r"""(?P<label>[A-Za-z0-9._:+-]*+)""")
# In a reading where the label is still behind an escape or a reference there
# is no label to read; the reading in which a reader sees it has it plain.
_UTF8_LABELS = frozenset({"utf-8", "utf8"})
# A `data:` address, wherever a value can hold one: at its start, in a list of
# candidates, inside `url(...)`, after `url=`. The character before it is not
# one a scheme is written with, so `metadata:` is not an address; nor an
# underscore, which no scheme has and nothing splits a value on (`pg_data:`,
# the key of a volume in a page about installing, is not an address either).
_DATA_ADDRESS = re.compile(r"(?i)(?<![A-Za-z0-9+._-])data:")
# How a reader decides that a body is base64, from the Fetch standard's
# data: URL processor: the type, up to the first comma, stripped of white
# space, ends with `;`, spaces and `base64`. By then the URL parser has
# removed tabs and line breaks and percent-encoded every other control
# character, so only a space may stand around the word: `;base64\f,` is a
# type `...;base64%0C` and a plain body (the eighth review's attacker, with
# Node's fetch).
_BASE64_FLAG = re.compile(r"(?i);[ ]*+base64[ ]*+\Z")
# The images and fonts an address may hold: the type it must declare for each.
# Closed: a body is one of these by its first bytes and its declared type
# together, or it is text. Neither the signature nor the type decides alone.
_BINARY_FORMATS = {
    "png": ("image/png",), "jpeg": ("image/jpeg",), "gif": ("image/gif",),
    "webp": ("image/webp",), "avif": ("image/avif",),
    "ico": ("image/x-icon", "image/vnd.microsoft.icon"),
    "woff": ("font/woff", "application/font-woff"), "woff2": ("font/woff2",),
}
_BINARY_TYPES = frozenset(kind for kinds in _BINARY_FORMATS.values() for kind in kinds)
# The same for the files of the site that may be something else than text.
_FILE_FORMATS = {
    ".png": "png", ".jpg": "jpeg", ".jpeg": "jpeg", ".gif": "gif", ".webp": "webp",
    ".avif": "avif", ".ico": "ico", ".woff": "woff", ".woff2": "woff2", ".ttf": "ttf",
    ".otf": "otf", ".eot": "eot",
}


def _signature(data: bytes) -> str | None:
    """The image or font format these bytes start as, if any."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if data[4:12] in (b"ftypavif", b"ftypavis"):
        return "avif"
    if data.startswith(b"\x00\x00\x01\x00"):
        return "ico"
    if data.startswith(b"wOFF"):
        return "woff"
    if data.startswith(b"wOF2"):
        return "woff2"
    return None


def _file_signature(data: bytes) -> str | None:
    """The same, with the font formats only a file of the site may be."""
    kind = _signature(data)
    if kind is not None:
        return kind
    if data.startswith((b"\x00\x01\x00\x00", b"true", b"ttcf")):
        return "ttf"
    if data.startswith(b"OTTO"):
        return "otf"
    return "eot" if data[34:36] == b"LP" else None


def _declares_utf8(metadata: str) -> bool:
    """Whether the metadata of an address names UTF-8, as a browser reads it:
    the first `charset` parameter, written without a space before `=`."""
    for parameter in metadata.split(";")[1:]:
        name, _equals, value = parameter.partition("=")
        if name.lstrip(" \t\r\n\f").lower() == "charset":
            return value.strip(" \t\r\n\f").strip('"').lower() in _UTF8_LABELS
    return False


def _check_body(data: bytes, media: str, metadata: str, document: bool,
                prefix: bool = False) -> None:
    """The rule for the bytes an address carries, whoever would load them:

    - an image or a font, when the first bytes are the signature of a format
      of the closed list and the declared type is that format's;
    - otherwise text, which must be UTF-8 without control characters, and
      must say `charset=utf-8` as soon as it is not ASCII when `document` is
      set (an attribute, where a browser may guess a character set);
    - refused in any other case, a declared image without its signature
      included.

    A text body is a document of its own: it is read as one, for the names
    it shows (an SVG image may build its text from entities) and for the
    addresses it holds in its turn.
    """
    kind = _signature(data)
    if kind is not None or media in _BINARY_TYPES:
        if kind is None or media not in _BINARY_FORMATS[kind]:
            _refuse("a data address holds a body that is not the image or font it declares")
        return
    if prefix:
        # What a reader that cuts the address short takes: the cut may fall
        # inside a character, which is no reason to refuse the rest.
        data = _without_cut_character(data)
    try:
        body = data.decode("utf-8", "strict")
    except UnicodeDecodeError:
        _refuse("a data address does not hold UTF-8 text")
        return
    if _CONTROL_BYTES.search(data):
        _refuse("a data address holds a control character")
    if document and not data.isascii() and not _declares_utf8(metadata):
        _refuse("a data address holds text that is not ASCII and does not declare UTF-8")
    _embedded(body)


def _media(metadata: str) -> str:
    return metadata.partition(";")[0].strip(" \t\r\n\f").lower()


# ── What a reader loads from a `data:` address ───────────────────────────────
#
# Whether a body is base64 or plain, and which bytes it holds, is decided the
# way a browser decides it, by two published algorithms, not by an expression
# of the gate's: the URL parser (WHATWG URL) and the data: URL processor
# (Fetch). Each step below is one of theirs:
#
# - the parser removes tabs and line breaks anywhere, and strips control
#   characters and spaces at both ends; it percent-encodes every other
#   control character and every character outside ASCII, which the
#   processor decodes again, so the body holds their UTF-8 bytes;
# - the fragment, from the first `#`, is not part of the address;
# - the type runs to the first comma; with spaces stripped, it ends with
#   `;base64` or it does not (`_BASE64_FLAG`);
# - a base64 body is percent-decoded and then decoded by the forgiving
#   base64 decoder, which fails rather than read a part (`_strict_base64`):
#   a reader that fails loads nothing.
#
# A style sheet adds one step before the parser: it turns a form feed into a
# line break, which the parser then removes. So an address in a style sheet
# is read with form feeds removed too, and an address the gate cannot place
# is read both ways.
_URL_REMOVED = {ord(char): None for char in "\t\n\r"}
_SHEET_URL_REMOVED = {ord(char): None for char in "\t\n\r\f"}
_URL_ENDS = "".join(map(chr, range(0x21)))
_ASCII_SPACE = " \t\n\f\r"


@dataclass(frozen=True)
class _Loaded:
    """What a reader makes of one `data:` address."""

    metadata: str  # the type and its parameters, the base64 flag taken off
    base64: bool
    data: bytes | None  # None: the body says base64 and is not; nothing loads


def _strict_base64(data: bytes) -> bytes | None:
    """The forgiving base64 decoder of the Infra standard: white space is
    dropped, padding is optional, and anything else that is not base64 makes
    it fail. It never reads a part of a body."""
    text = data.decode("latin-1").translate({ord(char): None for char in _ASCII_SPACE})
    if len(text) % 4 == 0:
        text = text[:-2] if text.endswith("==") else text.removesuffix("=")
    if len(text) % 4 == 1 or not _BASE64_ALPHABET.fullmatch(text):
        return None
    return base64.b64decode(text + "=" * (-len(text) % 4))


_BASE64_ALPHABET = re.compile(r"[A-Za-z0-9+/]*")


def _data_url(address: str) -> _Loaded | None:
    """The data: URL processor of the Fetch standard, on what follows the
    scheme of an address the URL parser has already read (tabs and line
    breaks removed). None when there is no comma: nothing loads."""
    address = address.partition("#")[0]
    metadata, comma, body = address.partition(",")
    if not comma:
        return None
    # Percent-encoded by the parser, decoded by the processor: a character
    # outside ASCII or a control character stands for its UTF-8 bytes.
    data = unquote_to_bytes(body)
    flag = _BASE64_FLAG.search(metadata)
    if flag is None:
        return _Loaded(metadata, False, data)
    return _Loaded(metadata[:flag.start()], True, _strict_base64(data))


def _without_cut_character(data: bytes) -> bytes:
    """The bytes without a UTF-8 character that a cut left incomplete."""
    for back in range(1, min(4, len(data)) + 1):
        byte = data[-back]
        if byte < 0x80:
            return data
        if byte >= 0xC0:  # the first byte of the last character
            size = 2 if byte < 0xE0 else 3 if byte < 0xF0 else 4
            return data[:-back] if size > back else data
    return data


_BASE64_RUN = re.compile(r"(?:[A-Za-z0-9+/_ \t\n\f\r=-]|%[0-9a-fA-F]{2})*")
_PADDED = re.compile(r"[^=]*=+")


def _base64_parts(body: str, unbounded: bool) -> list[str]:
    """Where a base64 body, as written, may end short of what follows its
    comma: at white space, in a list of candidates (`srcset`); and, when
    nothing says where the address ends (no value holds it, or it does not
    start the value), as far as the base64 alphabet and percent-encoding run,
    or at the end of its padding, past which no body decodes. Each is a
    reading some reader may make; a reader that takes more than the body
    fails and loads nothing. An empty part is no reading of a body that is
    not empty."""
    words = body.split(None, 1)
    parts = [words[0] if words else ""]
    if unbounded:
        run = _BASE64_RUN.match(body).group(0)
        padded = _PADDED.match(run)
        parts += [run, padded.group(0) if padded else run]
    return [part for part in dict.fromkeys(parts) if part and part != body]


def _addresses_in_value(value: str) -> list[tuple[_Loaded, bool]]:
    """What a reader loads from each `data:` address in a value, and whether
    it is a part only. An address that starts the value ends with it (`src`,
    `href`, a string, a `url(...)`) or at white space (`srcset`); one that
    stands further in has no end the value gives, and is read as text with no
    holder is (`_base64_parts`). For a plain body a part adds nothing to the
    whole, of which it is the start."""
    found: list[tuple[_Loaded, bool]] = []
    # Tabs and line breaks removed as the parser does; and, where a value
    # holds several addresses, a line break may be all that stands between
    # two of them, which only the reading that keeps it as a space shows.
    for text in dict.fromkeys((value.translate(_URL_REMOVED), value.translate(_URL_SPACED))):
        for start in _DATA_ADDRESS.finditer(text):
            whole = _data_url(text[start.end():].rstrip(_URL_ENDS))
            if whole is None:
                continue
            found.append((whole, False))
            if whole.base64:
                body = text[start.end():].partition("#")[0].partition(",")[2].rstrip(_URL_ENDS)
                unbounded = bool(text[:start.start()].strip(_URL_ENDS))
                for part in _base64_parts(body, unbounded):
                    found.append((_Loaded(whole.metadata, True,
                                          _strict_base64(unquote_to_bytes(part))), True))
    return found


def _check_addresses(text: str, document: bool) -> None:
    """Check a value that is known to be one: an attribute, a string or a
    `url(...)` of a style sheet. Every `data:` address in it is held to
    `_check_body`, with the bytes a reader loads from it (`_data_url`).

    A browser makes something of such an address without any script: a
    document, an image, a font, a style sheet. What it makes depends on the
    element, on the declared type and on what it sniffs, and an SVG image is
    XML text that may be UTF-16; so no element and no type is trusted to make
    the body harmless. A body that says base64 and that no reader can decode
    loads nothing, and is refused all the same: the gate does not accept in
    silence what it cannot read.
    """
    state = _reading.get()
    if state is not None and not state.checking:
        return
    unreadable = loaded = False
    for address, part in _addresses_in_value(text):
        if address.data is None:
            unreadable = True
            continue
        loaded = True
        _check_body(address.data, _media(address.metadata), address.metadata, document,
                    prefix=part)
    if unreadable and not loaded:
        _refuse("a data address says base64 and does not hold base64")


# ── The same rule, wherever an address is written ─────────────────────────────
#
# The check above knows where a value starts and ends because a tokenizer said
# so. A tokenizer written here can be wrong about what a browser takes for a
# value (`u\rl(` is `url(` to a style sheet). So the rule is also applied
# without asking what holds the address or whether anything would load it: to
# every reading of every text, comments and shown text included.
#
# - A base64 body is found by the flag that ends its type, `;base64,`, and
#   runs as far as its alphabet does, or to its first white space. It is
#   held to the whole rule, and refused when neither of these decodes.
# - A plain body has no end of its own but its fragment. What can be said
#   without one is said of everything that follows the comma up to the first
#   `#`, which is at least the body: no percent-encoded byte there may be a
#   control character or fail to be UTF-8 (the text around is UTF-8 already,
#   the file was refused otherwise); a declared image or font starts with its
#   signature; and if what follows starts as an XML document, that document
#   is read, up to where it stops being one, for the names it builds and the
#   addresses it holds.
#
# Two clauses of the rule need the exact value and stay with the tokenizers:
# a control character written by an escape of the holder itself (a reference
# in an attribute, a backslash escape in a style sheet), and the declaration
# of UTF-8 asked of text that is not ASCII in an attribute.
_BASE64_BODIES = re.compile(
    r"(?i);[ ]*+base64[ ]*+,(?P<payload>(?:[A-Za-z0-9+/_ \t\r\n\f=-]|%[0-9a-fA-F]{2})*+)")
_PERCENT_RUNS = re.compile(r"(?:%[0-9a-fA-F]{2})+")
# What may stand right after an address that ends there: the end of a quoted
# value, a parenthesis, white space, a tag, a fragment, an escaped quote.
_BODY_ENDS = frozenset(["", " ", "\t", "\n", "\r", "\f", '"', "'", "`", ")", "<", ">", "#", "\\"])
# Enough percent-encoded characters to hold the longest signature.
_SIGNATURE_SPAN = 48


def _check_bodies(view: str, rewritten: bool, plain: bool = True) -> None:
    """Hold every `data:` body in this reading to the rule, whatever holds it.

    `rewritten` says the reading is one a decoder of the gate made: the first
    bytes of a plain image may have been decoded and rewritten in it, so a
    declared image is no longer refused for lacking them there (it was where
    it stood encoded) and is held to the rule for text instead. Without
    `plain`, the reading is one in which a base64 body was decoded in place:
    it stands there after its metadata as if it were plain, which it is not.
    """
    # The text as it stands, where a line break may be where a body ends and
    # a form feed is not white space (an attribute); and the text without
    # tabs, line breaks and form feeds, as a style sheet hands it to the URL
    # parser (`;ba\nse64,`). The parser's own reading, form feeds kept, adds
    # no refusal to these two: where it reads a plain body after `;base64\f,`
    # the text as it stands reads one too, and where that body holds bytes
    # that are not text, the other reading finds no base64 in it.
    for text in dict.fromkeys((view, view.translate(_SHEET_URL_REMOVED))):
        _check_base64_bodies(text)
        if plain:
            _check_plain_bodies(text, rewritten)


def _check_base64_bodies(text: str) -> None:
    for flag in _BASE64_BODIES.finditer(text):
        # The type, when the address is written in this reading: from the
        # nearest `data:` that no comma separates from the flag. Without one
        # the body declares nothing, and must then be ASCII text.
        metadata = ""
        for start in _DATA_ADDRESS.finditer(text, text.rfind(",", 0, flag.start()) + 1,
                                            flag.start()):
            metadata = text[start.end():flag.start()].strip(" ")
        payload = flag.group("payload")
        if not payload and text[flag.end():flag.end() + 1] not in _BODY_ENDS:
            # Nothing of the base64 alphabet follows the comma, and what does
            # is not where an address ends: no reader decodes it, and an empty
            # body is not what this one holds.
            _refuse("a data address says base64 and does not hold base64")
            continue
        # The body runs as far as its alphabet does, white space included, or
        # stops short of it (`_base64_parts`). Each reading that decodes is
        # held to the rule; if none does, no reader loads anything that this
        # reading shows, and the file is refused rather than read in part.
        loaded = False
        for text_part, part in ((payload, False),
                                *((piece, True) for piece in _base64_parts(payload, True))):
            decoded = _strict_base64(unquote_to_bytes(text_part))
            if decoded is not None:
                loaded = True
                _check_body(decoded, _media(metadata), metadata, document=False, prefix=part)
        if not loaded:
            _refuse("a data address says base64 and does not hold base64")


def _check_plain_bodies(text: str, rewritten: bool) -> None:
    starts = [start.end() for start in _DATA_ADDRESS.finditer(text)]
    if not starts:
        return
    # In a script, `data:{a,b}` is the key of an object and `x%1e3` a
    # remainder: the theme's own bundle holds both, and would be refused for
    # the second standing after the first. So in a file that is a script or a
    # source map the percent-encoded bytes after a plain address are read
    # (decoded for names, and as the XML document they may start) and not
    # held to the rule for text. A browser makes nothing of an address
    # written there unless a script hands it over; what a script builds is
    # out of reach in any case. A base64 body is held to the whole rule there
    # as everywhere: it has an end of its own.
    state = _reading.get()
    code = state is not None and state.code
    # Where the percent-encoded bytes stand that are not UTF-8, and those
    # that hold a control character: a plain body that reaches them has them.
    not_text: list[int] = []
    control: list[int] = []
    for run in _PERCENT_RUNS.finditer(text):
        data = bytes.fromhex(run.group(0).replace("%", ""))
        if _CONTROL_BYTES.search(data):
            control.append(run.start())
        try:
            data.decode("utf-8", "strict")
        except UnicodeDecodeError:
            not_text.append(run.start())

    def between(positions: list[int], low: int, high: int) -> bool:
        index = bisect.bisect_right(positions, low)
        return index < len(positions) and positions[index] < high

    for start in starts:
        comma = text.find(",", start)
        if comma < 0:
            break  # no body, here or further
        end = text.find("#", comma)  # the fragment is not loaded
        end = len(text) if end < 0 else end
        if "#" in text[start:comma]:
            continue  # the comma is in the fragment: nothing loads
        metadata = text[start:comma]
        if _BASE64_FLAG.search(metadata):
            continue  # held to the whole rule above
        media = _media(metadata)
        kind = _signature(unquote_to_bytes(text[comma + 1:min(end, comma + 1 + _SIGNATURE_SPAN)]))
        if kind is not None and media in _BINARY_FORMATS[kind]:
            continue
        if kind is not None or (media in _BINARY_TYPES and not rewritten):
            _refuse("a data address holds a body that is not the image or font it declares")
            continue
        if between(not_text, comma, end) and not code:
            _refuse("a data address does not hold UTF-8 text")
        if between(control, comma, end) and not code:
            _refuse("a data address holds a control character")
        _embedded_start(_address_bytes(text[:end], comma + 1))


def _address_bytes(text: str, at: int) -> Iterator[bytes]:
    """What follows an address, percent-decoded, a piece at a time."""
    size = 4096
    while at < len(text):
        end = at + size
        while end < len(text) and "%" in text[end - 2:end]:
            end += 1  # an escape is never cut
        yield unquote_to_bytes(text[at:end])
        at, size = end, size * 16


def _embedded_start(pieces: Iterator[bytes]) -> None:
    """Read these bytes, what follows a plain address or the first word of a
    base64 body, as the XML document they may start with (an SVG image), up
    to where they stop being one."""
    head = next(pieces, b"")
    if not head.lstrip(b" \t\r\n").startswith((b"<", b"\xef\xbb\xbf", b"\xff\xfe", b"\xfe\xff")):
        return  # no XML reader reads anything in it
    state = _reading.get()
    assert state is not None  # set by `_decoded_views`, the only caller
    checking, state.checking = state.checking, True
    try:
        try:
            readings = _as_xml(itertools.chain((head,), pieces), partial=True)
        except _Unreadable as exc:
            _refuse(str(exc))
            return
        key = "\x00start\x00" + "\x00".join(readings)
        if not any(readings) or key in state.seen:
            return
        state.seen.add(key)
        if state.depth >= _DECODE_DEPTH:
            _refuse("data addresses are nested deeper than the gate reads")
            return
        state.depth += 1
        try:
            state.embedded.update(dict.fromkeys(_decoded_views(readings, state.reasons)))
        finally:
            state.depth -= 1
    finally:
        state.checking = checking


# ── The values of a style sheet ───────────────────────────────────────────────
_CSS_NEWLINES = re.compile(r"\r\n?|\f")
_CSS_HEX = re.compile(r"[0-9a-fA-F]{1,6}")
_CSS_NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
_CSS_PLAIN_NAME = re.compile(r"[A-Za-z0-9_-]+")
_CSS_SPACE = " \t\n"
_CSS_NOT_PRINTED = frozenset(map(chr, (*range(0x09), 0x0B, *range(0x0E, 0x20), 0x7F)))
# Two points on which the readers of a style sheet do not agree, each read
# both ways. A `u+` followed by a hexadecimal digit or `?` starts a range of
# code points for the tokenizers that still have that token, and is a name
# followed by a number for the specification, so `u+1e3url(` holds a `url(`
# for the first and a dimension for the second. And the characters outside
# ASCII that may stand in a name were all of them, then a list: a no-break
# space before `url(` is part of a longer name for one reader and stands
# alone for the other.
_CSS_RANGE = re.compile(r"[uU]\+(?=[0-9a-fA-F?])[0-9a-fA-F]{0,6}")
_CSS_RANGE_END = re.compile(r"-[0-9a-fA-F]{1,6}")
_CSS_DISPUTED = re.compile(
    "[\x80-\xb6\xb8-\xbf\xd7\xf7\u037e\u2000-\u200b\u200e-\u203e\u2041-\u206f"
    "\u2190-\u2bff\u2ff0-\u3000\ud800-\uf8ff\ufdd0-\ufdef\ufffe\uffff]")


def _sheet_values(sheet: str, ranges: bool = False, listed: bool = False) -> Iterator[str]:
    """The strings and the unquoted `url(...)` of a style sheet, with their
    escapes read: every value a style sheet can load an address from.

    This is the tokenizer of CSS Syntax Level 3 (section 4), not an
    expression that looks for `url(`. A name is compared after its escapes
    are read, as the specification compares it, so `u\\rl(`, `\\75rl(` and
    `URL(` are the same function; and what is not a value is consumed by the
    same rules, so that a quote in a name (`a\\"`), a hash, a dimension or an
    at-keyword never moves where the next string or comment starts. No name
    other than `url` is compared: a string is a value whatever function or
    rule it stands in. A string ended by a line break and a `url(` that is
    not well formed load nothing; they are returned all the same, the second
    with everything up to its closing parenthesis.

    `ranges` and `listed` choose the reading on the two disputed points above.
    """
    text = _CSS_NEWLINES.sub("\n", sheet).replace("\x00", "\ufffd")
    end = len(text)

    def escape_at(at: int) -> bool:
        return text[at] == "\\" and text[at + 1:at + 2] != "\n"

    def escaped(at: int) -> tuple[str, int]:
        """The character an escape stands for; `at` is past the backslash."""
        if at >= end:
            return "\ufffd", at
        digits = _CSS_HEX.match(text, at)
        if digits is None:
            return text[at], at + 1
        value, at = int(digits.group(0), 16), digits.end()
        if text[at:at + 1] in ("\n", " ", "\t"):
            at += 1
        valid = 0 < value <= 0x10FFFF and not 0xD800 <= value <= 0xDFFF
        return (chr(value) if valid else "\ufffd"), at

    def name_start(char: str) -> bool:
        if char.isascii():
            return char.isalpha() or char == "_"
        return not (listed and _CSS_DISPUTED.match(char))

    def starts_name(at: int) -> bool:
        first = text[at:at + 1]
        if first == "-":
            second = text[at + 1:at + 2]
            return (name_start(second) or second == "-"
                    or (second == "\\" and escape_at(at + 1)))
        return name_start(first) or (first == "\\" and escape_at(at))

    def name(at: int) -> tuple[str, int]:
        read: list[str] = []
        while at < end:
            plain = _CSS_PLAIN_NAME.match(text, at)
            if plain is not None:
                read.append(plain.group(0))
                at = plain.end()
            elif text[at] == "\\" and escape_at(at):
                char, at = escaped(at + 1)
                read.append(char)
            elif not text[at].isascii() and name_start(text[at]):
                read.append(text[at])
                at += 1
            else:
                break
        return "".join(read), at

    def string(at: int, quote: str) -> tuple[str, int]:
        read: list[str] = []
        while at < end:
            char = text[at]
            if char == quote:
                return "".join(read), at + 1
            if char == "\n":
                break  # a bad string: it ends here, the line break is read next
            if char != "\\":
                read.append(char)
                at += 1
            elif at + 1 >= end:
                at += 1
            elif text[at + 1] == "\n":
                at += 2  # the string goes on on the next line
            else:
                char, at = escaped(at + 1)
                read.append(char)
        return "".join(read), at

    def address(at: int) -> tuple[str, int]:
        """An unquoted address; `at` is past `url(` and its white space."""
        read: list[str] = []
        while at < end:
            char = text[at]
            if char == ")":
                return "".join(read), at + 1
            if char in _CSS_SPACE:
                while at < end and text[at] in _CSS_SPACE:
                    at += 1
                if at >= end or text[at] == ")":
                    return "".join(read), at + 1
                read.append(" ")
                break
            if char in "\"'(" or char in _CSS_NOT_PRINTED:
                break
            if char != "\\":
                read.append(char)
                at += 1
            elif escape_at(at):
                char, at = escaped(at + 1)
                read.append(char)
            else:
                break
        while at < end and text[at] != ")":  # the rest of a bad address
            char, at = escaped(at + 1) if escape_at(at) else (text[at], at + 1)
            read.append(char)
        return "".join(read), at + 1

    at = 0
    while at < end:
        char = text[at]
        if text.startswith("/*", at):
            close = text.find("*/", at + 2)
            at = end if close < 0 else close + 2
        elif char in "\"'":
            value, at = string(at + 1, char)
            yield value
        elif char == "#":
            follows = text[at + 1:at + 2]
            named = (name_start(follows) or follows == "-" or (follows.isascii() and follows.isdigit())
                     or (follows == "\\" and escape_at(at + 1)))
            at = name(at + 1)[1] if named else at + 1
        elif char == "@":
            at = name(at + 1)[1] if starts_name(at + 1) else at + 1
        elif (number := _CSS_NUMBER.match(text, at)) is not None:
            at = number.end()
            if starts_name(at):
                at = name(at)[1]  # the unit of a dimension
        elif text.startswith(("-->", "<!--"), at):
            at += 3 if char == "-" else 4
        elif ranges and (span := _CSS_RANGE.match(text, at)) is not None:
            at = span.end()
            digits = at - span.start() - 2
            marks = 0
            while digits + marks < 6 and text[at:at + 1] == "?":
                at, marks = at + 1, marks + 1
            if not marks and (more := _CSS_RANGE_END.match(text, at)) is not None:
                at = more.end()
        elif starts_name(at):
            called, at = name(at)
            if text[at:at + 1] != "(":
                continue
            at += 1
            if called.lower() != "url":
                continue
            while text[at:at + 1] in ("\n", " ", "\t") and text[at + 1:at + 2] in ("\n", " ", "\t"):
                at += 1
            if text[at:at + 1] in ("\"", "'") or (
                    text[at:at + 1] in ("\n", " ", "\t") and text[at + 1:at + 2] in ("\"", "'")):
                continue  # a function: the string in it is read as any other
            while at < end and text[at] in _CSS_SPACE:
                at += 1
            value, at = address(at)
            yield value
        else:
            at += 1


def _check_sheet(text: str) -> None:
    """Check the addresses of a style sheet: each string and each `url(...)`
    is a value of its own, read with its escapes as the sheet's reader reads
    them (`dat\61:` is `data:`), exactly as long as it is."""
    state = _reading.get()
    if state is not None and not state.checking:
        return
    for value in _sheet_readings(text):
        if value:
            _check_addresses(value, document=False)


def _sheet_readings(text: str) -> list[str]:
    """The values of a style sheet in every reading its readers make of it:
    each disputed point read both ways where it occurs. The readings do not
    contain one another: where one takes `u+a` for a range, `url(+'s'` is a
    bad address holding `+'s'`; where the other does not, it is a function
    `aurl(` and a string `s`."""
    values: dict[str, None] = {}
    for ranges in (False, True) if _CSS_RANGE.search(text) else (False,):
        for listed in (False, True) if _CSS_DISPUTED.search(text) else (False,):
            values.update(dict.fromkeys(_sheet_values(text, ranges, listed)))
    return list(values)


def _embedded(text: str) -> None:
    """Read a text carried by an address as the document or style sheet it is."""
    state = _reading.get()
    if state is None:
        state = _Reading(set())
        outside = _reading.set(state)
        try:
            _embedded(text)
        finally:
            _reading.reset(outside)
        if state.reasons:
            raise _Unreadable(sorted(state.reasons)[0])
        return
    if text in state.seen:
        return
    state.seen.add(text)
    if state.depth >= _DECODE_DEPTH:
        _refuse("data addresses are nested deeper than the gate reads")
        return
    checking, state.depth = state.checking, state.depth + 1
    try:
        seeds = [text]
        state.checking = True
        try:
            seeds += _as_xml(text.encode("utf-8", "surrogatepass"))
        except _Unreadable as exc:
            _refuse(str(exc))
        except xml.parsers.expat.ExpatError as exc:
            if _XML_PROLOG.match(text) or exc.code not in _NOT_XML:
                _refuse("markup does not parse as XML")
        state.embedded.update(dict.fromkeys(
            _decoded_views(seeds, state.reasons, sheet=True)))
    finally:
        state.checking, state.depth = checking, state.depth - 1


# Kept next to the tokenizer below: a reader that is not a browser (a text
# search, a careless extractor) sees tags and comments this simply.
_ELEMENT_TAGS = re.compile(r"</?[A-Za-z][^<>]*>")
_COMMENTS = re.compile(r"<!--.*?-->", re.DOTALL)
# The body of a base64 data URI, recognised by the flag that ends its
# metadata: `;base64,`, in any case, with the spaces the URL rules allow.
# Nothing before the flag is read, so no scheme spelling, media type or
# metadata length can keep a body from being decoded (a bound on that
# length skipped the body in silence). White space in the body is dropped
# before decoding. A percent-encoded body is read in two steps, by the
# percent form below and then by this one. Every quantifier is possessive:
# the expression reads each character once.
_BASE64_FORM = re.compile(
    r"(?P<data>;[ ]*+[bB][aA][sS][eE]64[ \t\r\n\f]*+,)"
    r"(?P<payload>[A-Za-z0-9+/_ \t\r\n\f-]++={0,2})")
_SHARED_FORMS = (
    # HTML and XML character references, numeric and named, with or without
    # `;`, of any length: which names exist is left to the standard table.
    r"(?P<reference>&(?:#[0-9]++;?|#[xX][0-9a-fA-F]++;?|[A-Za-z][A-Za-z0-9]*+;?))"
    # Percent-encoding, a run at a time so multi-byte characters decode whole.
    r"|(?P<percent>(?:%[0-9a-fA-F]{2})++)"
)
# Backslash escapes mean different things to a script and to a style sheet
# (`\150` is `h` to one and U+0150 to the other), so each family has its pass.
# A legacy octal escape is at most three digits and at most `\377`: `\561` is
# `.` followed by `1`. `\u{...}` takes any number of digits.
_SCRIPT_ESCAPE = (r"(?P<escape>\\(?:u\{[0-9a-fA-F]+\}|u[0-9a-fA-F]{4}|x[0-9a-fA-F]{2}"
                  r"|[0-3][0-7]{0,2}|[4-7][0-7]?|\r\n|.))")
_SCRIPT_FORMS = re.compile(_SHARED_FORMS + "|" + _SCRIPT_ESCAPE, re.DOTALL)
_SCRIPT_ESCAPES = re.compile(_SCRIPT_ESCAPE, re.DOTALL)
# One white space ends a hexadecimal escape in a style sheet, and a carriage
# return followed by a line feed is one white space.
_STYLE_ESCAPE = r"(?P<escape>\\(?:[0-9a-fA-F]{1,6}(?P<end>\r\n|[ \t\r\n\f])?|\r\n|.))"
_STYLE_FORMS = re.compile(_SHARED_FORMS + "|" + _STYLE_ESCAPE, re.DOTALL)
_STYLE_ESCAPES = re.compile(_STYLE_ESCAPE, re.DOTALL)
# Two strings next to each other are one string to a style sheet (`content:
# "a" "b"`). Between them the grammar allows white space and comments only, so
# this expression is that grammar; applied outside a string it joins too much,
# which costs nothing: the view is one more, not a replacement.
# Possessive throughout: a comment is read once and never re-read by backtracking.
_STRING_GAP = re.compile(r"""["'](?:[ \t\r\n\f]++|/\*(?:[^*]++|\*(?!/))*+\*/)*+["']""")
_NUMERIC_REFERENCES = re.compile(r"&#(?:[0-9]++|[xX][0-9a-fA-F]++);?")
_SURROGATES = re.compile("[\ud800-\udfff]")
# Code points a renderer shows nothing for (Unicode Default_Ignorable_Code_Point):
# the format characters, and the ones that are letters or marks to the character
# database: the combining grapheme joiner, the Hangul fillers, variation selectors.
# With them, the C0 and C1 control characters that are not white space: an XML
# file may carry them as numeric references, a script as escapes.
_IGNORABLE = re.compile(
    "[\\x00-\\x08\\x0e-\\x1b\\x7f-\\x84\\x86-\\x9f\u00ad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180b-\u180f\u200b-\u200f\u202a-\u202e"
    "\u2060-\u206f\u3164\ufe00-\ufe0f\ufeff\uffa0\ufff0-\ufff8\U0001bca0-\U0001bca3"
    "\U0001d173-\U0001d17a\U000e0000-\U000e0fff]")
_SIMPLE_ESCAPES = {"b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t", "v": "\v"}
_WHITE_SPACE = {ord(char): None for char in " \t\r\n\f"}
# A URL loses its tabs and line breaks before it is read.
_URL_DROPPED = {ord(char): None for char in "\t\r\n"}
_URL_SPACED = {ord(char): " " for char in "\t\r\n"}
# Between two values taken out of markup: they are not one text to any reader.
_ITEM_GAP = " \n"
_UNRENDERED = ("script", "style")
_WORDS = re.compile(r"\S+")
# A word cut by element boundaries is read between every two of its cuts,
# whatever their distance; a file is refused when these readings add up to
# more than the limit.
_PIECES_LIMIT = 4 * 1024 * 1024
# Served as XML whatever is inside: such a file must be XML. Any other file
# is read as XML too when it is XML; the list only decides what is refused.
_XML_SUFFIXES = (".svg", ".xml", ".xhtml", ".xht", ".xsl", ".xslt", ".rss", ".atom", ".rdf",
                 ".mml")
# Expat's errors that say "these bytes are not XML": every XML reader stops on
# them too. Any other failure is a limit of this reader and refuses the file.
_NOT_XML = frozenset({*range(2, 18), 20, 27, 28, 29, 30, 31, 32, 38, 39, 40})
_XML_PROLOG = re.compile(r"\ufeff?\s*<\?xml[\s?]")


def _code_point(value: int) -> str:
    return chr(value) if 0 < value <= 0x10FFFF else "\ufffd"


def _percent_decoded(text: str) -> str:
    data = bytes.fromhex(text.replace("%", ""))
    try:
        return data.decode("utf-8", "strict")
    except UnicodeDecodeError:
        # Byte for byte, and not to be decoded a second time: these bytes are
        # not text, and a `%` among them is not the start of an escape.
        return data.decode("latin-1").replace("%", "\uff05")


def _forgiving_base64(payload: str) -> bytes:
    """The bytes of a base64 body, as a reader that forgives white space and
    padding gets them. It cannot fail on the characters the expression lets
    through; if it ever did, the error refuses the file."""
    payload = payload.translate(_WHITE_SPACE).replace("-", "+").replace("_", "/").rstrip("=")
    if len(payload) % 4 == 1:  # one character too many to be a body: text that followed
        payload = payload[:-1]
    return base64.b64decode(payload + "=" * (-len(payload) % 4), validate=True)


def _dereferenced(match: re.Match[str]) -> str:
    """A character reference as a browser reads it."""
    reference = match.group(0)
    decoded = html.unescape(reference)
    if decoded:
        return decoded
    # The standard library drops a reference to a control character or to a
    # noncharacter; a browser keeps the character, and a control character is
    # what another character set shifts on.
    digits = reference[2:].rstrip(";")
    return chr(int(digits[1:], 16) if digits[:1] in "xX" else int(digits))


def _with_dropped_references(text: str) -> str:
    """The markup with the references the standard tokenizer would drop written
    as the characters they are, so that it reads them as a browser does."""
    return _NUMERIC_REFERENCES.sub(
        lambda match: match.group(0) if html.unescape(match.group(0)) else _dereferenced(match),
        text)


def _decode_body(match: re.Match[str]) -> str:
    payload = match.group("payload")
    # White space inside the body is dropped by the reader of the address,
    # and it is also where a body simply ends: both readings, side by side.
    # Each is read as UTF-8 text when it is, and byte for byte in any case.
    first = payload.split(None, 1)
    readings: dict[str, None] = {}
    for data in (_forgiving_base64(first[0]) if first else b"", _forgiving_base64(payload)):
        try:
            readings[data.decode("utf-8", "strict")] = None
        except UnicodeDecodeError:
            pass
        readings[data.decode("latin-1")] = None
    # The flag goes with the encoding: what is left reads as the same
    # address with a plain body, and is not taken for base64 a second time.
    return "," + " ".join(filter(None, readings))


def _decode_shared(match: re.Match[str]) -> str | None:
    if match.group("reference") is not None:
        return _dereferenced(match)
    if match.group("percent") is not None:
        return _percent_decoded(match.group(0))
    return None


def _decode_script_form(match: re.Match[str]) -> str:
    shared = _decode_shared(match) if match.re is _SCRIPT_FORMS else None
    if shared is not None:
        return shared
    body = match.group(0)[1:]
    if len(body) > 1 and body[0] == "u":
        return _code_point(int(body.strip("u{}"), 16))
    if len(body) > 1 and body[0] == "x":
        return _code_point(int(body[1:], 16))
    if body[0] in "01234567":
        return chr(int(body, 8))
    if body[0] in "\r\n":
        return ""  # a line continuation
    return _SIMPLE_ESCAPES.get(body, body)


def _decode_style_form(match: re.Match[str], keep_end: bool = False) -> str:
    shared = _decode_shared(match) if match.re is _STYLE_FORMS else None
    if shared is not None:
        return shared
    body = match.group(0)[1:]
    if body[0] in "0123456789abcdefABCDEF":
        # A style sheet swallows one white space after a hexadecimal escape.
        # The second reading keeps it, so that a token ending in an escape is
        # not glued to the word that follows and lost to a word boundary.
        end = (match.group("end") or "") if keep_end else ""
        value = int(body.strip(" \t\r\n\f"), 16)
        return ("\ufffd" if 0xD800 <= value <= 0xDFFF else _code_point(value)) + end
    return "" if body[0] in "\r\n" else body


def _pair_surrogates(text: str) -> str:
    """`\\ud83d\\ude00` is one character to its reader."""
    if not _SURROGATES.search(text):
        return text
    return text.encode("utf-16", "surrogatepass").decode("utf-16", "replace")


def _as_decoded_bodies(text: str) -> str:
    """Each base64 body decoded where it stands, the rest untouched."""
    return _BASE64_FORM.sub(_decode_body, text)


def _as_script(text: str) -> str:
    return _pair_surrogates(_SCRIPT_FORMS.sub(_decode_script_form, text))


def _as_script_string(text: str) -> str:
    """Backslash escapes alone: the string a script holds before it is used as markup.

    `_as_script` also decodes references, and `&quot;` decoded too early closes
    an attribute a tokenizer would have read through.
    """
    return _pair_surrogates(_SCRIPT_ESCAPES.sub(_decode_script_form, text))


def _as_address(text: str) -> str:
    """Percent-encoding alone, for the same reason: the body of a `data:` page."""
    return _PERCENT_RUNS.sub(lambda run: _percent_decoded(run.group(0)), text)


def _as_style(text: str) -> str:
    return _STYLE_FORMS.sub(_decode_style_form, text)


def _as_style_spaced(text: str) -> str:
    return _STYLE_FORMS.sub(functools.partial(_decode_style_form, keep_end=True), text)


def _as_joined_strings(text: str) -> str:
    return _STRING_GAP.sub("", text)


def _without_ignorables(text: str) -> str:
    """The text as it shows: a character that is never drawn does not split a word."""
    return _IGNORABLE.sub("", text)


def _without_tags(text: str) -> str:
    """The text with what looks like a tag taken out, quotes ignored."""
    return _ELEMENT_TAGS.sub("", text)


def _without_comments(text: str) -> str:
    """The text with `<!-- -->` taken out wherever it stands."""
    return _COMMENTS.sub("", text)


class _MarkupReader(html.parser.HTMLParser):
    """Markup as a browser tokenises it.

    The standard library tokenizer follows the HTML tokenization rules for the
    cases a regular expression gets wrong: an attribute value in quotes may hold
    `<` and `>`; a comment ends at `-->` or `--!>` and an empty one at `>`;
    `</`, `<!` and `<?` not followed by what the grammar expects open a comment
    that ends at the next `>`; the content of `script` and `style` is raw text
    up to their own end tag.
    """

    def __init__(self, cdata_sections: bool) -> None:
        super().__init__(convert_charrefs=True)
        # A CDATA section is text inside SVG and MathML, and a comment ending
        # at the first `>` anywhere else. Which applies depends on the tree a
        # browser builds, so the file is read once each way.
        self._set_support_cdata(cdata_sections)
        self.text: list[str] = []
        self.items: list[str] = []
        self.asides: list[str] = []
        self.cuts: list[int] = []
        self._length = 0
        self._raw: list[str] = []
        self._sheet = False

    def _flush(self) -> None:
        if self._raw:
            content = "".join(self._raw)
            self.items.append(content)
            if self._sheet:
                _check_sheet(content)
            _read_again(content)
            self._raw.clear()

    def _shown(self, data: str) -> None:
        self.text.append(data)
        self._length += len(data)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        # Whatever the element and the attribute: `src`, `srcset`, `poster`,
        # `style`, `href` and the others are not told apart, none is exempt.
        for _name, value in attrs:
            if value:
                self.items.append(value)
                _check_addresses(value, document=True)
                _check_sheet(value)  # `style="background:url(...)"`
                _read_again(value)  # `srcdoc="<img src=...>"`
        self.cuts.append(self._length)

    def handle_endtag(self, tag: str) -> None:
        self._flush()
        self.cuts.append(self._length)

    def handle_data(self, data: str) -> None:
        # What a page shows is its text nodes one after the other; the content
        # of a script or a style block is read, by its own reader, on its own.
        if self.cdata_elem in _UNRENDERED:
            self._raw.append(data)
            self._sheet = self.cdata_elem == "style"
        else:
            # The text of `title` and `textarea` too, which is markup again
            # inside SVG or MathML: shown text is read again as markup.
            self._shown(data)

    def handle_comment(self, data: str) -> None:
        self.asides.append(data)
        _read_again(data)  # where a comment ends is not agreed on by every reader

    # In a page `<?...>` is a comment too; the XML reader has its own view of
    # a processing instruction.
    handle_decl = handle_pi = handle_comment

    def unknown_decl(self, data: str) -> None:
        self._shown(data.removeprefix("CDATA["))

    def readings(self, text: str) -> list[str]:
        self.feed(text)
        self.close()
        self._flush()
        if self.rawdata:
            raise ValueError("markup left untokenised")
        return _readings(self.text, self.cuts, self.asides, self.items)


def _pieces(text: str, cuts: list[int]) -> str:
    """Each word an element boundary falls in, between every two of its boundaries.

    Whether a tag breaks a word depends on the element and on its style: `a<b>
    </b>b` is one word and `<td>a</td><td>b</td>` is two. The text nodes put
    end to end read every tag as joining, which glues a word to its neighbour
    in the next cell and hides it from a rule that wants a word boundary. So a
    word that contains boundaries is also read from each of them to each other
    one: every reading in which some of its tags break and the tags between
    them join.
    """
    inside = sorted(set(cuts))
    pieces: list[str] = []
    size = index = 0
    for word in _WORDS.finditer(text) if inside else ():
        start, end = word.span()
        while index < len(inside) and inside[index] <= start:
            index += 1
        last = index
        while last < len(inside) and inside[last] < end:
            last += 1
        if last == index:
            continue
        points = [start, *inside[index:last], end]
        index = last
        for first, begin in enumerate(points):
            pieces.extend(text[begin:finish] for finish in points[first + 1:])
            size += sum(finish - begin for finish in points[first + 1:])
            if size > _PIECES_LIMIT:
                raise _Unreadable("markup cannot be tokenised")
    return "\n".join(pieces)


def _readings(text: list[str], cuts: list[int], asides: list[str],
              items: list[str]) -> list[str]:
    """The text nodes as one text, the words that elements cut, the other
    values, and the same values read as addresses."""
    shown = "".join(text)
    values = _ITEM_GAP.join(items)
    return [shown, _pieces(shown, cuts), _ITEM_GAP.join(asides), values,
            values.translate(_URL_DROPPED)]


def _read_again(value: str) -> None:
    """Read one value the tokenizer took out of markup as the markup it may be
    in its turn, for the values it holds: an attribute may be a document
    (`srcdoc`), and what stands in a `script` or a `title` is markup again
    inside SVG. Each value is read on its own. The readings below also put
    the values end to end, for names; read that way, a value that opens a tag
    and does not close it takes the next ones with it.
    """
    state = _reading.get()
    if "<" not in value or state is None or not state.checking:
        return
    try:
        _as_markup(value)
    except _Unreadable as exc:
        _refuse(str(exc))
    except Exception:  # noqa: BLE001 - any tokenizer failure refuses the file
        _refuse("markup cannot be tokenised")


def _as_markup(text: str) -> list[str]:
    """What a browser reads in the text: shown text, then attribute values,
    comments, declarations and the content of script and style elements."""
    text = _with_dropped_references(text)
    readings = _MarkupReader(True).readings(text)
    # Without this exact marker the two passes are the same pass: the flag
    # changes nothing else in the tokenizer.
    if "<![CDATA[" in text:
        readings += _MarkupReader(False).readings(text)
    return readings


def _as_xml(raw: bytes | Iterable[bytes], partial: bool = False) -> list[str]:
    """The same readings by an XML processor, entities of the document expanded.

    Raises an expat error when the bytes are not well-formed XML, and refuses
    the file when it uses an entity that the document does not itself define.
    With `partial`, the bytes come a piece at a time and may be XML only at
    their start: what was read up to the error is returned.
    """
    text: list[str] = []
    items: list[str] = []
    asides: list[str] = []
    cuts: list[int] = []
    undefined: list[str] = []

    length = 0

    sheets: list[list[str]] = []

    def shown(data: str) -> None:
        nonlocal length
        text.append(data)
        length += len(data)
        if sheets:
            sheets[-1].append(data)

    def start(name: str, attributes: dict[str, str]) -> None:
        for value in attributes.values():
            items.append(value)
            _check_addresses(value, document=True)
            _check_sheet(value)
        if name.rpartition(":")[2].lower() == "style":
            sheets.append([])
        cuts.append(length)

    def end(name: str) -> None:
        if name.rpartition(":")[2].lower() == "style" and sheets:
            _check_sheet("".join(sheets.pop()))
        cuts.append(length)

    def instruction(target: str, data: str) -> None:
        items.append(f"{target} {data}")
        _check_addresses(data, document=True)
        _check_sheet(data)

    parser = xml.parsers.expat.ParserCreate()
    parser.buffer_text = not partial  # nothing read may wait in a buffer at the error
    parser.CharacterDataHandler = shown
    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.CommentHandler = asides.append
    parser.ProcessingInstructionHandler = instruction
    parser.EntityDeclHandler = lambda *declared: items.append(declared[2] or "")
    parser.SkippedEntityHandler = lambda name, _parameter: undefined.append(name)
    parser.ExternalEntityRefHandler = lambda *_reference: 0  # never fetched: an error
    try:
        if isinstance(raw, bytes):
            parser.Parse(raw, True)
        else:
            for piece in raw:
                parser.Parse(piece, False)
            parser.Parse(b"", True)
    except xml.parsers.expat.ExpatError:
        if not partial:
            raise
    if undefined:
        raise _Unreadable("markup does not parse as XML")
    return _readings(text, cuts, asides, items)


_DECODERS = (_as_decoded_bodies, _as_script, _as_script_string, _as_address, _as_style,
             _as_style_spaced, _as_joined_strings, _without_ignorables, _without_tags,
             _without_comments)
# What the tokenizers read in the file is read again, at each depth, as the
# markup or style sheet it may be, and its values are checked as values:
# shown text and comments included, whether or not a browser would parse them
# a second time. A decoder is different: it rewrites the whole text by the
# rules of one language, whatever language the text is in, for the sake of
# finding names. Script escapes read in a style sheet make a control character
# of `\3c`, which is `<` there; bytes decoded in place stand after a type that
# no longer describes them. The values of such a text are not checked as
# values. One decoding is exempt from this: the escapes of a script string in
# a file that is a script or JSON, after which the text is what the script
# holds (the search index holds markup that way).
_BROWSER_DECODERS = (_as_script_string,)
_SCRIPT_SUFFIXES = (".js", ".mjs", ".json")
_CODE_SUFFIXES = (".js", ".mjs", ".map")


def _decoded_views(seeds: Sequence[str], problems: set[str], markup: bool = True,
                   sheet: bool = False, script: bool = False) -> list[str]:
    """The texts and every reading of them by up to three nested decodings.

    A reader that fails on a text does not leave it unread in silence: the
    reason goes to `problems`, and the file is refused. With `sheet`, the
    texts are a style sheet: its addresses are checked as in a `style`
    element. With `script`, the texts are a script or JSON.
    """
    state = _reading.get()
    outside = None
    if state is None or state.reasons is not problems:
        state = _Reading(problems)
        outside = _reading.set(state)
    views = dict.fromkeys(seeds)
    frontier = list(views)
    # Readings whose values are not checked as values (see above), and
    # readings in which a base64 body was decoded in place: there the body
    # stands after its metadata as if it were plain. It was held to the rule
    # where it stood encoded, and is read as a document of its own from there.
    # A base64 body is looked for in those readings too: the decoded text may
    # end in a flag that what follows it in the file completes.
    loose: set[str] = set()
    bodies: set[str] = set()
    browser = _BROWSER_DECODERS if script else ()

    def read(view: str, values: bool, plain: bool) -> None:
        checking = state.checking
        try:
            _check_bodies(view, rewritten=not values, plain=plain)
            if values and sheet:
                state.checking = True
                _check_sheet(view)
        except Exception:  # noqa: BLE001 - whatever fails, the file is refused
            problems.add("content cannot be decoded")
        finally:
            state.checking = checking

    def tokenised(view: str) -> list[str]:
        state.checking = view not in loose
        try:
            return _as_markup(view)
        except _Unreadable as exc:
            problems.add(str(exc))
        except Exception:  # noqa: BLE001 - any tokenizer failure refuses the file
            problems.add("markup cannot be tokenised")
        return []

    try:
        for view in frontier:
            read(view, values=True, plain=True)
        for _depth in range(_DECODE_DEPTH):
            fresh = []
            for view in frontier:
                decodings: list[tuple[str, bool, bool]] = []
                for decode in _DECODERS:
                    try:
                        decoded = decode(view)
                    except Exception:  # noqa: BLE001 - whatever fails, the file is refused
                        problems.add("content cannot be decoded")
                        continue
                    decodings.append((decoded, view in loose or decode not in browser,
                                      view in bodies or decode is _as_decoded_bodies))
                if markup:
                    decodings += [(reading, view in loose, view in bodies)
                                  for reading in tokenised(view)]
                for decoded, is_loose, is_body in decodings:
                    if decoded not in views:
                        views[decoded] = None
                        fresh.append(decoded)
                        if is_loose:
                            loose.add(decoded)
                        if is_body:
                            bodies.add(decoded)
                        read(decoded, values=not is_loose, plain=not is_body)
                        continue
                    # Reached again, by a way that asks more of it.
                    if decoded in bodies and not is_body:
                        bodies.discard(decoded)
                        read(decoded, values=False, plain=True)
                    if decoded in loose and not is_loose:
                        loose.discard(decoded)
                        read(decoded, values=True, plain=decoded not in bodies)
                        if markup and decoded not in fresh:
                            tokenised(decoded)
            frontier = fresh
    finally:
        state.checking = True
        if outside is not None:
            _reading.reset(outside)
    return list(views)


class _DuplicateKey(ValueError):
    pass


def _no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    keys = [key for key, _value in pairs]
    if len(keys) != len(set(keys)):
        raise _DuplicateKey("duplicate key")
    return dict(pairs)


def _file_problems(relative: str, raw: bytes) -> tuple[str, list[str], bool]:
    """The file as text, the reasons it may not be published as it is, and
    whether it is text at all."""
    problems = []
    lowered = relative.lower()
    suffix = os.path.splitext(lowered)[1]
    readable = True
    if lowered.endswith(_COMPRESSED_SUFFIXES) or raw.startswith(_COMPRESSED_MAGIC):
        problems.append("compressed content cannot be scanned")
    binary = suffix in _FILE_FORMATS and _file_signature(raw) == _FILE_FORMATS[suffix]
    if suffix in _FILE_FORMATS and not binary:
        # The name alone does not make a file an image: without the first
        # bytes of its format it is read, and must hold, as text does.
        problems.append("an image or font file does not start as its format does")
    try:
        text = raw.decode("utf-8", "strict")
    except UnicodeDecodeError:
        if not binary:
            problems.append("text output is not valid UTF-8")
        text = raw.decode("latin-1")  # byte for byte: nothing in it is skipped
    if binary:
        readable = False  # an image or a font: bytes, with no markup reader
    elif _CONTROL_BYTES.search(raw):
        problems.append("text output holds a control character")
    named = suffix in _JSON_SUFFIXES
    if named or text.lstrip(" \t\r\n")[:1] in ("{", "["):
        # Refusal only. What is scanned is the text, never the parsed value: a
        # parser keeps one value per repeated key and the other stays in the file.
        # A file is checked when it is JSON, whatever its name; the name only
        # decides that a file which is not JSON is refused.
        try:
            json.loads(text, object_pairs_hook=_no_duplicate_keys)
        except RecursionError:
            problems.append("JSON output is nested too deeply to check")
        except _DuplicateKey:
            problems.append("JSON output repeats a key (duplicate key)")
        except ValueError:
            if named:
                problems.append("JSON output does not parse")
    return text, problems, readable


@functools.lru_cache(maxsize=1)
def _invisible() -> tuple[dict[int, None], dict[int, None]]:
    """Deletion tables: control and format characters, and format characters alone."""
    both, format_only = {}, {}
    for code in range(sys.maxunicode + 1):
        category = unicodedata.category(chr(code))
        if category == "Cf":
            both[code] = format_only[code] = None
        elif category == "Cc":
            both[code] = None
    return both, format_only


def _scan_normalize(text: str) -> str:
    """Drop control and format characters, fold dashes, width and case."""
    kept = text.translate(_invisible()[0])
    return unicodedata.normalize("NFKC", kept).translate(_DASH_FOLD).casefold()


def _unveil(text: str) -> str:
    """Width-folded text without invisible format characters, case kept."""
    return unicodedata.normalize("NFKC", text.translate(_invisible()[1]))


def _redact(token: str) -> str:
    return token[:2] + "***" if len(token) <= 8 else token[:4] + "***" + token[-2:]


def scan_content(relative: str, raw: bytes, boundary: Boundary,
                 extra_markers: Sequence[str] = ()) -> list[str]:
    """Everything the boundary rules find in one file of the site."""
    text, problems, readable = _file_problems(relative, raw)
    found = set(problems)
    markers = [(marker, _scan_normalize(marker)) for marker in extra_markers]
    if not all(needle for _marker, needle in markers):
        # Such a marker would match nothing and be skipped without a word.
        raise PackageError("boundary", "a run-time marker is empty once normalized")
    seeds = [text]
    state = _Reading(found, code=relative.lower().endswith(_CODE_SUFFIXES))
    outside = _reading.set(state)
    try:
        if readable:
            declared = (relative.lower().endswith(_XML_SUFFIXES)
                        or bool(_XML_PROLOG.match(text)))
            # Read as XML whatever its name, for what only an XML reader shows.
            try:
                seeds += _as_xml(raw)
            except _Unreadable as exc:
                found.add(str(exc))
            except xml.parsers.expat.ExpatError as exc:
                # Not XML: nothing to read that way, unless the file says it is XML.
                if declared or exc.code not in _NOT_XML:
                    found.add("markup does not parse as XML")
            except Exception:  # noqa: BLE001 - whatever fails, the file is refused
                found.add("markup does not parse as XML")
        lowered = relative.lower()
        views = _decoded_views(seeds, found, markup=readable,
                               sheet=readable and lowered.endswith(".css"),
                               script=lowered.endswith(_SCRIPT_SUFFIXES))
        names = _decoded_views([relative], found)
    finally:
        _reading.reset(outside)
    secrets = {(rule_id, _redact(match.group(0).decode("latin-1")))
               for rule_id, pattern in boundary.secret_rules_bytes
               for match in pattern.finditer(raw)}
    for view in (*views, *names, *state.embedded):
        if any(declared.group("label").casefold() not in {"", *_UTF8_LABELS}
               for declared in _CHARSET.finditer(view)):
            found.add("a character set other than UTF-8 is declared")
        normalized = _scan_normalize(view)
        for original, needle in markers:
            if needle in normalized:
                found.add(f"private marker {original!r}")
        for pattern in boundary.local_path_patterns:
            match = pattern.search(normalized)
            if match:
                found.add(f"operator-local path {match.group(0)!r}")
        # A URL parser removes tabs and line breaks, so a credential written
        # across them in a value it parses reaches the server whole: a
        # `url(...)` or a string of a style sheet, an `@import`, the text of
        # an XML element (`<loc>`), an attribute. Which text is handed to
        # one is not decided here: every reading is read without them too,
        # for the credential rules (the markers drop them already).
        unveiled = _unveil(view)
        for candidate in {view, unveiled, view.translate(_URL_REMOVED),
                          unveiled.translate(_URL_REMOVED)}:
            secrets.update((rule_id, _redact(match.group(0)))
                           for rule_id, pattern in boundary.secret_rules
                           for match in pattern.finditer(candidate))
    found.update(f"possible secret ({rule_id}): {token}" for rule_id, token in secrets)
    # A name that is itself a credential is not repeated in the report.
    named = any(pattern.search(relative) for _rule, pattern in boundary.secret_rules)
    label = "<file name withheld>" if named else relative
    return [f"{label}: {item}" for item in sorted(found)]


def scan_boundary(site_dir: Path, boundary: Boundary,
                  extra_markers: Sequence[str] = ()) -> list[str]:
    """Credentials, operator-local paths and run-time markers in any built file.

    One implementation for the dry run and the release path. The exported
    policy carries the credential formats and the path patterns; private
    markers exist only where a caller passes them. Every file is read, text or
    not, generator output included; none is skipped for its type or size.
    """
    findings: list[str] = []
    for relative, path in sorted(_site_files(site_dir).items()):
        findings.extend(scan_content(relative, path.read_bytes(), boundary, extra_markers))
    return findings


def check_boundary(site_dir: Path, boundary: Boundary, extra_markers: Sequence[str]) -> None:
    findings = scan_boundary(site_dir, boundary, extra_markers)
    if findings:
        more = len(findings) - 50
        raise PackageError("boundary", "the site fails the boundary gates:\n  "
                           + "\n  ".join(findings[:50])
                           + (f"\n  and {more} more" if more > 0 else ""))


def _digest_refusal(binding: str, digest: str, reviewed: str) -> str:
    """A release refusal does not print the digest it found.

    The reviewed digest has to come from the private review of the site. A log
    that printed the digest of an unreviewed build would be a way around it.
    """
    if binding == "release":
        return f"the site built here is not the reviewed one ({reviewed})"
    return f"the site digest is {digest}, the reviewed one is {reviewed}"


def site_tree_digest(site_dir: Path) -> tuple[str, list[dict[str, Any]]]:
    records = [{"path": relative, "sha256": _sha256(path.read_bytes()),
                "size": path.stat().st_size}
               for relative, path in sorted(_site_files(site_dir).items())]
    canonical = json.dumps(records, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return _sha256(b"HIVEMIND-DOCS-SITE-V1\0" + canonical), records


def source_tree_digest(allowlist: Allowlist, config_bytes: bytes,
                       sources: dict[str, bytes]) -> tuple[str, int]:
    records = [{"path": allowlist.config, "sha256": _sha256(config_bytes)}] + [
        {"path": path, "sha256": _sha256(data)} for path, data in sorted(sources.items())]
    canonical = json.dumps(records, sort_keys=True, separators=(",", ":")).encode()
    return _sha256(canonical), len(records)


def write_tar(site_dir: Path, target: Path, epoch: int) -> None:
    """One byte-stable archive: sorted regular files, fixed owner, mode and time."""
    with tarfile.open(target, mode="w", format=tarfile.GNU_FORMAT) as archive:
        for relative, path in sorted(_site_files(site_dir).items()):
            data = path.read_bytes()
            info = tarfile.TarInfo(relative)
            info.size, info.mtime, info.mode = len(data), epoch, 0o644
            archive.addfile(info, io.BytesIO(data))


def _json_bytes(value: Any) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")


def build_package(*, source_root: Path, output: Path | None, binding: str,
                  product_version: str,
                  product_tag: str | None = None, product_sha: str | None = None,
                  docs_sha: str | None = None, source_date_epoch: int | None = None,
                  main_ref: str = DEFAULT_MAIN_REF, expected_site_sha256: str | None = None,
                  digest_only: bool = False,
                  clean: bool = False, extra_markers: Sequence[str] = (),
                  tool_root: Path | None = None,
                  builder: Callable[[Path, Path, int], None] = mkdocs_builder,
                  installed_version: Callable[[str], str | None] = _installed_version,
                  ) -> dict[str, Any]:
    source_root = source_root.resolve(strict=True)
    if output is None:
        if not digest_only:
            raise PackageError("output", "an output directory is required")
        output = Path(tempfile.gettempdir(), "hivemind-docs-site-digest")
    output = Path(os.path.abspath(output))
    if output == source_root or source_root in output.parents or output in source_root.parents:
        raise PackageError("output", "the output must be outside the source tree")
    if os.path.lexists(output) and not clean and not digest_only:
        raise PackageError("output", "the output already exists; pass --clean to replace it")
    check_expected_digest(expected_site_sha256)
    # A release-bound site leaves the build only as the site that was reviewed
    # privately. The digest-only mode is how that review obtains the digest:
    # it runs every check and writes no archive and no receipt.
    if digest_only and expected_site_sha256 is not None:
        raise PackageError("digest", "ask for the digest or give the reviewed one, not both")
    if binding == "release" and not digest_only and expected_site_sha256 is None:
        raise PackageError(
            "digest", "a release build needs the privately reviewed site digest")

    boundary = load_boundary(tool_root)
    allowlist = load_allowlist(source_root)
    check_declared_identity(
        binding=binding, product_version=product_version, product_tag=product_tag,
        product_sha=product_sha, docs_sha=docs_sha,
        version_file=_regular_file(source_root, allowlist.version_file))
    if binding == "release":
        if source_date_epoch is not None:
            raise PackageError("identity", "a release takes its build time from the docs commit")
        epoch = check_git_identity(source_root, product_tag=product_tag, product_sha=product_sha,
                                   docs_sha=docs_sha, main_ref=main_ref)
    elif source_date_epoch is None or source_date_epoch < 0:
        raise PackageError("identity", "a dry run needs an explicit --source-date-epoch")
    else:
        epoch = source_date_epoch
    sources = read_sources(source_root, allowlist)
    claims = scan_pages(allowlist, sources)
    if binding == "release" and claims:
        raise PackageError(
            "unreleased", f"pages still state the product is unreleased: {claims}")
    config_bytes = _regular_file(source_root, allowlist.config)
    site_url = check_config(_load_config(config_bytes), allowlist, boundary, product_version)
    lock_bytes = _regular_file(source_root, allowlist.toolchain_lock)
    packages = check_toolchain(
        _regular_file(source_root, allowlist.toolchain_pins), lock_bytes, installed_version)

    source_digest, source_count = source_tree_digest(allowlist, config_bytes, sources)
    provenance = {
        "provenance_schema_version": 1,
        "binding": binding,
        "publishable": binding == "release",
        "product": {"version": product_version, "tag": product_tag, "commit": product_sha},
        "documentation": {"commit": docs_sha, "source_count": source_count,
                          "source_tree_sha256": source_digest},
        "allowlist": {"id": allowlist.allowlist_id, "path": ALLOWLIST_PATH,
                      "sha256": allowlist.sha256},
        "toolchain": {"lock_path": allowlist.toolchain_lock,
                      "lock_sha256": _sha256(lock_bytes), "packages": packages},
        "site": {"host": allowlist.site_host, "url": site_url, "build_epoch": epoch},
    }

    output.parent.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix=f".{output.name}.build-", dir=output.parent)).resolve()
    try:
        build_root, staged = work / "build-root", work / "artifact"
        site_dir = staged / "site"
        staged.mkdir()
        for relative, data in {allowlist.config: config_bytes, **sources}.items():
            target = build_root.joinpath(*relative.split("/"))
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        builder(build_root, site_dir, epoch)
        verify_site(site_dir, allowlist, sources, site_url=site_url,
                    product_version=product_version, local_roots=(work, source_root))
        (site_dir / "CNAME").write_bytes(allowlist.site_host.encode("ascii") + b"\n")
        (site_dir / PROVENANCE_NAME).write_bytes(_json_bytes(provenance))
        # Last content check, on the site exactly as it will be archived: no
        # receipt is written for a site that carries a secret or a local path.
        check_boundary(site_dir, boundary, extra_markers)
        digest, records = site_tree_digest(site_dir)
        if digest_only:
            return {"status": "ok", "binding": binding, "digest_only": True,
                    "site_tree_sha256": digest, "file_count": len(records)}
        if expected_site_sha256 is not None and digest != expected_site_sha256:
            raise PackageError("digest", _digest_refusal(binding, digest, expected_site_sha256))
        write_tar(site_dir, staged / ARTIFACT_NAME, epoch)
        tar_bytes = (staged / ARTIFACT_NAME).read_bytes()
        receipt = dict(provenance, receipt_schema_version=1, release_blockers=claims)
        receipt["site"] = dict(provenance["site"], tree_sha256=digest, file_count=len(records))
        receipt["artifact"] = {"file": ARTIFACT_NAME, "sha256": _sha256(tar_bytes),
                               "size": len(tar_bytes)}
        receipt["boundary"] = {"id": boundary.boundary_id, "policy_sha256": boundary.sha256,
                               "extra_markers": len(extra_markers)}
        (staged / RECEIPT_NAME).write_bytes(_json_bytes(receipt))
        # Publish last: until this rename a previous artifact is left untouched.
        if os.path.lexists(output):
            os.replace(output, work / "replaced")
        os.replace(staged, output)
        return receipt
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _check_against_sources(target: Path, receipt: dict[str, Any], source_root: Path,
                           expected: dict[str, str] | None) -> None:
    """Re-derive from the documentation tree what the receipt only claims."""
    source_root = source_root.resolve(strict=True)
    if receipt["binding"] == "release":
        if expected is None:
            raise PackageError("identity", "a release artifact is checked against an identity")
        check_git_identity(source_root, product_tag=expected["product_tag"],
                           product_sha=expected["product_sha"], docs_sha=expected["docs_sha"],
                           main_ref=expected.get("main_ref", DEFAULT_MAIN_REF))
    allowlist = load_allowlist(source_root)
    sources = read_sources(source_root, allowlist)
    if scan_pages(allowlist, sources) and receipt["binding"] == "release":
        raise PackageError("unreleased", "pages still state the product is unreleased")
    # Standard library only from here on: the verifier must run where nothing
    # was installed. The configuration is bound through the source digest, and
    # the allowlist's host fixes the only URL the packager accepts for it.
    config_bytes = _regular_file(source_root, allowlist.config)
    version = receipt["product"]["version"]
    site_url = f"https://{allowlist.site_host}/"
    claimed = {
        "source digest": (receipt["documentation"]["source_tree_sha256"],
                          source_tree_digest(allowlist, config_bytes, sources)[0]),
        "allowlist digest": (receipt["allowlist"]["sha256"], allowlist.sha256),
        "lock digest": (receipt["toolchain"]["lock_sha256"],
                        _sha256(_regular_file(source_root, allowlist.toolchain_lock))),
        "host": (receipt["site"]["host"], allowlist.site_host),
        "url": (receipt["site"].get("url"), site_url),
        "version": (version, _regular_file(source_root, allowlist.version_file)
                    .decode("utf-8", "replace").strip()),
    }
    wrong = sorted(label for label, (stated, actual) in claimed.items() if stated != actual)
    if wrong:
        raise PackageError(
            "sources", f"the receipt does not describe the documentation tree: {wrong}")
    verify_site(target, allowlist, sources, site_url=site_url, product_version=version,
                local_roots=(source_root,), packaged=True)


def extract_verified(artifact: Path, receipt_path: Path, target: Path, *,
                     require_release: bool = False, expected: dict[str, str] | None = None,
                     expected_site_sha256: str | None = None, site_host: str | None = None,
                     source_root: Path | None = None, extra_markers: Sequence[str] = (),
                     tool_root: Path | None = None) -> dict[str, Any]:
    """Unpack an artifact only if it is what the caller asked for.

    The receipt is a claim made by whatever built the archive. Everything the
    caller can state independently (identity, reviewed digest, host) or
    re-derive (site digest, sources, structure, boundary gates) is checked
    against the archive itself, not against that claim.
    """
    check_expected_digest(expected_site_sha256)
    boundary = load_boundary(tool_root)
    try:
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        expected_tar = receipt["artifact"]["sha256"]
        expected_tree = receipt["site"]["tree_sha256"]
        host, binding = receipt["site"]["host"], receipt["binding"]
        product, documentation = receipt["product"], receipt["documentation"]
        stated = (product["tag"], product["commit"], documentation["commit"])
        receipt["allowlist"]["sha256"], receipt["toolchain"]["lock_sha256"]
        documentation["source_tree_sha256"], product["version"]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise PackageError("receipt", "the receipt is unreadable or incomplete") from exc
    if require_release and (binding != "release" or receipt.get("publishable") is not True):
        raise PackageError("receipt", f"a {binding} artifact is not publishable")
    if require_release and expected_site_sha256 is None:
        raise PackageError(
            "digest", "a release artifact is verified against the privately reviewed digest")
    if expected is not None:
        version = check_release_format(
            product_tag=expected["product_tag"], product_sha=expected["product_sha"],
            docs_sha=expected["docs_sha"], main_ref=expected.get("main_ref", DEFAULT_MAIN_REF))
        asked = (expected["product_tag"], expected["product_sha"], expected["docs_sha"])
        if stated != asked or product["version"] != version:
            raise PackageError("identity", "the artifact is bound to another release identity")
    if site_host is not None and host != site_host:
        raise PackageError("site", f"the artifact is built for host {host!r}, not {site_host!r}")
    if _sha256(artifact.read_bytes()) != expected_tar:
        raise PackageError("digest", "the archive does not match its receipt")
    with tarfile.open(artifact, mode="r:") as archive:
        for member in archive.getmembers():
            if not member.isfile():
                raise PackageError("site", f"unsafe archive member: {member.name!r}")
            _check_member_name(member.name)
            destination = target.joinpath(*member.name.split("/"))
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(archive.extractfile(member).read())
    digest = site_tree_digest(target)[0]
    if digest != expected_tree:
        raise PackageError("digest", "the unpacked site does not match its receipt")
    if expected_site_sha256 is not None and digest != expected_site_sha256:
        raise PackageError("digest", _digest_refusal(binding, digest, expected_site_sha256))
    try:
        recorded = json.loads((target / PROVENANCE_NAME).read_text(encoding="utf-8"))
        cname = (target / "CNAME").read_text(encoding="ascii").strip()
    except (OSError, ValueError) as exc:
        raise PackageError("site", "the site lacks its provenance or CNAME file") from exc
    if any(recorded.get(key) != receipt.get(key) for key in ("binding", "product",
                                                             "documentation", "toolchain")):
        raise PackageError("receipt", "the site provenance and the receipt disagree")
    if cname != host:
        raise PackageError("site", "CNAME does not name the receipt's host")
    if source_root is not None:
        _check_against_sources(target, receipt, source_root, expected)
    check_boundary(target, boundary, extra_markers)
    return receipt


class _PreviewHandler(http.server.SimpleHTTPRequestHandler):
    """Serve like the static host: a missing path answers 404 with 404.html."""

    def send_error(self, code, message=None, explain=None):  # noqa: D401, ANN001
        page = Path(self.directory, "404.html")
        if code != 404 or not page.is_file():
            return super().send_error(code, message, explain)
        body = page.read_bytes()
        self.send_response(404)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)


def _identity_arguments(command: argparse.ArgumentParser) -> None:
    command.add_argument("--product-tag")
    command.add_argument("--product-sha")
    command.add_argument("--docs-sha")
    command.add_argument("--main-ref", default=DEFAULT_MAIN_REF)
    command.add_argument("--expected-site-sha256")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    identity = commands.add_parser("identity", help="bind a release to commits, no checkout")
    identity.add_argument("--repo", type=Path, required=True)
    _identity_arguments(identity)
    build = commands.add_parser("build", help="build and package the site")
    build.add_argument("--source-root", type=Path, required=True)
    build.add_argument("--output", type=Path)
    build.add_argument("--digest-only", action="store_true",
                       help="run every check, print the site digest, write nothing")
    build.add_argument("--binding", choices=BINDINGS, required=True)
    build.add_argument("--product-version", required=True)
    _identity_arguments(build)
    build.add_argument("--source-date-epoch", type=int)
    build.add_argument("--extra-markers", type=Path)
    build.add_argument("--clean", action="store_true")
    for name in ("verify", "preview"):
        command = commands.add_parser(name, help=f"{name} a packaged artifact")
        command.add_argument("--artifact", type=Path, required=True)
        command.add_argument("--receipt", type=Path, required=True)
        command.add_argument("--require-release", action="store_true")
    verify = commands.choices["verify"]
    _identity_arguments(verify)
    verify.add_argument("--site-host")
    verify.add_argument("--source-root", type=Path)
    verify.add_argument("--extra-markers", type=Path)
    verify.add_argument("--unpack-to", type=Path)
    commands.choices["preview"].add_argument("--port", type=int, default=8000)
    return parser


def _expected(args: argparse.Namespace) -> dict[str, str] | None:
    given = (args.product_tag, args.product_sha, args.docs_sha)
    if all(value is None for value in given):
        return None
    if any(value is None for value in given):
        raise PackageError(
            "identity", "the product tag, its commit and the docs commit go together")
    return {"product_tag": args.product_tag, "product_sha": args.product_sha,
            "docs_sha": args.docs_sha, "main_ref": args.main_ref}


def _run(args: argparse.Namespace) -> int:
    if args.command == "identity":
        expected = _expected(args)
        if expected is None:
            raise PackageError("identity", "a release identity is required")
        check_expected_digest(args.expected_site_sha256)
        epoch = check_release_commits(args.repo.resolve(strict=True), **expected)
        print(json.dumps({"status": "ok", **expected, "docs_commit_time": epoch,
                          "product_version": expected["product_tag"][1:]}, sort_keys=True))
        return 0
    markers = load_markers(args.extra_markers) if getattr(args, "extra_markers", None) else ()
    if args.command == "build":
        receipt = build_package(
            source_root=args.source_root, output=args.output, binding=args.binding,
            product_version=args.product_version, product_tag=args.product_tag,
            product_sha=args.product_sha, docs_sha=args.docs_sha,
            source_date_epoch=args.source_date_epoch, main_ref=args.main_ref,
            expected_site_sha256=args.expected_site_sha256, digest_only=args.digest_only,
            clean=args.clean, extra_markers=markers)
        print(json.dumps(receipt, ensure_ascii=False, sort_keys=True))
        return 0
    with tempfile.TemporaryDirectory(prefix="hivemind-docs-site.") as scratch:
        site = Path(scratch, "site")
        options: dict[str, Any] = {"require_release": args.require_release}
        if args.command == "verify":
            if args.unpack_to is not None:
                site = Path(os.path.abspath(args.unpack_to))
                if os.path.lexists(site):
                    raise PackageError("output", "the unpack directory already exists")
            options.update(expected=_expected(args), site_host=args.site_host,
                           expected_site_sha256=args.expected_site_sha256,
                           source_root=args.source_root, extra_markers=markers)
        try:
            receipt = extract_verified(args.artifact, args.receipt, site, **options)
        except BaseException:
            # A refused artifact leaves nothing behind for a later step to pick up.
            shutil.rmtree(site, ignore_errors=True)
            raise
        # The digest printed here is recomputed from the archive by this process.
        print(json.dumps({"status": "ok", "binding": receipt["binding"],
                          "site_tree_sha256": site_tree_digest(site)[0],
                          "file_count": len(_site_files(site))}, sort_keys=True))
        if args.command == "preview":
            handler = functools.partial(_PreviewHandler, directory=os.fspath(site))
            with http.server.ThreadingHTTPServer(("127.0.0.1", args.port), handler) as server:
                print(f"serving the artifact at http://127.0.0.1:{args.port}/ (Ctrl-C stops)",
                      file=sys.stderr)
                server.serve_forever()
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        return _run(args)
    except PackageError as exc:
        print(f"docs site packaging refused: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 0
    except Exception as exc:  # never report success on an unexpected failure
        print(f"docs site packaging failed closed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
