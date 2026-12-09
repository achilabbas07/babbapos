"""Tutup Buku: guard admin, lazy call ke RPC, dan pemetaan error.

Endpoint yang dijaga:
  * ``GET  /api/finance/accounting-periods`` — daftar periode + jumlah snapshot.
  * ``GET  /api/finance/accounting-periods/{period_month}/readiness`` — panggil
    fungsi DB ``check_period_close_readiness``.
  * ``POST /api/finance/accounting-periods/{period_month}/close`` — panggil
    ``close_monthly_period``.
  * ``GET  /api/finance/accounting-periods/{period_month}/snapshots`` — baca
    ``monthly_account_snapshots``.

Semua dijaga ``Depends(ADMIN)`` (non-admin 403). Validasi ``can_close = false``
dan error PostgreSQL ``P0001`` (periode sudah closed) dipetakan ke 409 ramah.
Modul ini juga memastikan paritas mirror Vercel (``api/index.py``) karena router
yang sama di-mount oleh kedua entrypoint.
"""

import asyncio
import inspect
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path

import asyncpg
import pytest
from fastapi import HTTPException

import closing_book
from core import User
from closing_book import router

MIRROR = Path(__file__).resolve().parents[2] / "api" / "index.py"

ADMIN = User(id="admin-1", name="Admin", role="admin")
KASIR = User(id="kasir-1", name="Kasir", role="kasir")


class AsyncContext:
    def __init__(self, value=None):
        self.value = value

    async def __aenter__(self):
        return self.value

    async def __aexit__(self, *_args):
        return False


class FakeConnection:
    """Koneksi palsu: `fetchrow`/`fetch` menjawab berdasarkan isi query."""

    def __init__(self, *, periods=None, readiness=None, close_result=None, snapshots=None, error=None):
        self.periods = periods or []
        self.readiness = readiness
        self.close_result = close_result
        self.snapshots = snapshots or []
        self.error = error
        self.calls = []

    async def fetchrow(self, query, *args):
        self.calls.append(("fetchrow", query, args))
        if self.error:
            raise self.error
        lowered = query.lower()
        if "check_period_close_readiness" in lowered:
            return self.readiness
        if "close_monthly_period" in lowered:
            return self.close_result
        return None

    async def fetch(self, query, *args):
        self.calls.append(("fetch", query, args))
        if self.error:
            raise self.error
        lowered = query.lower()
        if "from public.accounting_periods" in lowered:
            return self.periods
        if "from public.monthly_account_snapshots" in lowered:
            return self.snapshots
        return []


class FakePool:
    def __init__(self, connection):
        self.connection = connection

    def acquire(self):
        return AsyncContext(self.connection)


def _patch_db(monkeypatch, connection):
    async def connect():
        return None

    monkeypatch.setattr(closing_book.db, "connect", connect)
    monkeypatch.setattr(closing_book.db, "pool", FakePool(connection))


# --- Route & guard ----------------------------------------------------------
def test_closing_book_routes_registered():
    paths = {r.path for r in router.routes}
    assert "/api/finance/accounting-periods" in paths
    assert "/api/finance/accounting-periods/{period_month}/readiness" in paths
    assert "/api/finance/accounting-periods/{period_month}/close" in paths
    assert "/api/finance/accounting-periods/{period_month}/snapshots" in paths


def test_all_endpoints_require_admin_dependency():
    functions = [
        closing_book.list_accounting_periods,
        closing_book.check_period_readiness,
        closing_book.close_period,
        closing_book.period_snapshots,
    ]
    for func in functions:
        params = inspect.signature(func).parameters
        assert any(
            getattr(p.default, "dependency", None) is closing_book.ADMIN for p in params.values()
        ), func.__name__


def test_vercel_mirror_mounts_closing_book_router():
    text = MIRROR.read_text(encoding="utf-8")
    assert "from closing_book import router as closing_book_router" in text
    assert "app.include_router(closing_book_router)" in text


def test_normalize_period_month_accepts_full_date():
    assert closing_book.normalize_period_month("2026-11") == "2026-11"
    assert closing_book.normalize_period_month(" 2026-11-30 ") == "2026-11"


@pytest.mark.parametrize("bad", ["2026-13", "2026-00", "2026-1", "202611", "", "nope"])
def test_normalize_period_month_rejects_invalid(bad):
    with pytest.raises(HTTPException) as exc:
        closing_book.normalize_period_month(bad)
    assert exc.value.status_code == 400


# --- GET periods ------------------------------------------------------------
def test_list_periods_maps_rows(monkeypatch):
    connection = FakeConnection(periods=[
        {
            "period_month": "2026-10",
            "period_start": date(2026, 10, 1),
            "period_end": date(2026, 10, 31),
            "status": "closed",
            "closed_at": datetime(2026, 12, 9, 13, 48, 55, tzinfo=timezone.utc),
            "closed_by": "admin_test",
            "notes": "Uji tutup buku Oktober",
            "reopened_at": None,
            "reopened_by": None,
            "snapshot_account_count": 3,
        },
    ])
    _patch_db(monkeypatch, connection)

    result = asyncio.run(closing_book.list_accounting_periods(_=ADMIN))
    assert len(result["periods"]) == 1
    period = result["periods"][0]
    assert period["period_month"] == "2026-10"
    assert period["status"] == "closed"
    assert period["closed_by"] == "admin_test"
    assert period["notes"] == "Uji tutup buku Oktober"
    assert period["snapshot_account_count"] == 3
    assert period["period_start"] == "2026-10-01"


