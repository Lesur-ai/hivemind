# -*- coding: utf-8 -*-
"""Durable analytics intake rows in the operational ``pending`` table (OP4).

One writer *take* is one atomic transaction of at most 100 rows. A row is one
part of one *chunk*: the records, drops and HTTP deltas of the writer's
interval ``[from, to)`` within one UTC day. Records are finalized before the
commit, so their id, generation and writer never change afterwards.

Consecutive rows of one ``(writer, seq)`` form one segment group. Its S3
segment parts are a pure function of those rows (:func:`build_segment`), so a
retry after an ambiguous PUT or a restart rewrites the same keys and bytes.
"""

from __future__ import annotations

import json
from datetime import timedelta

from hivemind_storage.operational import MAX_PAYLOAD, PendingEvent

from . import records as rec
from .records import INSTANCE_SCOPE, WRITER_RE, RecordError, iso, next_midnight, parse_time
from .store import SegmentInfo, encode_segment, segment_key

SOURCE = "analytics.intake"
EVENT_PREFIX = "analytics/v1/"
KIND = "analytics_intake"
MAX_PATH_BUCKETS = 64
OTHER_BUCKET = "__other__"


class Spool:
    """The writer's only door to the operational pending table.

    ``begin`` is :meth:`OperationalRuntime.begin`: it returns an owned
    operation whose outcome survives the caller's cancellation.
    """

    def __init__(self, begin):
        self.start = begin

    async def call(self, method: str, *args, **kwargs):
        return await self.start(method, *args, **kwargs).wait()


def event_id(writer: str, chunk: int, part: int) -> str:
    return f"{EVENT_PREFIX}{writer}/{chunk:010d}/{part:04d}"


def after_writer(writer: str) -> str:
    """A page cursor sorting after every row of ``writer``."""

    return f"{EVENT_PREFIX}{writer}/~"


def seq_label(seq: int) -> str:
    return f"seq-{seq:010d}"


def encode(value) -> str:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


def fold_bucket(paths: dict, bucket: str) -> str:
    """The bucket a path may use: at most 64, the last one shared by the rest."""

    if bucket in paths or len(paths) < MAX_PATH_BUCKETS - 1 or bucket == OTHER_BUCKET:
        return bucket
    return OTHER_BUCKET


def add_stats(paths: dict, bucket: str, stats: dict) -> None:
    bucket = fold_bucket(paths, bucket)
    target = paths.get(bucket)
    if target is None:
        paths[bucket] = {
            "requests": stats["requests"], "errors_4xx": stats["errors_4xx"],
            "errors_5xx": stats["errors_5xx"], "latency_ms_sum": stats["latency_ms_sum"],
            "latency_hist": list(stats["latency_hist"]),
        }
        return
    for name in ("requests", "errors_4xx", "errors_5xx", "latency_ms_sum"):
        target[name] += stats[name]
    target["latency_hist"] = [a + b for a, b in zip(target["latency_hist"], stats["latency_hist"])]


def row_event(payload: dict) -> PendingEvent:
    body = encode(payload).encode("utf-8")
    if len(body) > MAX_PAYLOAD:
        raise RecordError("intake_row_too_large")
    return PendingEvent(
        event_id(payload["writer"], payload["chunk"], payload["part"]), INSTANCE_SCOPE,
        payload["writer"], SOURCE, seq_label(payload["seq"]), parse_time(payload["to"]), body,
    )


def _count(value, *, minimum=0) -> int:
    if type(value) is not int or value < minimum:
        raise RecordError("intake_row_invalid")
    return value


