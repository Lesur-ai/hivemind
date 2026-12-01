# -*- coding: utf-8 -*-
"""Analytics objects under ``_system/analytics/v1/`` (contract §6.1, §6.4).

Segments are immutable JSON Lines objects of one writer that never cross a UTC
midnight. Mutable objects (generation objects, the disabled marker) are only
rewritten through :class:`MutableObjectCache`, the single write path that keeps
a read cache coherent although listings carry no ETag.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import gzip
import hashlib
import json
import logging
import re
import time
import zlib
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone

from ..storage import StorageInventoryLimitError, inventory_object_size
from .records import (
    PREFIX,
    SCHEMA_VERSION,
    WRITER_RE,
    RecordError,
    iso,
    parse_stored_record,
    parse_time,
    revision_key,
)

logger = logging.getLogger("live_mem.analytics")

SEGMENT_PREFIX = PREFIX + "seg/"
DAY_PREFIX = PREFIX + "day/"
GENERATION_PREFIX = PREFIX + "spaces/"
DISABLED_KEY = PREFIX + "disabled.json"
SEGMENT_CONTENT_TYPE = "application/x-ndjson"
MAX_SEGMENT_BYTES = 8 * 1024 * 1024
MAX_SEGMENT_RECORDS = 1000
MAX_SEGMENTS_PER_DAY = 20000
MAX_MUTABLE_BYTES = 64 * 1024
MAX_DAY_BYTES = 64 * 1024 * 1024
COHERENT_READ_ATTEMPTS = 3
_SEGMENT_KEY_RE = re.compile(
    r"^_system/analytics/v1/seg/(\d{4}-\d{2}-\d{2})/([0-9a-f]{32})-(\d{10})\.jsonl$",
    re.ASCII,
)


def segment_key(day: date, writer: str, seq: int) -> str:
    return f"{SEGMENT_PREFIX}{day.isoformat()}/{writer}-{seq:010d}.jsonl"


_DAY_VERSION_KEY_RE = re.compile(
    r"^_system/analytics/v1/day/(\d{4}-\d{2}-\d{2})/(\d{10})\.jsonl$", re.ASCII
)


def day_key(day: date) -> str:
    """Prefix of a day's sealed versions, also its coherence key."""

    return f"{DAY_PREFIX}{day.isoformat()}/"


def day_version_key(day: date, version: int) -> str:
    return f"{day_key(day)}{version:010d}.jsonl"


def day_start(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=timezone.utc)


def encode_segment(
    *, writer: str, seq: int, start: datetime, end: datetime, records: list,
    dropped_by_space: dict, part: int = 0, parts: int = 1,
) -> str:
    header = {
        "v": SCHEMA_VERSION,
        "kind": "segment",
        "writer": writer,
        "seq": seq,
        "from": iso(start),
        "to": iso(end),
        "part": part,
        "parts": parts,
        "records": len(records),
        "dropped_by_space": dict(sorted(dropped_by_space.items())),
    }
    lines = [json.dumps(header, separators=(",", ":"), ensure_ascii=False)]
    lines.extend(json.dumps(r, separators=(",", ":"), ensure_ascii=False) for r in records)
    return "\n".join(lines) + "\n"


@dataclass(frozen=True, slots=True)
class SegmentInfo:
    key: str
    writer: str
    seq: int
    start: datetime
    end: datetime
    dropped_by_space: dict
    part: int = 0
    parts: int = 1


