"""Laporan Jurnal Umum: guard admin, lazy query, dan edit/hapus manual.

Endpoint & aturan yang dijaga di sini:
  * ``GET  /api/reports/journal`` — WAJIB minimal satu filter (rentang tanggal
    maksimal 31 hari / pencarian ≥ 2 karakter / nominal). Selalu memakai
    limit/offset dan nilai efektif debit/kredit (dua pasangan kolom).
  * ``PUT  /api/reports/journal/entries/{entry_id}`` — hanya jurnal MANUAL
    (source_type kosong/NULL atau manual_correction), wajib seimbang, atomik.
  * ``DELETE /api/reports/journal/entries/{entry_id}`` — konfirmasi ``confirm``
    harus persis sama dengan entry_id; hanya jurnal manual.

Seluruh endpoint dijaga ``Depends(ADMIN)`` (non-admin 403). Modul ini juga
memastikan paritas mirror Vercel (``api/index.py``) karena router yang sama
di-mount oleh kedua entrypoint.
"""
import asyncio
import inspect
from decimal import Decimal
from pathlib import Path
from uuid import UUID

import pytest
from fastapi import HTTPException

import journal_report
from core import User
from journal_report import router

MIRROR = Path(__file__).resolve().parents[2] / "api" / "index.py"

ADMIN = User(id="admin", name="Admin", role="admin")

ENTRY_MANUAL = UUID("11111111-1111-1111-1111-111111111111")
ENTRY_AUTO = UUID("22222222-2222-2222-2222-222222222222")


class AsyncContext:
    def __init__(self, value=None):
        self.value = value

    async def __aenter__(self):
        return self.value

    async def __aexit__(self, *_args):
        return False


class FakeConnection:
    """Koneksi palsu: membalas SQL berbeda berdasarkan isi query."""

    def __init__(self, summary=None, entries=None, accounts=None, existing=None):
        self.summary = summary
        self.entries = entries or []
        self.accounts = accounts or []
        self.existing = existing or []
        self.fetches = []
        self.fetched_sql = []
        self.executed = []
        self.inserted = []

    def transaction(self):
        return AsyncContext()

    async def fetchrow(self, query, *args):
        self.fetches.append((query, args))
        return self.summary

    async def fetch(self, query, *args):
        self.fetches.append((query, args))
        self.fetched_sql.append(query)
        lowered = query.lower()
        if "chart_of_accounts" in lowered:
            return self.accounts
        if "for update" in lowered:
            return self.existing
        return self.entries

    async def execute(self, query, *args):
        self.executed.append((query, args))
        return "DELETE 2"

    async def executemany(self, query, rows):
        self.inserted.append((query, list(rows)))
        return None


class FakePool:
    def __init__(self, connection):
        self.connection = connection

    def acquire(self):
        return AsyncContext(self.connection)


def _patch_db(monkeypatch, connection):
    async def connect():
        return None

    monkeypatch.setattr(journal_report.db, "connect", connect)
    monkeypatch.setattr(journal_report.db, "pool", FakePool(connection))


def _summary(total_debit="100.00", total_credit="100.00", rows=2, entries=1):
    return {
        "total_debit": Decimal(total_debit),
        "total_credit": Decimal(total_credit),
        "total_rows": rows,
        "total_entries": entries,
    }


def _get_report(**overrides):
    """Memanggil endpoint GET dengan default eksplisit (Query() tidak dipakai)."""
    kwargs = {
        "start": None,
        "end": None,
        "search": None,
        "exact_amount": None,
        "min_amount": None,
        "max_amount": None,
        "limit": 25,
        "offset": 0,
        "_": ADMIN,
    }
    kwargs.update(overrides)
    return asyncio.run(journal_report.journal_report(**kwargs))


def _entry_row(entry_id=ENTRY_MANUAL, source_type=None):
    return {
        "entry_id": entry_id,
        "entry_date": None,
        "transaction_date": None,
        "description": "Koreksi manual",
        "source_type": source_type,
        "reference_number": None,
        "match_score": 0,
        "line_count": 2,
        "total_debit": Decimal("100.00"),
        "total_credit": Decimal("100.00"),
        "lines": [
            {
                "account_code": "1-10001",
                "account_name": "Kas Tunai",
                "account_type": "asset",
                "description": "Koreksi manual",
                "debit_amount": Decimal("100.00"),
                "credit_amount": Decimal("0.00"),
            },
            {
                "account_code": "4-40000",
                "account_name": "Pendapatan",
                "account_type": "revenue",
                "description": "Koreksi manual",
                "debit_amount": Decimal("0.00"),
                "credit_amount": Decimal("100.00"),
            },
        ],
    }


ACCOUNTS = [
    {"account_code": "1-10001", "account_name": "Kas Tunai", "account_category": "Aset", "account_id": UUID("00000000-0000-0000-0000-000000000001")},
    {"account_code": "4-40000", "account_name": "Pendapatan", "account_category": "Pendapatan", "account_id": UUID("00000000-0000-0000-0000-000000000002")},
]


