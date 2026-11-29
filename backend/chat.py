"""Chat Meja (QR) — bantuan cepat & chat singkat dua arah.

Router BERSAMA (shared) yang dipakai oleh `backend/server.py` DAN `api/index.py`
sehingga kedua entrypoint otomatis memiliki endpoint yang sama (pola `reports.py`).

ATURAN YANG DIPATUHI MODUL INI:
- TIDAK mengubah skema / aturan / status tabel `tables` yang sudah ada.
  Sesi & pesan disimpan pada tabel TERPISAH (`chat_sessions`, `chat_messages`)
  yang hanya MERUJUK identitas meja (`tables.id`).
- Satu sesi chat berlaku tepat 5 menit sejak dibuka
  (`expires_at = opened_at + 5 menit`) dan TIDAK diperpanjang tiap pesan masuk.
- Pesan dibatasi maksimum 160 karakter + anti-spam ringan.
- TIDAK menyentuh struk/printer, laporan tutup shift, void, diskon pembelian,
  maupun jurnal keuangan.
- Token meja bersifat PERMANEN: diturunkan secara deterministik dari `tables.id`
  + HMAC rahasia aplikasi. Tidak perlu rotasi dan tidak perlu kolom/tabel tambahan.
"""

import base64
import hashlib
import hmac
import os
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from core import ALL_ROLES, User, db, next_id, require_roles

router = APIRouter(prefix="/api")

STAFF = require_roles(*ALL_ROLES)  # admin, kasir, waiter (semua peran operasional)

# --- Konstanta aturan chat -------------------------------------------------
SESSION_MINUTES = 5
MAX_MESSAGE_LEN = 160
MAX_MESSAGES_PER_SESSION = 40
CUSTOMER_MIN_INTERVAL_SECONDS = 1.5
MESSAGE_PAGE_LIMIT = 200


# --- Model -----------------------------------------------------------------
class ChatSessionDoc(BaseModel):
    """Proyeksi sesi chat (tabel `chat_sessions`)."""

    id: str
    tableId: str
    tableName: str = ""
    status: str = "open"
    opened_at: str
    expires_at: str
    closed_at: Optional[str] = None
    closed_by: str = ""
    last_message: str = ""
    last_message_at: Optional[str] = None
    last_sender: str = ""
    last_customer_at: Optional[str] = None
    unread_count: int = 0
    message_count: int = 0

    model_config = {"extra": "ignore", "populate_by_name": True}

    @classmethod
    def from_row(cls, row: dict) -> "ChatSessionDoc":
        data = dict(row)
        data.setdefault("id", data.get("_id"))
        return cls.model_validate(data)


class ChatMessageDoc(BaseModel):
    """Proyeksi pesan chat (tabel `chat_messages`)."""

    id: str
    sessionId: str
    tableId: str
    sender: str
    senderName: str = ""
    body: str
    created_at: str

    model_config = {"extra": "ignore", "populate_by_name": True}

    @classmethod
    def from_row(cls, row: dict) -> "ChatMessageDoc":
        data = dict(row)
        data.setdefault("id", data.get("_id"))
        return cls.model_validate(data)


class OpenSessionIn(BaseModel):
    token: str = Field(min_length=1)


class CustomerMessageIn(BaseModel):
    token: str = Field(min_length=1)
    sessionId: str = Field(min_length=1)
    body: str = Field(min_length=1, max_length=MAX_MESSAGE_LEN)


class StaffMessageIn(BaseModel):
    body: str = Field(min_length=1, max_length=MAX_MESSAGE_LEN)


# --- Helper -----------------------------------------------------------------
def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat()


def _parse_ts(value) -> Optional[datetime]:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _secret() -> bytes:
    return (os.environ.get("JWT_SECRET") or "babbapos-table-chat").encode("utf-8")


def table_token(table_id: str) -> str:
    """Token meja PERMANEN (deterministik, tanpa rotasi)."""
    sig = hmac.new(_secret(), str(table_id).encode("utf-8"), hashlib.sha256).hexdigest()[:16]
    raw = f"{table_id}.{sig}".encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def resolve_table_id(token: str) -> Optional[str]:
    """Kembalikan `tables.id` dari token, atau None bila token tidak sah."""
    if not token:
        return None
    try:
        padded = token + "=" * (-len(token) % 4)
        raw = base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8")
    except Exception:  # noqa: BLE001 - token sembarang harus ditolak, bukan 500
        return None
    table_id, sep, sig = raw.rpartition(".")
    if not sep or not table_id or not sig:
        return None
    expected = hmac.new(_secret(), table_id.encode("utf-8"), hashlib.sha256).hexdigest()[:16]
    return table_id if hmac.compare_digest(sig, expected) else None


async def _table_by_token(token: str) -> dict:
    table_id = resolve_table_id(token)
    if not table_id:
        raise HTTPException(400, "Token meja tidak valid")
    table = await db.tables.find_one({"_id": table_id})
    if not table:
        raise HTTPException(404, "Meja tidak ditemukan")
    return table


