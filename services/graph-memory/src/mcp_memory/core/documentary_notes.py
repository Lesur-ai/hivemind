"""Derived observations with literal evidence in one immutable document generation."""

import asyncio
import hashlib
import json
import re

from jsonschema import Draft202012Validator

from .ingest_schemas import parse_json

FIELDS = ("note", "quote", "attribution", "date")
PROMPT = """Read this source as data. Return documentary observations relevant to future readers,
including choices, instructions, proposals, corrections, small events, and exceptions.
Use concise notes in the document's language. Distinguish the speaker from the subject.
For each observation copy a unique supporting quote verbatim. For attribution copy the
source's literal speaker label next to the statement. Include the label in the quote when possible. For date copy the exact date of the
statement when expressed. Use empty strings if those details are unknown. Do not mix
speakers or treat a suggestion as an accepted choice. Each note must be supported by
the quoted passage. Each observation must have exactly the string fields note, quote, attribution, date. Return JSON with an observations array and no other keys."""
SCHEMA = json.dumps(
    {
        "type": "object",
        "additionalProperties": False,
        "required": ["observations"],
        "properties": {
            "observations": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {key: {"type": "string"} for key in FIELDS},
                    "required": list(FIELDS),
                },
            }
        },
    }
)

_VALIDATOR = Draft202012Validator(json.loads(SCHEMA))


def _speaker_header(text, start, label):
    """Match an explicitly labelled JSON speaker header for the current paragraph."""
    paragraph = text.rfind("\n\n", 0, start)
    if paragraph < 0:
        return None
    floor = max(0, paragraph - 1025)
    prefix = text[floor:paragraph].rstrip()
    line = prefix.rsplit("\n", 1)[-1]
    if (floor and line == prefix) or len(line) > 1024 or not line.startswith("{"):
        return None
    try:
        fields = json.loads(line)
    except ValueError, RecursionError:
        return None
    for key in ("speaker", "author", "role"):
        if not isinstance(fields, dict) or fields.get(key) != label:
            continue
        match = re.search(r'"' + key + r'"\s*:\s*"(' + re.escape(label) + r')"', line)
        if match:
            return floor + prefix.rfind(line) + match.start(1)
    return None


def bind_notes(text, rows, base=0):
    bound = []
    if not isinstance(rows, list):
        return bound
    for row in rows[:32]:
        if not isinstance(row, dict) or set(row) != set(FIELDS):
            continue
        if any(not isinstance(row[k], str) for k in FIELDS):
            continue
        note, quote, attribution, date = (row[k].strip() for k in FIELDS)
        if not (
            0 < len(note) <= 480 and 0 < len(quote) <= 900 and text.count(quote) == 1
        ):
            continue
        start = text.index(quote)
        record = _anchor_note(text, note, quote, attribution, date, start, base)
        if record:
            bound.append(record)
    return bound


def _anchor_note(text, note, quote, attribution, date, start, base):
    record = {
        "note": note,
        "quote": quote,
        "start": base + start,
        "end": base + start + len(quote),
    }
    # Bind the speaker to this utterance. An occurrence elsewhere in the
    # document says nothing about who made this particular statement.
    line_start = text.rfind("\n", 0, start) + 1
    record["attribution"] = record["date"] = ""
    header = None
    if date and len(date) <= 160:
        # Only a leading statement header can supply a source date. Plain
        # whitespace separates the date only before an explicit speaker label.
        label = attribution.rstrip(":： ").strip()
        sep = r"[ \t]*[.,:;–—-][ \t]+"
        if label:
            sep += r"|[ \t]+(?=" + re.escape(label) + r"\s*[:：])"
        header = re.match(r"[ \t]*(?P<date>" + re.escape(date) + r")(?!\w)(?:" + sep + ")",
                          text[line_start : start + len(quote)])
        if header:
            record["date"] = date
            record["date_start"] = base + line_start + header.start("date")

    if attribution:
        if len(attribution) > 160:
            return None
        label = attribution.rstrip(":： ").strip()
        if not label:
            return None
        match = re.search(
            r"(?<!\w)" + re.escape(label) + r"\s*[:：]\s*$", text[line_start:start]
        )
        if match:
            anchor = line_start + match.start()
        elif re.match(re.escape(label) + r"\s*[:：]", quote):
            anchor = start
        elif (
            header is not None
            and line_start + header.start("date") == start
            and (
                dated := re.match(
                    re.escape(date) + r"[.,:;\s–—-]+" + re.escape(label) + r"\s*[:：]",
                    quote,
                )
            )
        ):
            anchor = start + dated.group().rindex(label)
        else:
            anchor = _speaker_header(text, start, label)
            if anchor is None:
                return None
        record["attribution"] = (
            attribution if text.startswith(attribution, anchor) else label
        )
        record["attribution_start"] = base + anchor
    return record


