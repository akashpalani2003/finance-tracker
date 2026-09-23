"""Payment-app notifications the phone captured, logged for study and nothing else.

Bank SMS misses some payments — UPI Lite sends no SMS per payment at all — and
the one live view into Google Pay is the notifications it posts. Nobody knows
yet whether it posts one for every outgoing payment, or what they say. So the
phone forwards them and this module appends each to
data/notification_capture.jsonl, the same way SMS capture built a corpus before
any parser was trusted.

It deliberately cannot create a transaction: there is no mode to flip. Parsing
these is a later decision, made after reading what actually arrived.
"""
import json
import re
from datetime import datetime
from typing import Any, Dict, Optional

from backend import db

# Only what's a live credential. Promos and "payment received" are exactly what
# the log is meant to show, so this is narrower than parser.SKIP_PATTERNS.
CREDENTIAL_PATTERNS = [
    re.compile(p, re.IGNORECASE)
    for p in [r"\bOTP\b", r"one\s*time\s*password", r"verification\s+code"]
]

TEXT_FIELDS = ("title", "text", "big_text", "sub_text")


def capture_path():
    """Resolved per call so tests can repoint db.DATA_DIR at a tmp_path."""
    return db.DATA_DIR / "notification_capture.jsonl"


def carries_credential(fields: Dict[str, Optional[str]]) -> bool:
    return any(p.search(fields.get(name) or "") for name in TEXT_FIELDS
               for p in CREDENTIAL_PATTERNS)


def record(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Append one notification to the capture log.

    Unlike SMS capture this raises on a write failure: there is no row to
    protect, and the phone should keep the notification and retry rather than
    believe it was stored.
    """
    withheld = carries_credential(payload)
    entry = {
        "at": datetime.now().isoformat(timespec="seconds"),
        "package": payload.get("package"),
        "posted_at": payload.get("posted_at"),
        "key": payload.get("key"),
        "withheld": withheld,
    }
    for name in TEXT_FIELDS:
        entry[name] = None if withheld else payload.get(name)

    path = capture_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return {"status": "captured", "withheld": withheld}
