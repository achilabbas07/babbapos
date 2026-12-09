"""Tutup Buku (Closing Book) — periode akuntansi & snapshot saldo bulanan.

Modul ini adalah ROUTER SHARED (pola ``reports.py`` / ``journal_report.py`` /
``chat.py``): di-import dan di-mount oleh KEDUA entrypoint (``backend/server.py``
dan ``api/index.py``), sehingga paritas server/mirror otomatis tanpa duplikasi.

Modul ini TIDAK membuat / mengubah objek database apa pun. Ia HANYA memanggil
objek yang sudah terpasang di Supabase:
  * tabel ``public.accounting_periods``           (status periode open/closed)
  * tabel ``public.monthly_account_snapshots``    (snapshot saldo per akun)
  * fungsi ``public.check_period_close_readiness(p_period_month text)``
  * fungsi ``public.close_monthly_period(p_period_month text, p_closed_by text,
    p_notes text)``

Endpoint (semua khusus ADMIN):
  * ``GET  /api/finance/accounting-periods`` — daftar periode + jumlah snapshot.
  * ``GET  /api/finance/accounting-periods/{period_month}/readiness`` — cek
    kesiapan tutup buku (``can_close``, ``blocking_period``, ``openbill_count``,
    ``unbalanced_entry_count``, ``message``).
  * ``POST /api/finance/accounting-periods/{period_month}/close`` — jalankan
    tutup buku bulanan (``close_monthly_period``).
  * ``GET  /api/finance/accounting-periods/{period_month}/snapshots`` — data
    ringkasan snapshot akun untuk periode tersebut.

Respon validasi gagal (``can_close = false``) dan error PostgreSQL (termasuk
``P0001`` saat periode berstatus ``closed``) dipetakan menjadi pesan yang jelas
dan ramah pengguna.
"""

import re
from datetime import date
from typing import Any, Optional

import asyncpg
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from core import User, db, require_roles

router = APIRouter(prefix="/api", tags=["Tutup Buku"])
ADMIN = require_roles("admin")

# Format periode yang diterima fungsi database: ``YYYY-MM`` (bulan 01..12).
PERIOD_MONTH_PATTERN = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")

# Batas maksimum baris snapshot yang dikembalikan sekali baca (pengaman; jumlah
# akun nyata jauh di bawah ini).
SNAPSHOT_ROW_LIMIT = 500


class ClosePeriodIn(BaseModel):
    """Payload tutup buku. ``notes`` opsional."""

    notes: Optional[str] = Field(None, max_length=500)


def normalize_period_month(period_month: str) -> str:
    """Validasi & normalkan ``period_month`` ke ``YYYY-MM``.

    Menerima ``YYYY-MM`` atau ``YYYY-MM-DD`` (dipotong ke bulan). Nilai tidak
    valid -> HTTP 400 dengan pesan ramah.
    """
    value = str(period_month or "").strip()
    if re.match(r"^\d{4}-(0[1-9]|1[0-2])-\d{2}$", value):
        value = value[:7]
    if not PERIOD_MONTH_PATTERN.match(value):
        raise HTTPException(400, "Format periode harus YYYY-MM (contoh: 2026-11).")
    return value


