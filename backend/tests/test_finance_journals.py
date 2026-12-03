import asyncio
from datetime import date
from decimal import Decimal
from uuid import UUID

import asyncpg
import pytest
from fastapi import HTTPException

import server
from core import User


class AsyncContext:
    def __init__(self, value=None):
        self.value = value

    async def __aenter__(self):
        return self.value

    async def __aexit__(self, *_args):
        return False


def _journal_body(account_code):
    return server.JournalIn(
        date=date(2026, 11, 1),
        description="Penjualan tunai",
        lines=[
            server.JournalLineIn(
                accountName="Kas",
                accountCode=account_code,
                accountType="asset",
                debit=Decimal("100"),
            ),
            server.JournalLineIn(
                accountName="Pendapatan",
                accountCode="4-40000",
                accountType="revenue",
                credit=Decimal("100"),
            ),
        ],
    )


def test_create_finance_journal_persists_selected_account_code(monkeypatch):
    accounts = [
        {"id": UUID("00000000-0000-0000-0000-000000000001"), "account_name": "Kas", "account_code": "1-10001", "account_category": "Aset"},
        {"id": UUID("00000000-0000-0000-0000-000000000002"), "account_name": "Kas", "account_code": "1-10002", "account_category": "Aset"},
        {"id": UUID("00000000-0000-0000-0000-000000000003"), "account_name": "Pendapatan", "account_code": "4-40000", "account_category": "Pendapatan"},
    ]

    class FakeConnection:
        rows = []

        def transaction(self):
            return AsyncContext()

        async def executemany(self, query, rows):
            self.sql = query
            self.rows = list(rows)

    connection = FakeConnection()

    class FakePool:
        async def fetch(self, _query, names, codes):
            assert "Kas" in names
            assert "1-10002" in codes
            return accounts

        def acquire(self):
            return AsyncContext(connection)

    async def connect():
        return None

    monkeypatch.setattr(server.db, "connect", connect)
    monkeypatch.setattr(server.db, "pool", FakePool())

    asyncio.run(server.create_finance_journal(
        _journal_body("1-10002"),
        User(id="admin", name="Admin", role="admin"),
    ))

    assert connection.rows[0][3:6] == ("Kas", "asset", "1-10002")
    assert connection.rows[1][3:6] == ("Pendapatan", "revenue", "4-40000")
    assert connection.rows[0][6] == UUID("00000000-0000-0000-0000-000000000002")
    assert connection.rows[0][7:9] == (Decimal("100"), Decimal("0"))
    assert connection.rows[0][10] == str(connection.rows[0][0])
    assert connection.rows[0][0] == connection.rows[1][0]
    assert "debit, credit, debit_amount, credit_amount" in connection.sql
    assert "values ($1, $2, $2, $3, $4, $5, $6, $7, $8, $9, $8, $9" in connection.sql
    assert "created_by, source_type, source_id, reference_number" in connection.sql
    assert "NULL, $11, NULL" in connection.sql


def test_create_finance_journal_rejects_ambiguous_legacy_account_name(monkeypatch):
    accounts = [
        {"id": UUID("00000000-0000-0000-0000-000000000001"), "account_name": "Kas", "account_code": "1-10001", "account_category": "Aset"},
        {"id": UUID("00000000-0000-0000-0000-000000000002"), "account_name": "Kas", "account_code": "1-10002", "account_category": "Aset"},
        {"id": UUID("00000000-0000-0000-0000-000000000003"), "account_name": "Pendapatan", "account_code": "4-40000", "account_category": "Pendapatan"},
    ]

    class FakePool:
        async def fetch(self, _query, _names, _codes):
            return accounts

    async def connect():
        return None

    monkeypatch.setattr(server.db, "connect", connect)
    monkeypatch.setattr(server.db, "pool", FakePool())
    body = _journal_body(None)
    body.lines[0].accountCode = None

    with pytest.raises(HTTPException, match="ambigu"):
        asyncio.run(server.create_finance_journal(
            body,
            User(id="admin", name="Admin", role="admin"),
        ))