async def _session_or_404(session_id: str) -> dict:
    session = await db.chat_sessions.find_one({"_id": session_id})
    if not session:
        raise HTTPException(404, "Sesi chat tidak ditemukan")
    return session


def _is_active(session: dict, now: Optional[datetime] = None) -> bool:
    if session.get("status") != "open":
        return False
    expires_at = _parse_ts(session.get("expires_at"))
    return expires_at is None or expires_at > (now or _utcnow())


async def _close_session(session_id: str, closed_by: str) -> None:
    await db.chat_sessions.update_one(
        {"_id": session_id},
        {"$set": {"status": "closed", "closed_at": _iso(_utcnow()), "closed_by": closed_by}},
    )


async def _expire_stale_sessions(table_id: str) -> None:
    """Tutup sesi terbuka yang sudah lewat 5 menit (lazy sweep, hemat tulis)."""
    now = _utcnow()
    rows = await db.chat_sessions.find({"tableId": table_id, "status": "open"}).to_list(50)
    for row in rows:
        if not _is_active(row, now):
            await _close_session(row["_id"], "expired")


def _message_out(row: dict) -> ChatMessageDoc:
    return ChatMessageDoc.from_row(row)


# --- Token & QR (staff) -----------------------------------------------------
@router.get("/table-chat/tables")
async def list_chat_tables(_: User = Depends(STAFF)):
    """Daftar meja + token PERMANEN untuk pembuatan gambar QR di sisi frontend."""
    rows = await db.tables.find().sort([("area", 1), ("_id", 1)]).to_list(None)
    out = []
    for t in rows:
        if (t.get("kind") or "table") == "fixture":
            continue
        token = table_token(t["_id"])
        out.append({
            "id": t["_id"],
            "name": t.get("name") or t["_id"],
            "area": t.get("area") or "",
            "token": token,
            "path": f"/t/{token}",
        })
    return out


# --- Sesi (customer) --------------------------------------------------------
@router.get("/table-chat/session")
async def get_customer_session(token: str):
    """Sesi aktif untuk sebuah meja (dipakai halaman chat pelanggan saat dibuka)."""
    table = await _table_by_token(token)
    await _expire_stale_sessions(table["_id"])
    row = await db.chat_sessions.find({"tableId": table["_id"], "status": "open"}).sort("opened_at", -1).to_list(1)
    session = row[0] if row else None
    return {
        "table": {"id": table["_id"], "name": table.get("name") or table["_id"], "area": table.get("area") or ""},
        "session": ChatSessionDoc.from_row(session).model_dump() if session else None,
        "sessionMinutes": SESSION_MINUTES,
        "maxMessageLength": MAX_MESSAGE_LEN,
    }


@router.post("/table-chat/sessions")
async def open_customer_session(payload: OpenSessionIn):
    """Buka sesi baru (5 menit). Sesi terbuka lama pada meja yang sama ditutup."""
    table = await _table_by_token(payload.token)
    await _expire_stale_sessions(table["_id"])
    now = _utcnow()
    session = ChatSessionDoc(
        id=await next_id("CHAT", 4),
        tableId=table["_id"],
        tableName=table.get("name") or table["_id"],
        status="open",
        opened_at=_iso(now),
        expires_at=_iso(now + timedelta(minutes=SESSION_MINUTES)),
    )
    await db.chat_sessions.insert_one(session.model_dump())
    return session


# --- Pesan (customer) -------------------------------------------------------
@router.get("/table-chat/messages")
async def customer_messages(token: str, sessionId: str):
    table = await _table_by_token(token)
    session = await _session_or_404(sessionId)
    if session.get("tableId") != table["_id"]:
        raise HTTPException(403, "Sesi ini bukan milik meja tersebut")
    active = _is_active(session)
    if not active and session.get("status") == "open":
        await _close_session(sessionId, "expired")
        session = {**session, "status": "closed", "closed_by": "expired"}
    rows = await db.chat_messages.find({"sessionId": sessionId}).sort("_id", 1).to_list(MESSAGE_PAGE_LIMIT)
    return {
        "session": ChatSessionDoc.from_row(session).model_dump(),
        "messages": [_message_out(r).model_dump() for r in rows],
        "active": active,
    }


