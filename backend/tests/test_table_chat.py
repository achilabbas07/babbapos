import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException

import chat
from chat import router
from core import User


ADMIN = User(id="admin", name="Admin", role="admin")
KASIR = User(id="kasir", name="Kasir", role="kasir")


# --- Fake DB (in-memory) ----------------------------------------------------
class FakeCursor:
    def __init__(self, rows):
        self.rows = list(rows)
        self.order = []

    def sort(self, key, direction=1):
        items = key if isinstance(key, list) else [(key, direction)]
        self.order += items
        return self

    async def to_list(self, length=None):
        rows = list(self.rows)
        for key, direction in reversed(self.order):
            rows.sort(key=lambda r: (r.get(key) is None, r.get(key)), reverse=direction < 0)
        return rows[:length] if length else rows


def _matches(row, flt):
    for k, v in (flt or {}).items():
        # Proyeksi dokumen menyimpan pk sebagai `id` (BaseDocument), tetapi
        # endpoint memfilter dengan `_id` (alias Mongo-style). Perlakukan sama.
        actual_key = "id" if k == "_id" and "_id" not in row else k
        if isinstance(v, dict):
            if "$in" in v and row.get(actual_key) not in v["$in"]:
                return False
            if "$ne" in v and row.get(actual_key) == v["$ne"]:
                return False
            continue
        if row.get(actual_key) != v:
            return False
    return True


class FakeCollection:
    def __init__(self, rows=None):
        self.rows = list(rows or [])
        self.filters = []

    def find(self, flt=None, projection=None):
        self.filters.append(flt)
        return FakeCursor([r for r in self.rows if _matches(r, flt)])

    async def find_one(self, flt=None, projection=None):
        for r in self.rows:
            if _matches(r, flt):
                return dict(r)
        return None

    async def insert_one(self, doc, connection=None):
        self.rows.append(dict(doc))
        return True

    async def update_one(self, flt, update, upsert=False, connection=None):
        n = 0
        for r in self.rows:
            if _matches(r, flt):
                for k, v in update.get("$set", {}).items():
                    r[k] = v
                for k, v in update.get("$inc", {}).items():
                    r[k] = (r.get(k) or 0) + v
                n += 1
        return n


class FakeDB:
    def __init__(self, tables=None, sessions=None, messages=None):
        self.tables = FakeCollection(tables or [])
        self.chat_sessions = FakeCollection(sessions or [])
        self.chat_messages = FakeCollection(messages or [])


TABLES = [
    {"_id": "TBL-001", "name": "Meja 1", "area": "Indoor", "status": "available", "kind": "table"},
    {"_id": "TBL-002", "name": "Meja 2", "area": "Outdoor", "status": "available", "kind": "table"},
    {"_id": "FIX-001", "name": "Kasir", "area": "Indoor", "status": "available", "kind": "fixture"},
]


def _run(coro_factory, fake_db):
    original_db = chat.db
    original_next = chat.next_id
    counter = {"n": 0}

    async def fake_next_id(prefix, width=3):
        counter["n"] += 1
        return f"{prefix}-{counter['n']:0{width}d}"

    chat.db = fake_db
    chat.next_id = fake_next_id
    try:
        return asyncio.run(coro_factory())
    finally:
        chat.db = original_db
        chat.next_id = original_next


def _open_session(fake_db, table_id="TBL-001"):
    token = chat.table_token(table_id)
    return _run(lambda: chat.open_customer_session(chat.OpenSessionIn(token=token)), fake_db)


# --- Token ------------------------------------------------------------------
def test_table_token_is_permanent_and_deterministic():
    assert chat.table_token("TBL-001") == chat.table_token("TBL-001")
    assert chat.table_token("TBL-001") != chat.table_token("TBL-002")


def test_resolve_table_id_roundtrip():
    token = chat.table_token("TBL-009")
    assert chat.resolve_table_id(token) == "TBL-009"


def test_resolve_table_id_rejects_tampered_token():
    token = chat.table_token("TBL-001")
    tampered = token[:-1] + ("A" if token[-1] != "A" else "B")
    assert chat.resolve_table_id(tampered) is None
    assert chat.resolve_table_id("not-a-token") is None
    assert chat.resolve_table_id("") is None


# --- Routes registered ------------------------------------------------------
def test_chat_routes_registered():
    paths = {r.path for r in router.routes}
    for expected in [
        "/api/table-chat/tables",
        "/api/table-chat/session",
        "/api/table-chat/sessions",
        "/api/table-chat/messages",
        "/api/table-chat/sessions/{session_id}/messages",
        "/api/table-chat/sessions/{session_id}/close",
        "/api/table-chat/sessions/{session_id}/read",
    ]:
        assert expected in paths