def parse_segment(key: str, text: str) -> tuple[SegmentInfo, list[dict]]:
    """Parse one segment; any schema violation fails the whole object."""

    match = _SEGMENT_KEY_RE.fullmatch(key)
    if match is None:
        raise RecordError("segment_key_invalid")
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    if not lines:
        raise RecordError("segment_empty")
    try:
        header = json.loads(lines[0])
        rows = [json.loads(line) for line in lines[1:]]
    except ValueError:
        raise RecordError("segment_not_json") from None
    if type(header) is not dict:
        raise RecordError("segment_header_invalid")
    version = header.get("v")
    if type(version) is not int or version != SCHEMA_VERSION:
        raise RecordError("unknown_version")
    writer, seq = header.get("writer"), header.get("seq")
    if (
        header.get("kind") != "segment"
        or type(writer) is not str
        or not WRITER_RE.fullmatch(writer)
        or writer != match.group(2)
        or type(seq) is not int
        or seq != int(match.group(3))
        or type(header.get("records")) is not int
        or header["records"] != len(rows)
    ):
        raise RecordError("segment_header_invalid")
    start, end = parse_time(header.get("from")), parse_time(header.get("to"))
    day = date.fromisoformat(match.group(1))
    if not day_start(day) <= start <= end <= day_start(day) + timedelta(days=1):
        raise RecordError("segment_interval_invalid")
    dropped = header.get("dropped_by_space")
    if type(dropped) is not dict or any(
        type(k) is not str or type(n) is not int or n < 1 for k, n in dropped.items()
    ):
        raise RecordError("segment_drops_invalid")
    part, parts = header.get("part"), header.get("parts")
    if type(part) is not int or type(parts) is not int or not 0 <= part < parts:
        raise RecordError("segment_parts_invalid")
    records = [parse_stored_record(row) for row in rows]
    if any(r["writer"] != writer for r in records):
        raise RecordError("segment_writer_mismatch")
    return SegmentInfo(key, writer, seq, start, end, dropped, part, parts), records


def _segment_entry(info: SegmentInfo) -> dict:
    return {
        "writer": info.writer,
        "seq": info.seq,
        "from": iso(info.start),
        "to": iso(info.end),
        "part": info.part,
        "parts": info.parts,
        "dropped_by_space": dict(sorted(info.dropped_by_space.items())),
    }


def encode_day(
    *, day: date, version: int, segments: list, records: list, sealed_at: datetime
) -> str:
    """One immutable sealed version of a day: the segment headers it merged (its
    coverage), its records, and a trailer with the SHA-256 of every byte before
    it, so a damaged or partial version is never trusted (§6.4)."""

    header = {
        "v": SCHEMA_VERSION,
        "kind": "day",
        "day": day.isoformat(),
        "version": version,
        "segments": [_segment_entry(s) for s in sorted(segments, key=lambda s: s.key)],
        "records": len(records),
        "sealed_at": iso(sealed_at),
    }
    rows = [json.dumps(r, separators=(",", ":"), ensure_ascii=False)
            for r in sorted(records, key=lambda r: r["id"])]
    raw = ("\n".join(rows) + ("\n" if rows else "")).encode("utf-8")
    header_line = json.dumps(header, separators=(",", ":"), ensure_ascii=False)
    if len(raw) + len(header_line.encode("utf-8")) + 128 > MAX_DAY_BYTES:
        raise RecordError("day_too_large")
    if len(raw) > 4096:
        payload = json.dumps({"kind": "compressed_records", "data": base64.b64encode(
            gzip.compress(raw, compresslevel=1, mtime=0)).decode("ascii")}, separators=(",", ":"))
        if len(payload) + 128 < len(raw):
            header.update(container=2, encoding="gzip-base64", raw_bytes=len(raw))
            header_line = json.dumps(header, separators=(",", ":"), ensure_ascii=False)
            if len(raw) + len(header_line.encode("utf-8")) + 128 > MAX_DAY_BYTES:
                raise RecordError("day_too_large")
            rows = [payload]
    body = "\n".join([header_line, *rows]) + "\n"
    trailer = {"kind": "day_end", "sha256": hashlib.sha256(body.encode("utf-8")).hexdigest()}
    return body + json.dumps(trailer, separators=(",", ":")) + "\n"


