#!/usr/bin/env python3
"""Create a private local-development ``.env`` for external S3 or SQLite.

Hivemind bundles no object-storage server (#823): the developer names an
external S3-compatible endpoint, bucket, region and signature mode, and passes
the access key pair through a private credentials file. The production template
deliberately contains no usable credentials. This helper creates the target
atomically, never overwrites it, and never prints secrets.
"""

from __future__ import annotations

import argparse
import os
import re
import secrets
import stat
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4


REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_TEMPLATE = REPO_ROOT / ".env.example"
DEFAULT_OUTPUT = REPO_ROOT / ".env"

_BUCKET_RE = re.compile(r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$")
_REGION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
# Values land unquoted in a Compose env file: refuse anything Compose or a
# shell could reinterpret instead of trying to escape it.
_ENV_SAFE_RE = re.compile(r"^[A-Za-z0-9+/=._~:@-]{1,512}$")
_CREDENTIAL_KEYS = ("S3_ACCESS_KEY_ID", "S3_SECRET_ACCESS_KEY")
SIGNATURE_MODES = ("sigv4", "dual")
# #2917: the loopback-only local profile (docker-compose.local.yml,
# HIVEMIND_AUTH=off) consolidates in batches of 5 notes. The value is written
# into the generated .env, so the operator sees it and can change it; the
# authenticated template value and the code default are left untouched.
LOCAL_UPDATES = {"CONSOLIDATION_BATCH_SIZE": "5"}


class ConfigurationError(ValueError):
    """An S3 input is missing or unsafe; the message never contains a secret."""


@dataclass(frozen=True)
class S3Target:
    endpoint_url: str
    bucket: str
    region: str
    signature_mode: str
    access_key_id: str
    secret_access_key: str

    def __repr__(self) -> str:  # Never render the key pair in tracebacks or logs.
        return (f"S3Target(endpoint_url={self.endpoint_url!r}, bucket={self.bucket!r}, "
                f"region={self.region!r}, signature_mode={self.signature_mode!r})")


def validate_endpoint(value: str) -> str:
    value = (value or "").strip()
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ConfigurationError("S3 endpoint must be an http:// or https:// URL with a host")
    if parts.username or parts.password or parts.query or parts.fragment:
        raise ConfigurationError("S3 endpoint must not carry credentials, a query or a fragment")
    if parts.path not in ("", "/"):
        raise ConfigurationError("S3 endpoint must be an origin (path-style addressing adds the bucket)")
    return f"{parts.scheme}://{parts.netloc}"


def validate_bucket(value: str) -> str:
    if not _BUCKET_RE.fullmatch(value or "") or ".." in value:
        raise ConfigurationError("S3 bucket name must follow S3 naming rules (3-63 lowercase characters)")
    return value


def validate_region(value: str) -> str:
    if not _REGION_RE.fullmatch(value or ""):
        raise ConfigurationError("S3 region must be a non-empty provider region identifier")
    return value


def validate_signature_mode(value: str) -> str:
    if value not in SIGNATURE_MODES:
        raise ConfigurationError("S3 signature mode must be 'sigv4' or 'dual'")
    return value


def read_s3_credentials(path: Path) -> tuple[str, str]:
    """Read ``S3_ACCESS_KEY_ID`` / ``S3_SECRET_ACCESS_KEY`` from a private file.

    The file must be a regular file owned by the caller and unreadable by group
    and others, so a developer cannot accidentally hand over a shared secret.
    """
    try:
        info = os.lstat(path)
    except OSError:
        raise ConfigurationError(f"S3 credentials file is not readable: {path}") from None
    if not stat.S_ISREG(info.st_mode):
        raise ConfigurationError("S3 credentials file must be a regular file, not a link or device")
    if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
        raise ConfigurationError("S3 credentials file must be owned by you with mode 0600")
    values: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        key, sep, value = line.partition("=")
        if not sep or key not in _CREDENTIAL_KEYS or key in values:
            raise ConfigurationError(
                "S3 credentials file must contain exactly S3_ACCESS_KEY_ID= and S3_SECRET_ACCESS_KEY= lines")
        if not _ENV_SAFE_RE.fullmatch(value):
            raise ConfigurationError(f"{key} in the credentials file is empty or contains unsupported characters")
        values[key] = value
    if set(values) != set(_CREDENTIAL_KEYS):
        raise ConfigurationError(
            "S3 credentials file must contain exactly S3_ACCESS_KEY_ID= and S3_SECRET_ACCESS_KEY= lines")
    return values["S3_ACCESS_KEY_ID"], values["S3_SECRET_ACCESS_KEY"]


def s3_target(*, endpoint_url: str, bucket: str | None, region: str, signature_mode: str,
              credentials_file: Path) -> S3Target:
    """``bucket=None`` leaves the name to the authority-store installer (#3120).

    The empty value is written on purpose: Core refuses to start until it is set
    from the installer result, whereas a placeholder would be silently kept.
    """
    access_key_id, secret_access_key = read_s3_credentials(credentials_file)
    return S3Target(validate_endpoint(endpoint_url),
                    "" if bucket is None else validate_bucket(bucket),
                    validate_region(region), validate_signature_mode(signature_mode),
                    access_key_id, secret_access_key)


def _neo4j_password() -> str:
    """Return a strong password that Neo4j cannot parse as a CLI option."""

    return f"hm_{secrets.token_urlsafe(32)}"


def _updates(s3: S3Target) -> dict[str, str]:
    return {
        "ADMIN_BOOTSTRAP_KEY": f"hm_{secrets.token_urlsafe(48)}",
        "S3_ENDPOINT_URL": s3.endpoint_url,
        "S3_ACCESS_KEY_ID": s3.access_key_id,
        "S3_SECRET_ACCESS_KEY": s3.secret_access_key,
        "S3_BUCKET_NAME": s3.bucket,
        "S3_REGION_NAME": s3.region,
        "S3_SIGNATURE_MODE": s3.signature_mode,
        "HIVEMIND_MESH_ENABLED": "false",
        "HIVEMIND_MESH_PUBLIC_URL": "",
        "HIVEMIND_MESH_PRIVATE_KEY": "",
        "HIVEMIND_MESH_DISPLAY_NAME": "",
        "NEO4J_PASSWORD": _neo4j_password(),
        "SITE_ADDRESS": ":8080",
        "WAF_PORT": "8080",
    }


def render(template: str, updates: dict[str, str]) -> str:
    """Return the template with every expected assignment replaced once."""
    remaining = set(updates)
    rendered: list[str] = []
    for line in template.splitlines(keepends=True):
        key = line.split("=", 1)[0] if "=" in line and not line.lstrip().startswith("#") else None
        if key in updates:
            if key not in remaining:
                # An operator template may be a real .env: never guess which
                # of two assignments Compose would honor.
                raise ValueError(f"template assigns {key} more than once")
            rendered.append(f"{key}={updates[key]}\n")
            remaining.remove(key)
        else:
            rendered.append(line)
    if remaining:
        missing = ", ".join(sorted(remaining))
        raise ValueError(f"template is missing required assignments: {missing}")
    return "".join(rendered)


def create_dev_env(template_path: Path, output_path: Path, s3: S3Target,
                   extra: dict[str, str] | None = None) -> dict[str, str]:
    """Write the env file once (``O_EXCL``, mode 0600); return the rendered values."""
    template = template_path.read_text(encoding="utf-8")
    updates = {**_updates(s3), **(extra or {})}
    content = render(template, updates)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(output_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
    except BaseException:
        output_path.unlink(missing_ok=True)
        raise
    return updates


def create_sqlite_env(template_path: Path, output_path: Path,
                      extra: dict[str, str] | None = None) -> None:
    """Prepare configuration only; database creation remains a separate operation."""
    template = template_path.read_text(encoding="utf-8")
    local = {
        "SQLITE_PATH": "/data/core/core.db",
        "SQLITE_DEPLOYMENT_ID": str(uuid4()),
        "SQLITE_CREATE": "false",
        "GRAPH_STORAGE_BACKEND": "sqlite",
        "GRAPH_SQLITE_PATH": "/data/graph/graph.db",
        "GRAPH_SQLITE_DEPLOYMENT_ID": str(uuid4()),
        "GRAPH_SQLITE_CREATE": "false",
        "HIVEMIND_CORE_INTERNAL_URL": "http://hivemind:8003",
    }
    lines = []
    for line in template.splitlines(keepends=True):
        key = line.split("=", 1)[0] if "=" in line and not line.lstrip().startswith("#") else None
        if key in local:
            raise ConfigurationError(f"template already assigns {key}")
        if key and key.startswith("S3_"):
            continue
        lines.append(line)
    # Reuse the same secret generation and strict template rendering, without
    # passing an S3 target or leaving explicit S3 assignments behind.
    updates = {
        "ADMIN_BOOTSTRAP_KEY": f"hm_{secrets.token_urlsafe(48)}",
        "HIVEMIND_MESH_ENABLED": "false", "HIVEMIND_MESH_PUBLIC_URL": "",
        "HIVEMIND_MESH_PRIVATE_KEY": "", "HIVEMIND_MESH_DISPLAY_NAME": "",
        "NEO4J_PASSWORD": _neo4j_password(), "SITE_ADDRESS": ":8080", "WAF_PORT": "8080",
        "STORAGE_BACKEND": "sqlite",
        **(extra or {}),
    }
    content = render("".join(lines), updates)
    if content and not content.endswith("\n"):
        content += "\n"
    content += "".join(f"{key}={value}\n" for key, value in local.items())
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(output_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
    except BaseException:
        output_path.unlink(missing_ok=True)
        raise


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Create a mode-0600 local .env for external S3 or SQLite.",
        epilog="The credentials file holds S3_ACCESS_KEY_ID= and S3_SECRET_ACCESS_KEY= lines, "
               "mode 0600. Hivemind bundles no S3 server; see docs/DEPLOYMENT.md.",
    )
    parser.add_argument("--backend", choices=("s3", "sqlite"), default="s3")
    parser.add_argument("--s3-endpoint-url", help="external S3 origin, e.g. https://s3.example.com")
    parser.add_argument("--s3-bucket", help="dedicated, existing bucket for this instance")
    parser.add_argument("--s3-bucket-from-installer", action="store_true",
                        help="instead of --s3-bucket: the authority-store installer allocates the "
                             "bucket; S3_BUCKET_NAME is left empty until you set it from its result")
    parser.add_argument("--s3-region")
    parser.add_argument("--s3-signature-mode", choices=SIGNATURE_MODES)
    parser.add_argument("--s3-credentials-file", type=Path)
    parser.add_argument("--template", type=Path, default=DEFAULT_TEMPLATE)
    parser.add_argument("--local", action="store_true",
                        help="prepare the loopback-only local profile (docker-compose.local.yml, "
                             "HIVEMIND_AUTH=off): consolidation batches of 5 notes")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()

    s3_options = ("s3_endpoint_url", "s3_bucket", "s3_region", "s3_signature_mode", "s3_credentials_file")
    if args.backend == "s3":
        if args.s3_bucket is not None and args.s3_bucket_from_installer:
            parser.error("--s3-bucket cannot be combined with --s3-bucket-from-installer")
        required = [name for name in s3_options
                    if not (name == "s3_bucket" and args.s3_bucket_from_installer)]
        missing = ["--" + name.replace("_", "-") for name in required if getattr(args, name) is None]
        if missing:
            parser.error("the following arguments are required: " + ", ".join(missing))
    elif args.s3_bucket_from_installer or any(getattr(args, name) is not None for name in s3_options):
        parser.error("S3 options cannot be combined with --backend sqlite")

    extra = dict(LOCAL_UPDATES) if args.local else None
    try:
        if args.backend == "sqlite":
            create_sqlite_env(args.template.resolve(), args.output.resolve(), extra)
        else:
            target = s3_target(endpoint_url=args.s3_endpoint_url, bucket=args.s3_bucket,
                               region=args.s3_region, signature_mode=args.s3_signature_mode,
                               credentials_file=args.s3_credentials_file)
            create_dev_env(args.template.resolve(), args.output.resolve(), target, extra)
    except FileExistsError:
        parser.error(f"refusing to overwrite existing file: {args.output}")
    except (OSError, ValueError) as exc:
        parser.error(str(exc))

    if args.backend == "sqlite":
        print(f"Created {args.output} for SQLite. Initialize persistent stores explicitly before starting.")
    elif args.s3_bucket_from_installer:
        print(f"Created {args.output} for external S3 with Mesh disabled and S3_BUCKET_NAME empty. "
              "Set S3_BUCKET_NAME to the bucket named in the authority-store installer result "
              "before starting the stack; Core refuses to start while it is empty.")
    else:
        print(f"Created {args.output} for external S3 bucket {target.bucket} and Mesh disabled.")
    if args.local:
        print("Local profile: CONSOLIDATION_BATCH_SIZE=5 (consolidation batches of 5 notes).")
    print(
        "To enable legacy inference, configure LLMAAS_API_URL, LLMAAS_API_KEY, "
        "LLMAAS_MODEL, LLMAAS_EMBEDDING_MODEL, and LLMAAS_EMBEDDING_DIMENSIONS. "
        "Set LLMAAS_EMBEDDING_MAX_INPUT_BYTES to a provider-qualified positive "
        "UTF-8 byte limit before starting Graph Memory."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