# --- Token listing ----------------------------------------------------------
def test_list_chat_tables_excludes_fixtures():
    fake = FakeDB(tables=TABLES)
    rows = _run(lambda: chat.list_chat_tables(_=ADMIN), fake)
    assert [r["id"] for r in rows] == ["TBL-001", "TBL-002"]
    assert rows[0]["token"] == chat.table_token("TBL-001")
    assert rows[0]["path"] == f"/t/{chat.table_token('TBL-001')}"


# --- Session lifecycle ------------------------------------------------------
def test_open_session_sets_five_minute_expiry():
    fake = FakeDB(tables=TABLES)
    session = _open_session(fake)
    opened = datetime.fromisoformat(session.opened_at)
    expires = datetime.fromisoformat(session.expires_at)
    assert (expires - opened) == timedelta(minutes=chat.SESSION_MINUTES)
    assert session.status == "open"
    assert session.tableId == "TBL-001"


def test_open_session_rejects_invalid_token():
    fake = FakeDB(tables=TABLES)
    with pytest.raises(HTTPException) as err:
        _run(lambda: chat.open_customer_session(chat.OpenSessionIn(token="bad")), fake)
    assert err.value.status_code == 400


def test_get_customer_session_returns_none_when_empty():
    fake = FakeDB(tables=TABLES)
    result = _run(lambda: chat.get_customer_session(token=chat.table_token("TBL-001")), fake)
    assert result["session"] is None
    assert result["table"]["name"] == "Meja 1"
    assert result["maxMessageLength"] == chat.MAX_MESSAGE_LEN


def test_get_customer_session_returns_open_session():
    fake = FakeDB(tables=TABLES)
    _open_session(fake)
    result = _run(lambda: chat.get_customer_session(token=chat.table_token("TBL-001")), fake)
    assert result["session"]["status"] == "open"


# --- Messaging --------------------------------------------------------------
def test_customer_send_message_increments_unread():
    fake = FakeDB(tables=TABLES)
    session = _open_session(fake)
    msg = _run(
        lambda: chat.customer_send_message(
            chat.CustomerMessageIn(token=chat.table_token("TBL-001"), sessionId=session.id, body="  Tolong air  ")
        ),
        fake,
    )
    assert msg.body == "Tolong air"
    stored = fake.chat_sessions.rows[0]
    assert stored["unread_count"] == 1
    assert stored["message_count"] == 1
    assert stored["last_sender"] == "customer"


def test_customer_message_enforces_length_limit():
    fake = FakeDB(tables=TABLES)
    session = _open_session(fake)
    # Pydantic menolak panjang > 160 (FastAPI menerjemahkannya menjadi 422).
    with pytest.raises(Exception):
        _run(
            lambda: chat.customer_send_message(
                chat.CustomerMessageIn(token=chat.table_token("TBL-001"), sessionId=session.id, body="x" * 161)
            ),
            fake,
        )


def test_customer_message_rejected_for_wrong_table():
    fake = FakeDB(tables=TABLES)
    session = _open_session(fake, "TBL-001")
    with pytest.raises(HTTPException) as err:
        _run(
            lambda: chat.customer_send_message(
                chat.CustomerMessageIn(token=chat.table_token("TBL-002"), sessionId=session.id, body="hai")
            ),
            fake,
        )
    assert err.value.status_code == 403


def test_customer_message_rate_limited():
    fake = FakeDB(tables=TABLES)
    session = _open_session(fake)
    _run(
        lambda: chat.customer_send_message(
            chat.CustomerMessageIn(token=chat.table_token("TBL-001"), sessionId=session.id, body="pertama")
        ),
        fake,
    )
    with pytest.raises(HTTPException) as err:
        _run(
            lambda: chat.customer_send_message(
                chat.CustomerMessageIn(token=chat.table_token("TBL-001"), sessionId=session.id, body="kedua")
            ),
            fake,
        )
    assert err.value.status_code == 429


def test_customer_message_rejected_when_session_expired():
    expired = {
        "_id": "CHAT-1",
        "tableId": "TBL-001",
        "status": "open",
        "opened_at": "2026-01-01T00:00:00+00:00",
        "expires_at": "2026-01-01T00:05:00+00:00",
        "message_count": 0,
    }
    fake = FakeDB(tables=TABLES, sessions=[expired])
    with pytest.raises(HTTPException) as err:
        _run(
            lambda: chat.customer_send_message(
                chat.CustomerMessageIn(token=chat.table_token("TBL-001"), sessionId="CHAT-1", body="hai")
            ),
            fake,
        )
    assert err.value.status_code == 409
    assert fake.chat_sessions.rows[0]["status"] == "closed"