def test_create_finance_journal_maps_integrity_violation_to_validation_error(monkeypatch):
    accounts = [
        {"id": UUID("00000000-0000-0000-0000-000000000001"), "account_name": "Kas", "account_code": "1-10001", "account_category": "Aset"},
        {"id": UUID("00000000-0000-0000-0000-000000000002"), "account_name": "Pendapatan", "account_code": "4-40000", "account_category": "Pendapatan"},
    ]

    class DeferredGuardTransaction:
        async def __aenter__(self):
            return None

        async def __aexit__(self, exc_type, _exc, _traceback):
            if exc_type is None:
                raise asyncpg.exceptions.CheckViolationError("Unbalanced general_ledger entry")
            return False

    class FakeConnection:
        def transaction(self):
            return DeferredGuardTransaction()

        async def executemany(self, _query, _rows):
            return None

    class FakePool:
        async def fetch(self, _query, _names, _codes):
            return accounts

        def acquire(self):
            return AsyncContext(FakeConnection())

    async def connect():
        return None

    monkeypatch.setattr(server.db, "connect", connect)
    monkeypatch.setattr(server.db, "pool", FakePool())

    with pytest.raises(HTTPException) as error:
        asyncio.run(server.create_finance_journal(
            _journal_body("1-10001"),
            User(id="admin", name="Admin", role="admin"),
        ))

    assert error.value.status_code == 422
    assert "integritas buku besar" in error.value.detail


def test_create_finance_journal_rejects_non_uuid_chart_account_id(monkeypatch):
    accounts = [
        {"id": "not-a-uuid", "account_name": "Kas", "account_code": "1-10001", "account_category": "Aset"},
        {"id": UUID("00000000-0000-0000-0000-000000000002"), "account_name": "Pendapatan", "account_code": "4-40000", "account_category": "Pendapatan"},
    ]

    class FakePool:
        async def fetch(self, _query, _names, _codes):
            return accounts

    async def connect():
        return None

    monkeypatch.setattr(server.db, "connect", connect)
    monkeypatch.setattr(server.db, "pool", FakePool())

    with pytest.raises(HTTPException) as error:
        asyncio.run(server.create_finance_journal(
            _journal_body("1-10001"),
            User(id="admin", name="Admin", role="admin"),
        ))

    assert error.value.status_code == 422
    assert "ID Chart of Accounts" in error.value.detail


def test_create_finance_journal_supports_chart_of_accounts_without_id(monkeypatch):
    accounts = [
        {"account_id": UUID("00000000-0000-0000-0000-000000000001"), "account_name": "Kas", "account_code": "1-10001", "account_category": "Aset"},
        {"account_id": UUID("00000000-0000-0000-0000-000000000002"), "account_name": "Pendapatan", "account_code": "4-40000", "account_category": "Pendapatan"},
    ]

    class FakeConnection:
        rows = []

        def transaction(self):
            return AsyncContext()

        async def executemany(self, query, rows):
            self.sql = query
            self.rows = list(rows)

    connection = FakeConnection()

    class FakePool:
        async def fetch(self, query, _names, _codes):
            assert "to_jsonb(account)->>'id'" in query
            assert "to_jsonb(account)->>'account_id'" in query
            assert "select\n          id," not in query
            return [
                {"id": account["account_id"], **{
                    key: value for key, value in account.items() if key != "account_id"
                }}
                for account in accounts
            ]

        def acquire(self):
            return AsyncContext(connection)

    async def connect():
        return None

    monkeypatch.setattr(server.db, "connect", connect)
    monkeypatch.setattr(server.db, "pool", FakePool())

    asyncio.run(server.create_finance_journal(
        _journal_body("1-10001"),
        User(id="admin", name="Admin", role="admin"),
    ))

    assert connection.rows[0][6] == UUID("00000000-0000-0000-0000-000000000001")
    assert connection.rows[1][6] == UUID("00000000-0000-0000-0000-000000000002")
    assert "NULL, $11, NULL" in connection.sql


def test_create_finance_journal_maps_undefined_coa_column_to_422(monkeypatch):
    class FakePool:
        async def fetch(self, _query, _names, _codes):
            raise asyncpg.exceptions.UndefinedColumnError('column "id" does not exist')

    async def connect():
        return None

    monkeypatch.setattr(server.db, "connect", connect)
    monkeypatch.setattr(server.db, "pool", FakePool())

    with pytest.raises(HTTPException) as error:
        asyncio.run(server.create_finance_journal(
            _journal_body("1-10001"),
            User(id="admin", name="Admin", role="admin"),
        ))

    assert error.value.status_code == 422
    assert "Skema Chart of Accounts" in error.value.detail