def parse_day(day: date, version: int, text: str) -> tuple[list, list[dict]]:
    """Parse one sealed version; a bad checksum or any schema violation fails it."""

    if len(text) > MAX_DAY_BYTES or len(text.encode("utf-8")) > MAX_DAY_BYTES:
        raise RecordError("day_too_large")
    if not text.endswith("\n"):
        raise RecordError("day_checksum_invalid")
    cut = text.rstrip("\n").rfind("\n")
    body, trailer_line = text[: cut + 1], text[cut + 1:].rstrip("\n")
    try:
        trailer = json.loads(trailer_line)
    except ValueError:
        raise RecordError("day_checksum_invalid") from None
    if (
        cut < 0
        or type(trailer) is not dict
        or trailer.get("kind") != "day_end"
        or trailer.get("sha256") != hashlib.sha256(body.encode("utf-8")).hexdigest()
    ):
        raise RecordError("day_checksum_invalid")
    lines = body.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    if not lines:
        raise RecordError("day_empty")
    try:
        header = json.loads(lines[0])
        rows = [json.loads(line) for line in lines[1:]]
    except ValueError:
        raise RecordError("day_not_json") from None
    if type(header) is not dict:
        raise RecordError("day_header_invalid")
    schema = header.get("v")
    if type(schema) is not int or schema != SCHEMA_VERSION:
        raise RecordError("unknown_version")
    if "container" in header:
        raw_bytes = header.get("raw_bytes")
        if (type(header["container"]) is not int or header["container"] != 2
                or header.get("encoding") != "gzip-base64"):
            raise RecordError("unknown_day_container")
        if (type(raw_bytes) is not int or raw_bytes < 0
                or raw_bytes + len(lines[0].encode("utf-8")) + 128 > MAX_DAY_BYTES):
            raise RecordError("day_too_large")
        if (len(rows) != 1 or type(rows[0]) is not dict
                or rows[0].get("kind") != "compressed_records"
                or type(rows[0].get("data")) is not str):
            raise RecordError("day_payload_invalid")
        try:
            compressed = base64.b64decode(rows[0]["data"], validate=True)
            decoder = zlib.decompressobj(wbits=31)
            raw = decoder.decompress(compressed, raw_bytes + 1)
            if (len(raw) != raw_bytes or not decoder.eof
                    or decoder.unconsumed_tail or decoder.unused_data):
                raise ValueError("incomplete or oversized gzip member")
            text_rows = raw.decode("utf-8")
            if text_rows and not text_rows.endswith("\n"):
                raise ValueError("incomplete record")
            rows = [json.loads(line) for line in text_rows.split("\n")[:-1]]
        except (ValueError, UnicodeError, zlib.error, binascii.Error):
            raise RecordError("day_payload_invalid") from None
    elif "encoding" in header or "raw_bytes" in header:
        raise RecordError("unknown_day_container")
    entries = header.get("segments")
    if (
        header.get("kind") != "day"
        or header.get("day") != day.isoformat()
        or header.get("version") != version
        or type(entries) is not list
        or type(header.get("records")) is not int
        or header["records"] != len(rows)
    ):
        raise RecordError("day_header_invalid")
    parse_time(header.get("sealed_at"))
    segments = []
    for entry in entries:
        if type(entry) is not dict:
            raise RecordError("day_header_invalid")
        writer, seq = entry.get("writer"), entry.get("seq")
        if type(writer) is not str or not WRITER_RE.fullmatch(writer) or type(seq) is not int or seq < 0:
            raise RecordError("day_header_invalid")
        start, end = parse_time(entry.get("from")), parse_time(entry.get("to"))
        if not day_start(day) <= start <= end <= day_start(day) + timedelta(days=1):
            raise RecordError("segment_interval_invalid")
        dropped = entry.get("dropped_by_space")
        if type(dropped) is not dict or any(
            type(k) is not str or type(n) is not int or n < 1 for k, n in dropped.items()
        ):
            raise RecordError("segment_drops_invalid")
        part, parts = entry.get("part"), entry.get("parts")
        if type(part) is not int or type(parts) is not int or not 0 <= part < parts:
            raise RecordError("segment_parts_invalid")
        segments.append(
            SegmentInfo(segment_key(day, writer, seq), writer, seq, start, end, dropped, part, parts)
        )
    records = []
    for position, row in enumerate(rows):
        records.append(parse_stored_record(row))
        if position % 512 == 511:
            time.sleep(.001)  # worker CPU checkpoint; no storage/index mutation
    return segments, records