def decode_row(event: PendingEvent) -> dict:
    """Validate one retained row; any violation fails the whole group closed."""

    try:
        payload = json.loads(event.payload.decode("utf-8"))
    except (UnicodeError, ValueError):
        raise RecordError("intake_row_invalid") from None
    if type(payload) is not dict or payload.get("v") != 1 or payload.get("kind") != KIND:
        raise RecordError("unknown_version")
    writer = payload.get("writer")
    if type(writer) is not str or not WRITER_RE.fullmatch(writer):
        raise RecordError("intake_row_invalid")
    seq, chunk = _count(payload.get("seq")), _count(payload.get("chunk"))
    part, parts = _count(payload.get("part")), _count(payload.get("parts"), minimum=1)
    start, end = parse_time(payload.get("from")), parse_time(payload.get("to"))
    if (part >= parts or start > end or end > next_midnight(start) or event.source != SOURCE
            or (event.event_id, event.space_id, event.incarnation, event.source_revision, event.occurred_at)
            != (event_id(writer, chunk, part), INSTANCE_SCOPE, writer, seq_label(seq), end)):
        raise RecordError("intake_row_invalid")
    records = payload.get("records")
    dropped = payload.get("dropped_by_space")
    service = payload.get("service")
    if type(records) is not list or type(dropped) is not dict or any(
            type(k) is not str or type(n) is not int or n < 1 for k, n in dropped.items()):
        raise RecordError("intake_row_invalid")
    for record in records:
        rec.parse_stored_record(record)
        if record["writer"] != writer:
            raise RecordError("intake_row_invalid")
    if service is not None:
        if type(service) is not dict or type(service.get("paths")) is not dict:
            raise RecordError("intake_row_invalid")
        rec.service_interval(start=service.get("from"), end=service.get("to"), paths=service["paths"])
    return payload


def group_parts(records: int, has_service: bool, max_records: int) -> int:
    total = records + (1 if has_service else 0)
    return max(1, -(-total // max_records))


def build_segment(rows: list[dict], *, max_records: int) -> list[tuple[str, str, SegmentInfo, list]]:
    """The S3 parts of one group, from its rows in event-id order.

    Returns ``(key, body, info, records)`` per part. Missing parts, holes
    between chunks, another writer, sequence or day refuse the group.
    """

    if not rows:
        raise RecordError("intake_group_empty")
    writer, seq = rows[0]["writer"], rows[0]["seq"]
    start = parse_time(rows[0]["from"])
    records, dropped, services = [], {}, []
    position, cursor = 0, start
    while position < len(rows):
        head = rows[position]
        parts = head["parts"]
        chunk = rows[position:position + parts]
        if (len(chunk) != parts or [r["part"] for r in chunk] != list(range(parts))
                or any((r["writer"], r["seq"], r["chunk"], r["from"], r["to"])
                       != (writer, seq, head["chunk"], head["from"], head["to"]) for r in chunk)
                or parse_time(head["from"]) != cursor):
            raise RecordError("intake_group_invalid")
        cursor = parse_time(head["to"])
        for row in chunk:
            records.extend(row["records"])
            for scope, count in row["dropped_by_space"].items():
                dropped[scope] = dropped.get(scope, 0) + count
            if row["service"] is not None:
                services.append(row["service"])
        position += parts
    end = cursor
    if end > next_midnight(start):
        raise RecordError("intake_group_invalid")
    if services:
        paths: dict = {}
        for service in services:
            for bucket, stats in service["paths"].items():
                add_stats(paths, bucket, stats)
        service_from = min([start] + [parse_time(s["from"]) for s in services])
        record = rec.service_interval(start=service_from, end=end, paths=paths)
        record["recorded_at"] = iso(end - timedelta(milliseconds=1))
        records.append(rec.finalize(record, writer=writer, gen=None))
    chunks = [records[i:i + max_records] for i in range(0, len(records), max_records)] or [[]]
    if len(chunks) != group_parts(len(records) - (1 if services else 0), bool(services), max_records):
        raise RecordError("intake_group_invalid")
    built = []
    for part, chunk in enumerate(chunks):
        drops = dropped if part == 0 else {}
        body = encode_segment(writer=writer, seq=seq + part, start=start, end=end, records=chunk,
                              dropped_by_space=drops, part=part, parts=len(chunks))
        key = segment_key(start.date(), writer, seq + part)
        built.append((key, body, SegmentInfo(key, writer, seq + part, start, end, drops, part, len(chunks)), chunk))
    return built


def scopes(rows) -> dict:
    counts: dict = {}
    for row in rows:
        for record in row["records"]:
            scope = record.get("space", INSTANCE_SCOPE)
            counts[scope] = counts.get(scope, 0) + 1
    return counts