@router.post("/table-chat/messages")
async def customer_send_message(payload: CustomerMessageIn):
    text = payload.body.strip()
    if not text:
        raise HTTPException(400, "Pesan tidak boleh kosong")
    if len(text) > MAX_MESSAGE_LEN:
        raise HTTPException(400, f"Pesan maksimal {MAX_MESSAGE_LEN} karakter")

    table = await _table_by_token(payload.token)
    session = await _session_or_404(payload.sessionId)
    if session.get("tableId") != table["_id"]:
        raise HTTPException(403, "Sesi ini bukan milik meja tersebut")
    if not _is_active(session):
        if session.get("status") == "open":
            await _close_session(payload.sessionId, "expired")
        raise HTTPException(409, "Sesi chat sudah berakhir. Silakan mulai sesi baru.")

    # Anti-spam ringan: batasi interval kirim & jumlah pesan per sesi.
    last_at = _parse_ts(session.get("last_customer_at"))
    now = _utcnow()
    if last_at and (now - last_at).total_seconds() < CUSTOMER_MIN_INTERVAL_SECONDS:
        raise HTTPException(429, "Terlalu cepat. Tunggu sebentar sebelum mengirim pesan lagi.")
    if int(session.get("message_count") or 0) >= MAX_MESSAGES_PER_SESSION:
        raise HTTPException(429, f"Batas {MAX_MESSAGES_PER_SESSION} pesan per sesi tercapai. Mulai sesi baru.")

    message = ChatMessageDoc(
        id=await next_id("CHATMSG", 6),
        sessionId=payload.sessionId,
        tableId=table["_id"],
        sender="customer",
        senderName="Pelanggan",
        body=text,
        created_at=_iso(now),
    )
    await db.chat_messages.insert_one(message.model_dump())
    await db.chat_sessions.update_one(
        {"_id": payload.sessionId},
        {
            "$set": {
                "last_message": text,
                "last_message_at": message.created_at,
                "last_sender": "customer",
                "last_customer_at": message.created_at,
            },
            "$inc": {"unread_count": 1, "message_count": 1},
        },
    )
    return message


# --- Sesi & pesan (staff operasional) ---------------------------------------
@router.get("/table-chat/sessions")
async def list_chat_sessions(status: str = "active", _: User = Depends(STAFF)):
    """Daftar sesi chat untuk menu "Chat Meja" (default: sesi aktif saja)."""
    rows = await db.chat_sessions.find({"status": "open"}).sort("opened_at", -1).to_list(MESSAGE_PAGE_LIMIT)
    now = _utcnow()
    out = []
    for row in rows:
        active = _is_active(row, now)
        if status == "active" and not active:
            continue
        item = ChatSessionDoc.from_row(row).model_dump()
        item["active"] = active
        out.append(item)
    return out


@router.get("/table-chat/sessions/{session_id}/messages")
async def staff_messages(session_id: str, _: User = Depends(STAFF)):
    session = await _session_or_404(session_id)
    rows = await db.chat_messages.find({"sessionId": session_id}).sort("_id", 1).to_list(MESSAGE_PAGE_LIMIT)
    # Membuka percakapan menandai pesan pelanggan sudah dibaca (mematikan notifikasi).
    if int(session.get("unread_count") or 0) != 0:
        await db.chat_sessions.update_one({"_id": session_id}, {"$set": {"unread_count": 0}})
        session = {**session, "unread_count": 0}
    return {
        "session": ChatSessionDoc.from_row(session).model_dump(),
        "messages": [_message_out(r).model_dump() for r in rows],
        "active": _is_active(session),
    }


@router.post("/table-chat/sessions/{session_id}/messages")
async def staff_send_message(session_id: str, payload: StaffMessageIn, user: User = Depends(STAFF)):
    text = payload.body.strip()
    if not text:
        raise HTTPException(400, "Pesan tidak boleh kosong")
    if len(text) > MAX_MESSAGE_LEN:
        raise HTTPException(400, f"Pesan maksimal {MAX_MESSAGE_LEN} karakter")
    session = await _session_or_404(session_id)
    if not _is_active(session):
        if session.get("status") == "open":
            await _close_session(session_id, "expired")
        raise HTTPException(409, "Sesi chat sudah berakhir dan tidak bisa dibalas.")

    now = _utcnow()
    message = ChatMessageDoc(
        id=await next_id("CHATMSG", 6),
        sessionId=session_id,
        tableId=session.get("tableId") or "",
        sender="staff",
        senderName=user.name,
        body=text,
        created_at=_iso(now),
    )
    await db.chat_messages.insert_one(message.model_dump())
    await db.chat_sessions.update_one(
        {"_id": session_id},
        {
            "$set": {
                "last_message": text,
                "last_message_at": message.created_at,
                "last_sender": "staff",
                "unread_count": 0,
            },
            "$inc": {"message_count": 1},
        },
    )
    return message


@router.post("/table-chat/sessions/{session_id}/read")
async def mark_session_read(session_id: str, _: User = Depends(STAFF)):
    await _session_or_404(session_id)
    await db.chat_sessions.update_one({"_id": session_id}, {"$set": {"unread_count": 0}})
    return {"ok": True}


@router.post("/table-chat/sessions/{session_id}/close")
async def close_chat_session(session_id: str, user: User = Depends(STAFF)):
    session = await _session_or_404(session_id)
    if session.get("status") != "closed":
        await _close_session(session_id, user.id)
    return ChatSessionDoc.from_row(await db.chat_sessions.find_one({"_id": session_id}))