class MutableObjectCache:
    """Read cache whose only invalidation authority is its own write path.

    ``write`` evicts the key before the PUT and again once it settles, whatever
    the outcome (storage may have applied an overwrite whose response was
    lost), and each eviction advances a per-key epoch. A read caches what it
    fetched only if the epoch did not move and no rewrite is in flight, so a
    read overlapping a rewrite never re-caches the old body (§6.4).
    """

    def __init__(self, storage, *, max_entries: int = 10000):
        self._storage = storage
        self._max_entries = max_entries
        self._entries: dict[str, str | None] = {}
        self._epochs: dict[str, int] = defaultdict(int)
        self._inflight: dict[str, int] = defaultdict(int)
        # Day versions this process wrote, could not verify and could not
        # withdraw: the only versions it may delete without a newer verified
        # version, since nothing was deleted on their account.
        self.unverified: set[str] = set()

    def _evict(self, key: str) -> None:
        self._entries.pop(key, None)
        self._epochs[key] += 1

    def version(self, key: str) -> tuple[int, int]:
        """(epoch, rewrites in flight): a read is coherent if it did not move."""

        return self._epochs[key], self._inflight[key]

    async def read(
        self, key: str, *, max_bytes: int = MAX_MUTABLE_BYTES, keep: bool = True
    ) -> str | None:
        """Body, ``None`` when absent; storage errors propagate.

        ``keep=False`` reads through without retaining the body (day files are
        large raw records and stay out of process memory).
        """

        if key in self._entries:
            return self._entries[key]
        epoch = self._epochs[key]
        body = await self._storage.get(key)
        if body is not None and len(body.encode("utf-8")) > max_bytes:
            raise RecordError("object_too_large")
        if keep and self._epochs[key] == epoch and not self._inflight[key]:
            if len(self._entries) >= self._max_entries:
                self._entries.clear()
            self._entries[key] = body
        return body

    @contextlib.asynccontextmanager
    async def rewriting(self, key: str):
        """Mark ``key`` as being rewritten for the whole block (coherence only)."""

        self._evict(key)
        self._inflight[key] += 1
        try:
            yield
        finally:
            self._inflight[key] -= 1
            self._evict(key)

    async def write(self, key: str, body: str) -> None:
        self._evict(key)
        self._inflight[key] += 1
        try:
            await self._storage.put(key, body, content_type="application/json")
        finally:
            self._inflight[key] -= 1
            self._evict(key)


@dataclass
class DayLoad:
    """Deduplicated records of one UTC day and the segments that hold them."""

    day: date
    segments: list = field(default_factory=list)
    records: dict = field(default_factory=dict)
    unreadable: list = field(default_factory=list)
    # Newest sealed version merged by this load (None: no sealed version);
    # the persistent index records it as its replay checkpoint (OP5).
    version: int | None = None


def _keep(records: dict, record: dict) -> None:
    """Deduplicate by id. Observations of one operation revision share an id,
    so they are ordered by the winner rule (terminal first) before time."""

    current = records.get(record["id"])
    if current is None:
        records[record["id"]] = record
    elif record["kind"] == "operation" and current["kind"] == "operation":
        if revision_key(record) > revision_key(current):
            records[record["id"]] = record
    elif parse_time(record["recorded_at"]) > parse_time(current["recorded_at"]):
        records[record["id"]] = record


async def load_segment_day(storage, day: date, *, skip: frozenset = frozenset()) -> DayLoad:
    """Load every segment of ``day`` not in ``skip``; unreadable ones are reported."""

    load = DayLoad(day)
    prefix = f"{SEGMENT_PREFIX}{day.isoformat()}/"
    try:
        listed = await storage.list_objects(prefix, max_keys=MAX_SEGMENTS_PER_DAY + 1)
    except StorageInventoryLimitError:
        load.unreadable.append("inventory_limit")
        return load
    except Exception as exc:
        logger.warning("analytics: segment listing failed (%s)", type(exc).__name__)
        load.unreadable.append("listing_failed")
        return load
    if len(listed) > MAX_SEGMENTS_PER_DAY:
        load.unreadable.append("inventory_limit")
        return load
    for entry in sorted(listed, key=lambda e: e.get("Key", "") if isinstance(e, dict) else ""):
        if isinstance(entry, dict) and entry.get("Key") in skip:
            continue
        try:
            key = entry["Key"]
            if inventory_object_size(entry) > MAX_SEGMENT_BYTES:
                raise RecordError("segment_too_large")
            text = await storage.get(key)
            if text is None:
                raise RecordError("segment_vanished")
            info, records = await asyncio.to_thread(parse_segment, key, text)
        except (RecordError, KeyError, TypeError) as exc:
            load.unreadable.append(str(exc) if isinstance(exc, RecordError) else "segment_invalid")
            continue
        except Exception as exc:
            logger.warning("analytics: segment read failed (%s)", type(exc).__name__)
            load.unreadable.append("segment_read_failed")
            continue
        load.segments.append(info)
        for position, record in enumerate(records):
            _keep(load.records, record)
            if position % 256 == 255:
                await asyncio.sleep(0)
    return load