def _iso(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def _period_row(row: Any) -> dict[str, Any]:
    record = dict(row)
    return {
        "period_month": record.get("period_month"),
        "period_start": _iso(record.get("period_start")),
        "period_end": _iso(record.get("period_end")),
        "status": record.get("status") or "open",
        "closed_at": record.get("closed_at").isoformat() if record.get("closed_at") else None,
        "closed_by": record.get("closed_by"),
        "notes": record.get("notes"),
        "reopened_at": record.get("reopened_at").isoformat() if record.get("reopened_at") else None,
        "reopened_by": record.get("reopened_by"),
        "snapshot_account_count": int(record.get("snapshot_account_count") or 0),
    }


def _handle_postgres_error(error: asyncpg.PostgresError, action: str) -> HTTPException:
    """Memetakan error PostgreSQL ke HTTPException dengan pesan ramah."""
    sqlstate = getattr(error, "sqlstate", None)
    # P0001 = RAISE EXCEPTION dari fungsi/trigger (mis. periode sudah ditutup).
    if sqlstate == "P0001":
        return HTTPException(409, str(error) or "Periode sudah ditutup (closed).")
    # Objek database belum terpasang (fungsi/tabel tidak ditemukan).
    if sqlstate in {"42P01", "42883"}:
        return HTTPException(
            500,
            "Fitur Tutup Buku belum siap: tabel/fungsi database belum terpasang.",
        )
    if sqlstate in {"42804", "42703"}:
        return HTTPException(400, f"Struktur data tidak sesuai saat {action}.")
    return HTTPException(500, f"Gagal {action} karena masalah pada database.")


@router.get("/finance/accounting-periods")
async def list_accounting_periods(_: User = Depends(ADMIN)):
    """Daftar seluruh periode akuntansi beserta jumlah akun snapshot-nya."""
    await db.connect()
    try:
        async with db.pool.acquire() as connection:
            rows = await connection.fetch(
                """
                select
                  ap.period_month,
                  ap.period_start,
                  ap.period_end,
                  ap.status,
                  ap.closed_at,
                  ap.closed_by,
                  ap.notes,
                  ap.reopened_at,
                  ap.reopened_by,
                  coalesce(snap.snapshot_account_count, 0) as snapshot_account_count
                from public.accounting_periods as ap
                left join (
                  select period_month, count(*) as snapshot_account_count
                  from public.monthly_account_snapshots
                  group by period_month
                ) as snap on snap.period_month = ap.period_month
                order by ap.period_month desc
                """
            )
    except asyncpg.PostgresError as error:
        raise _handle_postgres_error(error, "memuat daftar periode") from error

    return {"periods": [_period_row(row) for row in rows]}


@router.get("/finance/accounting-periods/{period_month}/readiness")
async def check_period_readiness(period_month: str, _: User = Depends(ADMIN)):
    """Cek kesiapan tutup buku untuk satu periode (``period_month`` YYYY-MM)."""
    period = normalize_period_month(period_month)
    await db.connect()
    try:
        async with db.pool.acquire() as connection:
            row = await connection.fetchrow(
                "select * from public.check_period_close_readiness($1)",
                period,
            )
    except asyncpg.PostgresError as error:
        raise _handle_postgres_error(error, "memeriksa kesiapan periode") from error

    if row is None:
        return {
            "period_month": period,
            "can_close": False,
            "blocking_period": None,
            "openbill_count": 0,
            "unbalanced_entry_count": 0,
            "message": "Status kesiapan periode tidak tersedia.",
        }

    return {
        "period_month": period,
        "can_close": bool(row["can_close"]),
        "blocking_period": row["blocking_period"],
        "openbill_count": int(row["openbill_count"] or 0),
        "unbalanced_entry_count": int(row["unbalanced_entry_count"] or 0),
        "message": row["message"],
    }


@router.post("/finance/accounting-periods/{period_month}/close")
async def close_period(period_month: str, body: Optional[ClosePeriodIn] = None, user: User = Depends(ADMIN)):
    """Jalankan tutup buku bulanan (``close_monthly_period``).

    Bila validasi kesiapan gagal (``success = false``) -> 409 dengan pesan dari
    database. Error PostgreSQL ``P0001`` (mis. periode sudah ``closed``) juga
    dipetakan ke 409 ramah pengguna.
    """
    period = normalize_period_month(period_month)
    notes = (body.notes if body and body.notes else None)
    if notes is not None:
        notes = notes.strip() or None

    await db.connect()
    try:
        async with db.pool.acquire() as connection:
            row = await connection.fetchrow(
                "select * from public.close_monthly_period($1, $2, $3)",
                period,
                user.id,
                notes,
            )
    except asyncpg.PostgresError as error:
        raise _handle_postgres_error(error, "menutup periode") from error

    if row is None or not bool(row["success"]):
        message = (row["message"] if row is not None else None) or "Tutup buku ditolak oleh validasi."
        raise HTTPException(409, message)

    return {
        "success": True,
        "period_month": row["out_period_month"] or period,
        "snapshot_account_count": int(row["snapshot_account_count"] or 0),
        "message": row["message"],
        "closed_by": user.id,
        "notes": notes,
    }


@router.get("/finance/accounting-periods/{period_month}/snapshots")
async def period_snapshots(period_month: str, _: User = Depends(ADMIN)):
    """Data ringkasan snapshot akun untuk satu periode (``period_month``)."""
    period = normalize_period_month(period_month)
    await db.connect()
    try:
        async with db.pool.acquire() as connection:
            rows = await connection.fetch(
                """
                select
                  account_code,
                  account_name,
                  account_type,
                  opening_debit,
                  opening_credit,
                  period_debit,
                  period_credit,
                  closing_debit,
                  closing_credit,
                  net_balance,
                  entry_count,
                  row_count
                from public.monthly_account_snapshots
                where period_month = $1
                order by account_code nulls last, account_name
                limit $2
                """,
                period,
                SNAPSHOT_ROW_LIMIT,
            )
    except asyncpg.PostgresError as error:
        raise _handle_postgres_error(error, "memuat snapshot periode") from error

    def _num(value):
        return float(value) if value is not None else 0.0

    snapshots = [
        {
            "account_code": row["account_code"],
            "account_name": row["account_name"],
            "account_type": row["account_type"],
            "opening_debit": _num(row["opening_debit"]),
            "opening_credit": _num(row["opening_credit"]),
            "period_debit": _num(row["period_debit"]),
            "period_credit": _num(row["period_credit"]),
            "closing_debit": _num(row["closing_debit"]),
            "closing_credit": _num(row["closing_credit"]),
            "net_balance": _num(row["net_balance"]),
            "entry_count": int(row["entry_count"] or 0),
            "row_count": int(row["row_count"] or 0),
        }
        for row in rows
    ]

    return {"period_month": period, "account_count": len(snapshots), "snapshots": snapshots}