def test_list_periods_maps_database_error(monkeypatch):
    connection = FakeConnection(error=asyncpg.UndefinedTableError("relation x does not exist"))
    _patch_db(monkeypatch, connection)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(closing_book.list_accounting_periods(_=ADMIN))
    assert exc.value.status_code == 500


# --- GET readiness ----------------------------------------------------------
def test_readiness_passes_period_and_maps_result(monkeypatch):
    connection = FakeConnection(readiness={
        "can_close": False,
        "blocking_period": "2026-11",
        "openbill_count": 1,
        "unbalanced_entry_count": 79,
        "message": "Tutup buku 2026-11 ditolak: masih ada 1 open_bills dan 79 jurnal tidak seimbang",
    })
    _patch_db(monkeypatch, connection)

    result = asyncio.run(closing_book.check_period_readiness("2026-11", _=ADMIN))
    assert result["period_month"] == "2026-11"
    assert result["can_close"] is False
    assert result["blocking_period"] == "2026-11"
    assert result["openbill_count"] == 1
    assert result["unbalanced_entry_count"] == 79
    assert "ditolak" in result["message"]

    method, query, args = connection.calls[0]
    assert method == "fetchrow"
    assert "check_period_close_readiness" in query
    assert args == ("2026-11",)


def test_readiness_rejects_invalid_period():
    with pytest.raises(HTTPException) as exc:
        asyncio.run(closing_book.check_period_readiness("2026-99", _=ADMIN))
    assert exc.value.status_code == 400


# --- POST close -------------------------------------------------------------
def test_close_period_success(monkeypatch):
    connection = FakeConnection(close_result={
        "success": True,
        "out_period_month": "2026-11",
        "snapshot_account_count": 12,
        "message": "Periode 2026-11 berhasil ditutup (12 akun tersimpan ke snapshot)",
    })
    _patch_db(monkeypatch, connection)

    result = asyncio.run(closing_book.close_period(
        "2026-11",
        closing_book.ClosePeriodIn(notes="  Rekonsiliasi selesai  "),
        user=ADMIN,
    ))
    assert result["success"] is True
    assert result["period_month"] == "2026-11"
    assert result["snapshot_account_count"] == 12
    assert result["closed_by"] == "admin-1"
    assert result["notes"] == "Rekonsiliasi selesai"

    method, query, args = connection.calls[0]
    assert method == "fetchrow"
    assert "close_monthly_period" in query
    assert args == ("2026-11", "admin-1", "Rekonsiliasi selesai")


def test_close_period_rejected_by_readiness_returns_409(monkeypatch):
    connection = FakeConnection(close_result={
        "success": False,
        "out_period_month": "2026-11",
        "snapshot_account_count": 0,
        "message": "Tutup buku 2026-11 ditolak: masih ada 1 open_bills dan 79 jurnal tidak seimbang",
    })
    _patch_db(monkeypatch, connection)

    with pytest.raises(HTTPException) as exc:
        asyncio.run(closing_book.close_period("2026-11", None, user=ADMIN))
    assert exc.value.status_code == 409
    assert "ditolak" in str(exc.value.detail)


def test_close_period_maps_p0001_closed_error_to_409(monkeypatch):
    # RaiseError.sqlstate == "P0001" (RAISE EXCEPTION dari trigger/fungsi).
    connection = FakeConnection(error=asyncpg.RaiseError("Periode 2026-10 sudah ditutup (closed). Perubahan data jurnal ditolak."))
    _patch_db(monkeypatch, connection)

    with pytest.raises(HTTPException) as exc:
        asyncio.run(closing_book.close_period("2026-10", None, user=ADMIN))
    assert exc.value.status_code == 409
    assert "ditutup" in str(exc.value.detail)


def test_close_period_omits_blank_notes(monkeypatch):
    connection = FakeConnection(close_result={
        "success": True,
        "out_period_month": "2026-11",
        "snapshot_account_count": 5,
        "message": "ok",
    })
    _patch_db(monkeypatch, connection)

    asyncio.run(closing_book.close_period("2026-11", closing_book.ClosePeriodIn(notes="   "), user=ADMIN))
    _, _, args = connection.calls[0]
    assert args == ("2026-11", "admin-1", None)


# --- GET snapshots ----------------------------------------------------------
def test_period_snapshots_maps_rows(monkeypatch):
    connection = FakeConnection(snapshots=[
        {
            "account_code": "1-10001",
            "account_name": "Kas Tunai",
            "account_type": "asset",
            "opening_debit": Decimal("0.00"),
            "opening_credit": Decimal("0.00"),
            "period_debit": Decimal("100.00"),
            "period_credit": Decimal("0.00"),
            "closing_debit": Decimal("100.00"),
            "closing_credit": Decimal("0.00"),
            "net_balance": Decimal("100.00"),
            "entry_count": 2,
            "row_count": 2,
        },
    ])
    _patch_db(monkeypatch, connection)

    result = asyncio.run(closing_book.period_snapshots("2026-10", _=ADMIN))
    assert result["period_month"] == "2026-10"
    assert result["account_count"] == 1
    row = result["snapshots"][0]
    assert row["account_code"] == "1-10001"
    assert row["period_debit"] == 100.0
    assert row["net_balance"] == 100.0
    assert row["entry_count"] == 2

    _, query, args = connection.calls[0]
    assert "from public.monthly_account_snapshots" in query.lower()
    assert "limit" in query.lower()
    assert args[0] == "2026-10"