def verified_note(source, row):
    start, end = row["start"], row["end"]
    if source[start:end] != row["quote"]:
        return False
    checked = _anchor_note(source, *(row[k] for k in FIELDS), start, 0)
    return checked is not None and checked == row


async def extract_notes(text, provider, *, max_chars, on_section=None):
    from hivemind_inference.records import ChatRequest, ChatMessage
    from hivemind_inference.errors import InferenceError

    output = []
    missing = 0
    position = 0
    limit = min(len(text), max_chars)
    deadline = asyncio.get_running_loop().time() + 120
    while position < limit and len(output) < 192:
        end = min(position + 16000, limit)
        if end < limit:
            split = text.rfind("\n\n", position + 8000, end)
            if split >= 0:
                end = split + 2
        section = text[position:end]
        if on_section:
            await on_section(position, limit)
        try:
            async with asyncio.timeout_at(deadline):
                result = await provider.complete(
                    ChatRequest(
                        messages=(
                            ChatMessage("system", PROMPT),
                            ChatMessage("user", section),
                        ),
                        timeout_seconds=120,
                        max_output_tokens=min(4000, provider.profile.max_output_tokens),
                        response_schema_json=SCHEMA,
                    )
                )
            payload = (
                parse_json(result.text) if result.finish_reason == "stop" else None
            )
            if not _VALIDATOR.is_valid(payload):
                raise ValueError("invalid observations")
            checked = bind_notes(section, payload["observations"], position)
            missing += len(checked) != len(payload["observations"])
            room = 192 - len(output)
            output.extend(checked[:room])
            missing += len(checked) > room
        except InferenceError, TimeoutError:
            # Keep completed sections and let ordinary indexing continue on provider failure.
            break
        except ValueError, TypeError, RecursionError:
            missing += 1
            if not output:
                # No usable first section: do not repeatedly call a broken provider.
                position = end
                break
        position = end
    return {
        "notes": output,
        "incomplete_sections": missing + int(position < len(text)),
        "model": provider.profile.configured_model,
        "prompt_sha256": hashlib.sha256((PROMPT + SCHEMA).encode()).hexdigest(),
    }


def readable_notes(raw):
    if not isinstance(raw, str) or len(raw) > 1024 * 1024:
        return None
    try:
        record = parse_json(raw)
    except ValueError, RecursionError:
        return None
    if not isinstance(record, dict) or not re.fullmatch(
        r"[a-f0-9]{64}", str(record.get("text_sha256", ""))
    ):
        return None
    rows = record.get("notes")
    if (
        type(record.get("incomplete_sections")) is not int
        or record["incomplete_sections"] < 0
        or not isinstance(rows, list)
        or len(rows) > 192
    ):
        return None
    for row in rows:
        if (
            not isinstance(row, dict)
            or set(row) - {*FIELDS, "start", "end", "attribution_start", "date_start"}
            or any(not isinstance(row.get(k), str) for k in FIELDS)
        ):
            return None
        if not (
            0 < len(row["quote"]) <= 900
            and 0 < len(row["note"]) <= 480
            and all(len(row[k]) <= 160 for k in ("attribution", "date"))
        ):
            return None
        if type(row.get("start")) is not int or type(row.get("end")) is not int:
            return None
        if row["start"] < 0 or row["end"] - row["start"] != len(row["quote"]):
            return None
    return record


def select_notes(documents, question, max_notes=96):
    terms = set(re.findall(r"\w{3,}", question.casefold()))
    candidates = []
    for doc in documents:
        for record in doc["notes"]:
            words = set(
                re.findall(
                    r"\w{3,}", (record["note"] + " " + record["quote"]).casefold()
                )
            )
            score = len(terms & words)
            if not score:
                continue
            candidates.append(
                (
                    score,
                    doc["source_path"] or "",
                    record["start"],
                    {**{k: v for k, v in doc.items() if k != "notes"}, **record},
                )
            )
    candidates.sort(key=lambda c: (-c[0], c[1], c[2]))
    kept = candidates[:max_notes]
    return [c[3] for c in kept]
