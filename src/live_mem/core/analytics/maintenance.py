# -*- coding: utf-8 -*-
"""Daily seal, purge and retention of analytics objects (contract §6.4).

This is the only analytics code that deletes, and only on positive evidence:

- a segment is deleted after the day file that merged it was written and read
  back with every merged record (or its purge) accounted for;
- a record is dropped when it can never be served: no generation, or a
  generation object read successfully shows it closed, superseded or replaced;
- a day older than the retention is deleted by age.

Ambiguous evidence (unreadable day file, failed listing, unreadable
generation) leaves every object in place. Analytics is derived: nothing here
reads or writes a space prefix.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta


from .records import RecordError
from .store import (
    DAY_PREFIX,
    MAX_DAY_BYTES,
    MAX_SEGMENTS_PER_DAY,
    SEGMENT_PREFIX,
    MutableObjectCache,
    _keep,
    day_key,
    day_version_key,
    day_versions,
    encode_day,
    latest_valid_day,
    load_segment_day,
)

logger = logging.getLogger("live_mem.analytics")

SEAL_DELAY = timedelta(hours=2)
SEAL_WRITE_ATTEMPTS = 3
MAX_DAYS_LISTED = 100_000  # runaway guard only (about 270 years of days); the listing pages itself (#3752)


@dataclass
class MaintenanceReport:
    sealed_days: list = field(default_factory=list)
    deleted_segments: int = 0
    purged_records: int = 0
    expired_days: list = field(default_factory=list)
    skipped: list = field(default_factory=list)


def retention_cutoff(now: datetime, retention_days: int) -> date:
    """Days strictly before this date are expired."""

    return now.date() - timedelta(days=retention_days)


async def _purgeable(registry, records) -> set:
    """Ids of records that can never be served again."""

    verdicts: dict[str, tuple[str | None, bool]] = {}
    drop = set()
    for record in records:
        if "space" not in record:
            continue
        if record.get("gen") is None:
            drop.add(record["id"])  # stamped without a generation: never served
            continue
        space = record["space"]
        if space not in verdicts:
            verdicts[space] = await registry.open_generation(space)
        open_gen, conclusive = verdicts[space]
        if conclusive and record["gen"] != open_gen:
            drop.add(record["id"])
    return drop


async def _day_names(storage, prefix: str) -> set[date] | None:
    try:
        names = await storage.list_prefixes(prefix, max_prefixes=MAX_DAYS_LISTED)
        raw = [n[len(prefix):].rstrip("/") for n in names]
    except Exception as exc:
        logger.warning("analytics: maintenance listing failed (%s)", type(exc).__name__)
        return None
    days = set()
    for name in raw:
        try:
            days.add(date.fromisoformat(name))
        except ValueError:
            continue  # not an analytics day; never deleted from here
    return days


async def seal_day(storage, cache: MutableObjectCache, registry, day: date, now: datetime,
                   report: MaintenanceReport) -> None:
    """Union-seal one closed day into a new immutable version.

    The new version is published under its own key and read back byte for
    byte before anything is deleted; the last valid version is never
    overwritten, so a failed seal leaves the day exactly as readable as it was.
    """

    try:
        await _retry_withdrawals(storage, cache, day)
        valid, sealed, records, versions = await latest_valid_day(storage, cache, day)
    except Exception as exc:
        # Never reseal or purge from inputs that may miss the newest version.
        report.skipped.append((day.isoformat(), "day_unreadable"))
        logger.warning("analytics: day left untouched (%s)", type(exc).__name__)
        return
    residual = await load_segment_day(storage, day)
    if any(code in ("listing_failed", "inventory_limit") for code in residual.unreadable):
        report.skipped.append((day.isoformat(), "listing_failed"))
        return
    union: dict = {}
    for record in records:
        _keep(union, record)
    for record in residual.records.values():
        _keep(union, record)
    drop = await _purgeable(registry, union.values())
    # The newest version is the valid one: every older version is superseded.
    superseded = [key for v, key in versions if valid is not None and v < valid]
    if not residual.segments and not drop:
        await _delete_all(storage, superseded, report, "version")
        return
    merged = {s.key: s for s in sealed}
    for info in residual.segments:
        merged[info.key] = info
    kept = [r for record_id, r in union.items() if record_id not in drop]
    # Never reuse a version number: not one listed, nor one whose withdrawal
    # is still unresolved (its DELETE may have applied without a reply), so a
    # pending withdrawal can never hit a verified replacement.
    pending = [_version_of(k) for k in cache.unverified if k.startswith(day_key(day))]
    version = max([v for v, _ in versions] + pending, default=-1) + 1
    try:
        body = await asyncio.to_thread(encode_day, day=day, version=version,
            segments=list(merged.values()), records=kept, sealed_at=now)
    except RecordError:
        report.skipped.append((day.isoformat(), "day_too_large"))
        return
    if len(body.encode("utf-8")) > MAX_DAY_BYTES:
        # Readers refuse it: publishing it could only hide the day.
        report.skipped.append((day.isoformat(), "day_too_large"))
        logger.warning("analytics: sealed day would exceed the read bound; segments kept")
        return
    key = day_version_key(day, version)
    async with cache.rewriting(day_key(day)):
        for _attempt in range(SEAL_WRITE_ATTEMPTS):
            try:
                await storage.put(key, body, content_type="application/x-ndjson")
                back = await cache.read(key, max_bytes=MAX_DAY_BYTES, keep=False)
            except Exception as exc:
                logger.warning("analytics: seal write or read-back failed (%s)", type(exc).__name__)
                back = None
            if back == body:
                break
        else:
            # Withdraw the version this run wrote and could not verify; nothing
            # was deleted on its account, so the previous version and the
            # residual segments stay complete. If it cannot be withdrawn,
            # readers ignore it when its checksum fails, or see it complete.
            report.skipped.append((day.isoformat(), "seal_unverified"))
            cache.unverified.add(key)
            await _retry_withdrawals(storage, cache, day)
            return
        report.sealed_days.append(day.isoformat())
        report.purged_records += len(drop)
        # The verified version holds every merged segment and supersedes
        # every older version.
        await _delete_all(storage, [info.key for info in residual.segments], report, "segment")
        await _delete_all(storage, [k for _, k in versions], report, "version")


def _version_of(key: str) -> int:
    return int(key.rsplit("/", 1)[1].removesuffix(".jsonl"))


async def _retry_withdrawals(storage, cache: MutableObjectCache, day: date) -> None:
    """Withdraw this process's unverified versions of ``day`` (bounded by them)."""

    for key in sorted(k for k in cache.unverified if k.startswith(day_key(day))):
        try:
            async with cache.rewriting(day_key(day)):
                await storage.delete(key)
            cache.unverified.discard(key)
        except Exception as exc:
            logger.warning("analytics: unverified version not withdrawn (%s)", type(exc).__name__)