# --- Route & guard ----------------------------------------------------------
def test_journal_report_routes_registered():
    paths = {r.path for r in router.routes}
    assert "/api/reports/journal" in paths
    assert "/api/reports/journal/entries/{entry_id}" in paths


def test_all_endpoints_require_admin_dependency():
    functions = [journal_report.journal_report, journal_report.update_journal_entry, journal_report.delete_journal_entry]
    for func in functions:
        params = inspect.signature(func).parameters
        assert any(
            getattr(p.default, "dependency", None) is journal_report.ADMIN for p in params.values()
        ), func.__name__


def test_vercel_mirror_mounts_journal_report_router():
    text = MIRROR.read_text(encoding="utf-8")
    assert "from journal_report import router as journal_report_router" in text
    assert "app.include_router(journal_report_router)" in text


def test_is_manual_source_helper():
    assert journal_report._is_manual_source(None) is True
    assert journal_report._is_manual_source("") is True
    assert journal_report._is_manual_source("  ") is True
    assert journal_report._is_manual_source("manual_correction") is True
    assert journal_report._is_manual_source("MANUAL_CORRECTION") is True
    assert journal_report._is_manual_source("transaction") is False
    assert journal_report._is_manual_source("purchase") is False
    assert journal_report._is_manual_source("cash_movement") is False


# --- GET lazy query ---------------------------------------------------------
def test_get_requires_at_least_one_filter():
    with pytest.raises(HTTPException) as exc:
        _get_report()
    assert exc.value.status_code == 400


def test_get_rejects_short_search_term():
    with pytest.raises(HTTPException) as exc:
        _get_report(search="a")
    assert exc.value.status_code == 400


def test_get_rejects_range_over_limit():
    with pytest.raises(HTTPException) as exc:
        _get_report(start="2026-01-01", end="2026-03-01")
    assert exc.value.status_code == 400


def test_get_uses_effective_amount_columns_and_pagination(monkeypatch):
    connection = FakeConnection(summary=_summary(), entries=[_entry_row()])
    _patch_db(monkeypatch, connection)

    result = _get_report(start="2026-11-01", end="2026-11-10")

    assert result["active"] is True
    assert result["total_entries"] == 1
    assert len(result["entries"]) == 1
    entry = result["entries"][0]
    assert entry["entry_id"] == str(ENTRY_MANUAL)
    assert entry["is_manual"] is True
    assert entry["balanced"] is True
    assert entry["total_debit"] == 100.0
    assert entry["total_credit"] == 100.0
    assert len(entry["lines"]) == 2

    sql = " ".join(connection.fetched_sql[0].lower().split())
    assert "coalesce(nullif(ledger.debit_amount, 0), ledger.debit, 0)" in sql
    assert "coalesce(nullif(ledger.credit_amount, 0), ledger.credit, 0)" in sql
    assert "group by ledger.entry_id" in sql
    assert "limit" in sql and "offset" in sql
    assert "ledger.entry_date >= $1::date" in sql


def test_get_search_matches_description_name_code_and_entry_id(monkeypatch):
    connection = FakeConnection(summary=_summary(), entries=[_entry_row()])
    _patch_db(monkeypatch, connection)

    _get_report(search="koreksi")

    sql = " ".join(connection.fetched_sql[0].lower().split())
    assert "coalesce(ledger.description, '') ilike" in sql
    assert "coalesce(ledger.account_name, '') ilike" in sql
    assert "coalesce(ledger.account_code, '') ilike" in sql
    assert "ledger.entry_id::text ilike" in sql


def test_get_amount_filter_compares_both_sides(monkeypatch):
    connection = FakeConnection(summary=_summary(), entries=[_entry_row()])
    _patch_db(monkeypatch, connection)

    _get_report(exact_amount=Decimal("100"))

    sql = " ".join(connection.fetched_sql[0].lower().split())
    assert "coalesce(nullif(ledger.debit_amount, 0), ledger.debit, 0) = " in sql
    assert "coalesce(nullif(ledger.credit_amount, 0), ledger.credit, 0) = " in sql


def test_get_marks_automatic_source_as_not_manual(monkeypatch):
    connection = FakeConnection(summary=_summary(), entries=[_entry_row(entry_id=ENTRY_AUTO, source_type="transaction")])
    _patch_db(monkeypatch, connection)

    result = _get_report(start="2026-11-01", end="2026-11-01")
    assert result["entries"][0]["is_manual"] is False