def test_customer_message_blocked_at_session_limit():
    session_row = {
        "_id": "CHAT-1",
        "tableId": "TBL-001",
        "status": "open",
        "opened_at": datetime.now(timezone.utc).isoformat(),
        "expires_at": (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat(),
        "message_count": chat.MAX_MESSAGES_PER_SESSION,
    }
    fake = FakeDB(tables=TABLES, sessions=[session_row])
    with pytest.raises(HTTPException) as err:
        _run(
            lambda: chat.customer_send_message(
                chat.CustomerMessageIn(token=chat.table_token("TBL-001"), sessionId="CHAT-1", body="hai")
            ),
            fake,
        )
    assert err.value.status_code == 429


# --- Staff operations -------------------------------------------------------
def test_staff_list_active_sessions_filters_expired():
    now = datetime.now(timezone.utc)
    sessions = [
        {"_id": "S-ACTIVE", "tableId": "TBL-001", "status": "open", "opened_at": now.isoformat(),
         "expires_at": (now + timedelta(minutes=5)).isoformat(), "unread_count": 2},
        {"_id": "S-EXPIRED", "tableId": "TBL-002", "status": "open", "opened_at": (now - timedelta(minutes=10)).isoformat(),
         "expires_at": (now - timedelta(minutes=5)).isoformat(), "unread_count": 0},
    ]
    fake = FakeDB(tables=TABLES, sessions=sessions)
    rows = _run(lambda: chat.list_chat_sessions(status="active", _=ADMIN), fake)
    assert [r["id"] for r in rows] == ["S-ACTIVE"]
    assert rows[0]["active"] is True


def test_staff_reply_clears_unread_and_sets_sender():
    now = datetime.now(timezone.utc)
    sessions = [
        {"_id": "S-1", "tableId": "TBL-001", "status": "open", "opened_at": now.isoformat(),
         "expires_at": (now + timedelta(minutes=5)).isoformat(), "unread_count": 3, "message_count": 1},
    ]
    fake = FakeDB(tables=TABLES, sessions=sessions)
    msg = _run(lambda: chat.staff_send_message("S-1", chat.StaffMessageIn(body="Siap, sebentar ya"), user=KASIR), fake)
    assert msg.sender == "staff"
    assert msg.senderName == "Kasir"
    stored = fake.chat_sessions.rows[0]
    assert stored["unread_count"] == 0
    assert stored["last_sender"] == "staff"


def test_staff_reply_rejected_when_expired():
    expired = {
        "_id": "S-1", "tableId": "TBL-001", "status": "open",
        "opened_at": "2026-01-01T00:00:00+00:00", "expires_at": "2026-01-01T00:05:00+00:00",
    }
    fake = FakeDB(tables=TABLES, sessions=[expired])
    with pytest.raises(HTTPException) as err:
        _run(lambda: chat.staff_send_message("S-1", chat.StaffMessageIn(body="hai"), user=KASIR), fake)
    assert err.value.status_code == 409


def test_mark_session_read_resets_unread():
    now = datetime.now(timezone.utc)
    fake = FakeDB(tables=TABLES, sessions=[{
        "_id": "S-1", "tableId": "TBL-001", "status": "open", "unread_count": 5,
        "opened_at": now.isoformat(), "expires_at": (now + timedelta(minutes=5)).isoformat(),
    }])
    _run(lambda: chat.mark_session_read("S-1", _=ADMIN), fake)
    assert fake.chat_sessions.rows[0]["unread_count"] == 0


def test_close_session_marks_closed():
    now = datetime.now(timezone.utc)
    fake = FakeDB(tables=TABLES, sessions=[{
        "_id": "S-1", "tableId": "TBL-001", "status": "open", "unread_count": 1,
        "opened_at": now.isoformat(), "expires_at": (now + timedelta(minutes=5)).isoformat(),
    }])
    result = _run(lambda: chat.close_chat_session("S-1", user=ADMIN), fake)
    assert result.status == "closed"
    assert fake.chat_sessions.rows[0]["closed_by"] == "admin"


def test_staff_messages_marks_read():
    now = datetime.now(timezone.utc)
    sessions = [
        {"_id": "S-1", "tableId": "TBL-001", "status": "open", "opened_at": now.isoformat(),
         "expires_at": (now + timedelta(minutes=5)).isoformat(), "unread_count": 4},
    ]
    messages = [
        {"_id": "M-1", "sessionId": "S-1", "tableId": "TBL-001", "sender": "customer",
         "senderName": "Pelanggan", "body": "hai", "created_at": now.isoformat()},
    ]
    fake = FakeDB(tables=TABLES, sessions=sessions, messages=messages)
    result = _run(lambda: chat.staff_messages("S-1", _=ADMIN), fake)
    assert len(result["messages"]) == 1
    assert result["session"]["unread_count"] == 0
    assert fake.chat_sessions.rows[0]["unread_count"] == 0
