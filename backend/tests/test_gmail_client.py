"""Gmail fetching: batching, ordering, and graceful degradation.

Sync time is network-bound, so messages are fetched in batches. These tests use
a fake service to prove the batch path, the per-message fallback, and that a
single unreadable message can't abort a sync.
"""
import base64

import pytest

from backend.ingest import gmail_client


def raw_message(msg_id, text, subject="[BANKSMS] Canara", attachment=False):
    body = {"data": base64.urlsafe_b64encode(text.encode()).decode()}
    payload = {
        "mimeType": "text/plain",
        "headers": [{"name": "Subject", "value": subject}, {"name": "From", "value": "a@b.test"}],
        "body": body,
    }
    if attachment:
        payload = {
            "mimeType": "multipart/mixed",
            "headers": payload["headers"],
            "body": {},
            "parts": [
                {"mimeType": "text/plain", "body": body},
                {
                    "mimeType": "text/csv",
                    "filename": "statement.csv",
                    "body": {"attachmentId": f"att-{msg_id}"},
                },
            ],
        }
    return {"id": msg_id, "internalDate": "1782000000000", "payload": payload, "snippet": text[:50]}


class FakeRequest:
    def __init__(self, service, msg_id):
        self.service, self.msg_id = service, msg_id

    def execute(self):
        self.service.individual_gets += 1
        if self.msg_id in self.service.broken:
            raise RuntimeError("message unreadable")
        return self.service.store[self.msg_id]


class FakeBatch:
    def __init__(self, service, callback):
        self.service, self.callback, self.items = service, callback, []

    def add(self, request, request_id):
        self.items.append(request_id)

    def execute(self):
        self.service.batch_calls += 1
        for msg_id in self.items:
            if msg_id in self.service.broken:
                self.callback(msg_id, None, RuntimeError("boom"))
            else:
                self.callback(msg_id, self.service.store[msg_id], None)


class FakeService:
    """Minimal stand-in for the googleapiclient Gmail resource."""

    def __init__(self, messages, broken=(), batch_supported=True):
        self.store = {m["id"]: m for m in messages}
        self.order = [m["id"] for m in messages]
        self.broken = set(broken)
        self.batch_supported = batch_supported
        self.batch_calls = 0
        self.individual_gets = 0
        self.list_calls = 0

    # -- resource surface --
    def users(self):
        return self

    def messages(self):
        return self

    def list(self, userId, q, maxResults, pageToken=None):
        self.list_calls += 1
        service = self

        class _List:
            def execute(self):
                start = int(pageToken or 0)
                page = service.order[start : start + maxResults]
                nxt = start + maxResults
                out = {"messages": [{"id": i} for i in page]}
                if nxt < len(service.order):
                    out["nextPageToken"] = str(nxt)
                return out

        return _List()

    def get(self, userId, id, format):
        return FakeRequest(self, id)

    def new_batch_http_request(self, callback):
        if not self.batch_supported:
            raise RuntimeError("batch endpoint unavailable")
        return FakeBatch(self, callback)


def test_messages_are_fetched_in_batches_not_one_by_one():
    service = FakeService([raw_message(f"m{i}", f"txn {i}") for i in range(120)])

    messages = gmail_client.fetch_messages(service, "label:bank-alerts", 0)

    assert len(messages) == 120
    assert service.individual_gets == 0
    # 120 messages at BATCH_SIZE=50 -> 3 batch round trips, not 120.
    assert service.batch_calls == 3


def test_order_is_preserved():
    service = FakeService([raw_message(f"m{i}", f"txn {i}") for i in range(10)])

    messages = gmail_client.fetch_messages(service, "q", 0)

    assert [m["id"] for m in messages] == [f"m{i}" for i in range(10)]


def test_falls_back_to_individual_gets_when_batching_unavailable():
    service = FakeService(
        [raw_message(f"m{i}", f"txn {i}") for i in range(3)], batch_supported=False
    )

    messages = gmail_client.fetch_messages(service, "q", 0)

    assert len(messages) == 3
    assert service.individual_gets == 3


def test_one_failed_message_is_retried_individually():
    service = FakeService([raw_message(f"m{i}", f"txn {i}") for i in range(5)], broken=["m2"])

    messages = gmail_client.fetch_messages(service, "q", 0)

    # m2 fails in the batch, is retried alone, fails again, and is skipped —
    # the other four still sync.
    assert [m["id"] for m in messages] == ["m0", "m1", "m3", "m4"]
    assert service.individual_gets == 1


def test_body_and_attachments_are_extracted():
    service = FakeService([raw_message("m1", "An amount of INR 250.00 was DEBITED", attachment=True)])

    (message,) = gmail_client.fetch_messages(service, "q", 0)

    assert message["body_text"] == "An amount of INR 250.00 was DEBITED"
    assert message["subject"] == "[BANKSMS] Canara"
    assert message["attachments"] == [
        {"filename": "statement.csv", "attachment_id": "att-m1", "mime": "text/csv"}
    ]


def test_pagination_collects_every_page():
    service = FakeService([raw_message(f"m{i}", f"txn {i}") for i in range(250)])

    messages = gmail_client.fetch_messages(service, "q", 0)

    assert len(messages) == 250
    assert service.list_calls == 3  # 100 + 100 + 50


def test_no_messages_makes_no_batch_calls():
    service = FakeService([])

    assert gmail_client.fetch_messages(service, "q", 0) == []
    assert service.batch_calls == 0


def test_non_interactive_refuses_to_open_the_consent_flow(tmp_path, monkeypatch):
    """The browser consent flow blocks until a human completes it, which would
    hang a web request forever. The web app must get an error instead."""
    credentials = tmp_path / "credentials.json"
    credentials.write_text("{}")
    monkeypatch.setattr(gmail_client, "CREDENTIALS_PATH", credentials)
    monkeypatch.setattr(gmail_client, "TOKEN_PATH", tmp_path / "token.json")

    def explode(*args, **kwargs):
        raise AssertionError("consent flow must not start when interactive=False")

    monkeypatch.setattr(
        "google_auth_oauthlib.flow.InstalledAppFlow.from_client_secrets_file", explode
    )

    with pytest.raises(gmail_client.GmailNotConfigured, match="isn't authorized yet"):
        gmail_client.get_service(interactive=False)


def test_missing_credentials_reports_the_path(tmp_path, monkeypatch):
    monkeypatch.setattr(gmail_client, "CREDENTIALS_PATH", tmp_path / "nope.json")
    monkeypatch.setattr(gmail_client, "TOKEN_PATH", tmp_path / "token.json")

    with pytest.raises(gmail_client.GmailNotConfigured, match="Missing"):
        gmail_client.get_service(interactive=False)
