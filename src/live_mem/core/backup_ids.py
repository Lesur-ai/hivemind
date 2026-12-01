"""Shared closed ordinary backup identifier grammar; no storage or authority."""
import re

_SPACE_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$")
_TIMESTAMP_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2}(?:-[0-9a-f]{32})?$"
)


def parse_backup_id(backup_id: str) -> tuple[str | None, str | None, dict | None]:
    """Validate the ordinary or suffixed backup ID before any storage access."""
    if not backup_id or not isinstance(backup_id, str):
        return (
            None,
            None,
            {"status": "error", "message": "backup_id is required"},
        )

    parts = backup_id.split("/", 1)
    if len(parts) != 2:
        return (
            None,
            None,
            {
                "status": "error",
                "message": "Invalid backup_id (expected format: space_id/timestamp)",
            },
        )

    sid, ts = parts
    if not _SPACE_ID_RE.fullmatch(sid):
        return (
            None,
            None,
            {
                "status": "error",
                "message": f"Invalid space_id in backup_id: '{sid[:64]}'",
            },
        )
    if not (_TIMESTAMP_RE.fullmatch(ts) or re.fullmatch(r"full-[0-9a-f]{32}", ts)):
        return (
            None,
            None,
            {
                "status": "error",
                "message": (
                    f"Invalid timestamp in backup_id: '{ts[:32]}' "
                    "(expected: YYYY-MM-DDTHH-MM-SS or a suffixed operation id)"
                ),
            },
        )

    return sid, ts, None