async def day_versions(storage, day: date) -> list[tuple[int, str]]:
    """Sealed versions of ``day``, newest first; raises if the inventory is unsafe."""

    rows = await storage.list_objects(day_key(day), max_keys=MAX_SEGMENTS_PER_DAY + 1)
    if len(rows) > MAX_SEGMENTS_PER_DAY:
        raise RecordError("inventory_limit")
    versions = []
    for row in rows:
        match = _DAY_VERSION_KEY_RE.fullmatch(row.get("Key", "")) if isinstance(row, dict) else None
        if match is None or match.group(1) != day.isoformat():
            raise RecordError("day_inventory_invalid")
        if inventory_object_size(row) > MAX_DAY_BYTES:
            raise RecordError("day_too_large")
        versions.append((int(match.group(2)), row["Key"]))
    return sorted(versions, reverse=True)


async def latest_valid_day(storage, cache: MutableObjectCache, day: date):
    """``(version, segments, records, versions)`` of the newest sealed version.

    Only the newest listed version is ever trusted. If it cannot be read or
    fails its checksum or schema, the day is unreadable (a visible gap) rather
    than served from an older version, which could lack records whose
    segments the newer version already absorbed (§6.4).
    """

    versions = await day_versions(storage, day)
    if not versions:
        return None, [], [], versions
    version, key = versions[0]
    try:
        text = await cache.read(key, max_bytes=MAX_DAY_BYTES, keep=False)
        if text is None:
            raise RecordError("day_vanished")
        segments, records = await asyncio.to_thread(parse_day, day, version, text)
    except Exception as exc:
        logger.warning("analytics: newest day version not usable (%s)", type(exc).__name__)
        raise RecordError("day_unreadable") from None
    return version, segments, records, versions


async def _load_day_once(storage, cache: MutableObjectCache, day: date) -> DayLoad:
    try:
        version, sealed, records, _ = await latest_valid_day(storage, cache, day)
    except Exception as exc:
        logger.warning("analytics: day read failed (%s)", type(exc).__name__)
        load = DayLoad(day)
        load.unreadable.append(str(exc) if isinstance(exc, RecordError) else "day_read_failed")
        return load
    load = await load_segment_day(storage, day, skip=frozenset(s.key for s in sealed))
    load.segments = sealed + load.segments
    load.version = version
    for position, record in enumerate(records):
        _keep(load.records, record)
        if position % 256 == 255:
            await asyncio.sleep(0)
    return load


async def load_day(storage, cache: MutableObjectCache, day: date) -> DayLoad:
    """The newest valid sealed version plus every residual segment, coherently.

    A seal or purge publishes a new version before deleting the segments and
    versions it supersedes. If a seal touched the day during this read (its
    epoch moved or a seal was in flight), an older version could be combined
    with segments already deleted, so the whole read is retried a bounded
    number of times and otherwise reported unreadable, never silently
    incomplete (§6.4).
    """

    key = day_key(day)
    for _ in range(COHERENT_READ_ATTEMPTS):
        before = cache.version(key)
        load = await _load_day_once(storage, cache, day)
        after = cache.version(key)
        if before == after and after[1] == 0:
            return load
    load = DayLoad(day)
    load.unreadable.append("day_rewritten_during_read")
    return load


async def load_days(storage, cache: MutableObjectCache, first: date, last: date) -> list:
    """Coherent loads of every UTC day in ``[first, last]``."""

    loads, day = [], first
    while day <= last:
        loads.append(await load_day(storage, cache, day))
        day += timedelta(days=1)
    return loads