# --- PUT edit ---------------------------------------------------------------
def _update_body(account_code="1-10001", debit="100", credit="100"):
    return journal_report.JournalReportUpdateIn(
        entryDate="2026-11-10",
        description="Koreksi manual",
        lines=[
            journal_report.JournalReportLineIn(accountName="Kas Tunai", accountCode=account_code, debit=Decimal(debit)),
            journal_report.JournalReportLineIn(accountName="Pendapatan", accountCode="4-40000", credit=Decimal(credit)),
        ],
    )


def test_update_rejects_unbalanced_lines():
    with pytest.raises(Exception):
        journal_report.JournalReportUpdateIn(
            entryDate="2026-11-10",
            description="Tidak seimbang",
            lines=[
                journal_report.JournalReportLineIn(accountName="Kas Tunai", accountCode="1-10001", debit=Decimal("100")),
                journal_report.JournalReportLineIn(accountName="Pendapatan", accountCode="4-40000", credit=Decimal("90")),
            ],
        )


def test_update_rejects_non_manual_entry(monkeypatch):
    connection = FakeConnection(accounts=ACCOUNTS, existing=[{"id": 1, "entry_id": ENTRY_AUTO, "source_type": "transaction"}])
    _patch_db(monkeypatch, connection)

    with pytest.raises(HTTPException) as exc:
        asyncio.run(journal_report.update_journal_entry(str(ENTRY_AUTO), _update_body(), user=ADMIN))
    assert exc.value.status_code == 403
    assert not connection.executed, "entri otomatis tidak boleh dihapus/ditulis"


def test_update_missing_entry_returns_404(monkeypatch):
    connection = FakeConnection(accounts=ACCOUNTS, existing=[])
    _patch_db(monkeypatch, connection)

    with pytest.raises(HTTPException) as exc:
        asyncio.run(journal_report.update_journal_entry(str(ENTRY_MANUAL), _update_body(), user=ADMIN))
    assert exc.value.status_code == 404


def test_update_replaces_all_rows_atomically(monkeypatch):
    connection = FakeConnection(
        accounts=ACCOUNTS,
        existing=[{"id": 1, "entry_id": ENTRY_MANUAL, "source_type": None}],
    )
    _patch_db(monkeypatch, connection)

    result = asyncio.run(journal_report.update_journal_entry(str(ENTRY_MANUAL), _update_body(), user=ADMIN))

    assert result["entry_id"] == str(ENTRY_MANUAL)
    assert result["rows"] == 2
    assert connection.executed and connection.executed[0][0].lower().startswith("delete from public.general_ledger")
    assert connection.executed[0][1][0] == ENTRY_MANUAL
    query, rows = connection.inserted[0]
    assert "insert into public.general_ledger" in query
    assert "source_type" in query and "NULL" in query
    assert len(rows) == 2
    assert rows[0][8] == Decimal("100") and rows[0][9] == Decimal("0")
    assert rows[1][8] == Decimal("0") and rows[1][9] == Decimal("100")


def test_update_invalid_uuid_returns_404():
    with pytest.raises(HTTPException) as exc:
        asyncio.run(journal_report.update_journal_entry("not-a-uuid", _update_body(), user=ADMIN))
    assert exc.value.status_code == 404


# --- DELETE -----------------------------------------------------------------
def _delete_body(confirm):
    return journal_report.JournalReportDeleteIn(confirm=confirm)


def test_delete_requires_matching_confirm(monkeypatch):
    connection = FakeConnection(existing=[{"id": 1, "entry_id": ENTRY_MANUAL, "source_type": None}])
    _patch_db(monkeypatch, connection)

    with pytest.raises(HTTPException) as exc:
        asyncio.run(journal_report.delete_journal_entry(str(ENTRY_MANUAL), _delete_body("wrong"), _=ADMIN))
    assert exc.value.status_code == 400
    assert not connection.executed


def test_delete_rejects_non_manual_entry(monkeypatch):
    connection = FakeConnection(existing=[{"id": 1, "entry_id": ENTRY_AUTO, "source_type": "purchase"}])
    _patch_db(monkeypatch, connection)

    with pytest.raises(HTTPException) as exc:
        asyncio.run(journal_report.delete_journal_entry(str(ENTRY_AUTO), _delete_body(str(ENTRY_AUTO)), _=ADMIN))
    assert exc.value.status_code == 403
    assert not connection.executed


def test_delete_removes_all_rows_in_entry(monkeypatch):
    connection = FakeConnection(
        existing=[
            {"id": 1, "entry_id": ENTRY_MANUAL, "source_type": None},
            {"id": 2, "entry_id": ENTRY_MANUAL, "source_type": None},
        ],
    )
    _patch_db(monkeypatch, connection)

    result = asyncio.run(journal_report.delete_journal_entry(str(ENTRY_MANUAL), _delete_body(str(ENTRY_MANUAL)), _=ADMIN))
    assert result["rowsDeleted"] == 2
    assert connection.executed[0][0].lower().startswith("delete from public.general_ledger")
    assert connection.executed[0][1][0] == ENTRY_MANUAL
