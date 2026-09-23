"""Read-only Gmail access for pulling forwarded bank SMS / bank alert emails.

One-time setup (see README): create a free Google Cloud project, enable the
Gmail API, create OAuth "Desktop app" credentials, download the JSON to
data/credentials.json. The first run opens a browser for consent and caches
the token at data/token.json.
"""
import base64
import re
from typing import Any, Dict, List, Optional

from backend.config import CREDENTIALS_PATH, TOKEN_PATH

SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]


class GmailNotConfigured(Exception):
    pass


def get_service(interactive: bool = True):
    """Build a Gmail client.

    `interactive=False` refuses to start the one-time browser consent flow.
    That flow blocks until the user completes it in a browser, which would hang
    an HTTP request forever, so the web app authorizes nothing — it asks the
    user to run the terminal command once instead.
    """
    try:
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from google_auth_oauthlib.flow import InstalledAppFlow
        from googleapiclient.discovery import build
    except ImportError as e:
        raise GmailNotConfigured(f"Google API libraries not installed: {e}")

    creds = None
    if TOKEN_PATH.exists():
        creds = Credentials.from_authorized_user_file(str(TOKEN_PATH), SCOPES)
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            if not CREDENTIALS_PATH.exists():
                raise GmailNotConfigured(
                    f"Missing {CREDENTIALS_PATH}. Follow the Gmail API setup steps in the README."
                )
            if not interactive:
                raise GmailNotConfigured(
                    "Gmail isn't authorized yet. Run this once in a terminal to grant "
                    "access, then use Sync now:\n"
                    "    ./.venv/bin/python -m backend.run_sync"
                )
            flow = InstalledAppFlow.from_client_secrets_file(str(CREDENTIALS_PATH), SCOPES)
            creds = flow.run_local_server(port=0)
        TOKEN_PATH.write_text(creds.to_json())
    return build("gmail", "v1", credentials=creds, cache_discovery=False)


def _walk_payload(payload: Dict[str, Any], out: Dict[str, Any]) -> None:
    """Collect plain-text body, HTML body, and attachment stubs from a MIME tree."""
    mime = payload.get("mimeType", "")
    body = payload.get("body", {})
    filename = payload.get("filename") or ""
    if filename and body.get("attachmentId"):
        out["attachments"].append(
            {"filename": filename, "attachment_id": body["attachmentId"], "mime": mime}
        )
    elif body.get("data"):
        decoded = base64.urlsafe_b64decode(body["data"]).decode("utf-8", errors="replace")
        if mime == "text/plain" and not out["text"]:
            out["text"] = decoded
        elif mime == "text/html" and not out["html"]:
            out["html"] = decoded
    for part in payload.get("parts", []) or []:
        _walk_payload(part, out)


def _header(headers: List[Dict[str, str]], name: str) -> str:
    for h in headers:
        if h.get("name", "").lower() == name.lower():
            return h.get("value", "")
    return ""


BATCH_SIZE = 50  # Gmail allows 100 per batch; 50 keeps each round trip modest.


def _to_message(msg: Dict[str, Any]) -> Dict[str, Any]:
    headers = msg.get("payload", {}).get("headers", [])
    parts: Dict[str, Any] = {"text": "", "html": "", "attachments": []}
    _walk_payload(msg.get("payload", {}), parts)
    text = parts["text"]
    if not text and parts["html"]:
        text = re.sub(r"<[^>]+>", " ", parts["html"])
    return {
        "id": msg["id"],
        "internal_date_ms": int(msg.get("internalDate", 0)),
        "subject": _header(headers, "Subject"),
        "sender": _header(headers, "From"),
        "body_text": text or msg.get("snippet", ""),
        "body_html": parts["html"],
        "attachments": parts["attachments"],
    }


def _fetch_batch(service, ids: List[str]) -> List[Dict[str, Any]]:
    """Fetch many messages in one HTTP round trip.

    Sync time is entirely network-bound — one request per message made a manual
    sync take seconds and a first-run backlog take minutes. Batching collapses
    that into a handful of round trips. Falls back to individual gets if the
    batch endpoint is unavailable, since correctness matters more than speed.
    """
    collected: Dict[str, Dict[str, Any]] = {}
    failures: List[str] = []

    def callback(request_id, response, exception):
        if exception is not None:
            failures.append(request_id)
        elif response:
            collected[request_id] = response

    try:
        batch = service.new_batch_http_request(callback=callback)
        for msg_id in ids:
            batch.add(
                service.users().messages().get(userId="me", id=msg_id, format="full"),
                request_id=msg_id,
            )
        batch.execute()
    except Exception:
        failures = list(ids)
        collected = {}

    for msg_id in failures:
        try:
            collected[msg_id] = (
                service.users().messages().get(userId="me", id=msg_id, format="full").execute()
            )
        except Exception:
            continue  # a single unreadable message shouldn't abort the sync

    # Preserve the order Gmail listed them in.
    return [_to_message(collected[i]) for i in ids if i in collected]


def fetch_messages(service, query: str, after_epoch: int) -> List[Dict[str, Any]]:
    """Fetch messages matching `query` received after `after_epoch` (unix seconds).

    Returns dicts: {id, internal_date_ms, subject, sender, body_text, body_html,
    attachments: [{filename, attachment_id, mime}]}.
    """
    full_query = f"{query} after:{after_epoch}"
    ids: List[str] = []
    page_token = None
    while True:
        resp = (
            service.users()
            .messages()
            .list(userId="me", q=full_query, maxResults=100, pageToken=page_token)
            .execute()
        )
        ids.extend(stub["id"] for stub in resp.get("messages", []))
        page_token = resp.get("nextPageToken")
        if not page_token:
            break

    messages: List[Dict[str, Any]] = []
    for start in range(0, len(ids), BATCH_SIZE):
        messages.extend(_fetch_batch(service, ids[start : start + BATCH_SIZE]))
    return messages


def download_attachment(service, message_id: str, attachment_id: str) -> bytes:
    att = (
        service.users()
        .messages()
        .attachments()
        .get(userId="me", messageId=message_id, id=attachment_id)
        .execute()
    )
    return base64.urlsafe_b64decode(att["data"])