async def _delete_all(storage, keys, report: MaintenanceReport, kind: str) -> None:
    for key in keys:
        try:
            await storage.delete(key)
            if kind == "segment":
                report.deleted_segments += 1
        except Exception as exc:
            # Still listed by the verified version: the next run retries.
            logger.warning("analytics: superseded %s not deleted (%s)", kind, type(exc).__name__)


async def _expire_day(storage, day: date, report: MaintenanceReport) -> None:
    try:
        segments = await storage.list_objects(
            f"{SEGMENT_PREFIX}{day.isoformat()}/", max_keys=MAX_SEGMENTS_PER_DAY
        )
        for row in segments:
            await storage.delete(row["Key"])
        for _, key in await day_versions(storage, day):
            await storage.delete(key)
        report.expired_days.append(day.isoformat())
    except Exception as exc:
        report.skipped.append((day.isoformat(), "expiry_failed"))
        logger.warning("analytics: expired day not deleted (%s)", type(exc).__name__)


async def run_maintenance(storage, cache: MutableObjectCache, registry, *, now: datetime,
                          retention_days: int) -> MaintenanceReport:
    """One daily run: expire old days, then seal and purge every closed day."""

    report = MaintenanceReport()
    segment_days = await _day_names(storage, SEGMENT_PREFIX)
    sealed_days = await _day_names(storage, DAY_PREFIX)
    if segment_days is None or sealed_days is None:
        report.skipped.append(("*", "listing_failed"))
        return report
    cutoff = retention_cutoff(now, retention_days)
    today = now.date()
    for day in sorted(segment_days | sealed_days):
        if day < cutoff:
            await _expire_day(storage, day, report)
        elif day < today:
            await seal_day(storage, cache, registry, day, now, report)
    return report
