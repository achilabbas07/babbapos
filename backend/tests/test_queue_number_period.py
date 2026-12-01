"""Regresi: pengaturan periode reset nomor urut pesanan (Harian/Mingguan/
Bulanan/Tahunan) beserta nomor urut otoritatif dari server.

Menguji helper murni ``core.queue_reset_period_key``/``normalize_*``, alokasi
nomor urut via tabel ``counters`` (DB tiruan), pembacaan pengaturan dari
``app_profile``, serta paritas mirror Vercel. Tidak menyentuh alur cetak dapur,
akses admin, skema tabel, atau laporan shift.
"""

import asyncio
import ast
import inspect
from datetime import datetime
from pathlib import Path

import pytest

import core
import server
from core import (
    DEFAULT_QUEUE_RESET_PERIOD,
    QUEUE_RESET_PERIODS,
    WITA,
    load_queue_reset_period,
    next_queue_number,
    normalize_queue_reset_period,
    queue_reset_period_key,
)

MIRROR = Path(__file__).resolve().parents[2] / "api" / "index.py"


def _at(year, month, day, hour=10):
    """Instant di zona bisnis WITA (tanpa DST)."""
    return datetime(year, month, day, hour, 0, tzinfo=WITA)


# ---------------------------------------------------------------------------
# Kunci periode (kalender WITA)
# ---------------------------------------------------------------------------
class TestQueueResetPeriodKey:
    def test_default_period_is_daily(self):
        assert DEFAULT_QUEUE_RESET_PERIOD == "daily"
        assert QUEUE_RESET_PERIODS == ("daily", "weekly", "monthly", "yearly")

    def test_daily_uses_wita_calendar(self):
        assert queue_reset_period_key("daily", _at(2026, 3, 1)) == "20260301"
        assert queue_reset_period_key("daily", _at(2026, 3, 2)) == "20260302"

    def test_weekly_is_stable_within_iso_week(self):
        monday = queue_reset_period_key("weekly", _at(2026, 1, 5))
        sunday = queue_reset_period_key("weekly", _at(2026, 1, 11))
        next_monday = queue_reset_period_key("weekly", _at(2026, 1, 12))
        assert monday == sunday
        assert next_monday != monday

    def test_monthly_and_yearly(self):
        assert queue_reset_period_key("monthly", _at(2026, 3, 15)) == "202603"
        assert queue_reset_period_key("monthly", _at(2026, 4, 1)) == "202604"
        assert queue_reset_period_key("yearly", _at(2026, 6, 1)) == "2026"
        assert queue_reset_period_key("yearly", _at(2027, 1, 1)) == "2027"

    def test_unknown_period_falls_back_to_daily(self):
        assert normalize_queue_reset_period("hourly") == "daily"
        assert normalize_queue_reset_period(None) == "daily"
        assert normalize_queue_reset_period("MONTHLY") == "monthly"
        assert queue_reset_period_key("bogus", _at(2026, 3, 1)) == "20260301"


# ---------------------------------------------------------------------------
# Alokasi nomor urut (counter terpisah per periode)
# ---------------------------------------------------------------------------
class FakeCounters:
    def __init__(self):
        self.calls = []
        self.seq = {}

    async def find_one_and_update(self, flt, update, upsert=False, return_document=None):
        key = flt["_id"]
        self.calls.append(key)
        self.seq[key] = self.seq.get(key, 0) + update["$inc"]["seq"]
        return {"_id": key, "seq": self.seq[key]}


class FakeProfile:
    def __init__(self, doc=None):
        self.doc = doc

    async def find_one(self, flt=None, projection=None):
        return self.doc


class FakeDB:
    def __init__(self, profile=None):
        self.counters = FakeCounters()
        self.app_profile = FakeProfile(profile)


def _with_db(fake):
    original = core.db
    core.db = fake
    return original


class TestNextQueueNumber:
    def test_restarts_when_period_changes(self, monkeypatch):
        fake = FakeDB()
        original = _with_db(fake)
        monkeypatch.setattr(core, "now_local", lambda: _at(2026, 3, 1))
        try:
            assert asyncio.run(next_queue_number("daily")) == 1
            assert asyncio.run(next_queue_number("daily")) == 2
            monkeypatch.setattr(core, "now_local", lambda: _at(2026, 3, 2))
            assert asyncio.run(next_queue_number("daily")) == 1
        finally:
            core.db = original
        assert fake.counters.calls == ["QUEUE-20260301", "QUEUE-20260301", "QUEUE-20260302"]

    def test_monthly_keeps_same_counter_all_month(self, monkeypatch):
        fake = FakeDB()
        original = _with_db(fake)
        monkeypatch.setattr(core, "now_local", lambda: _at(2026, 3, 5))
        try:
            assert asyncio.run(next_queue_number("monthly")) == 1
            monkeypatch.setattr(core, "now_local", lambda: _at(2026, 3, 28))
            assert asyncio.run(next_queue_number("monthly")) == 2
            monkeypatch.setattr(core, "now_local", lambda: _at(2026, 4, 2))
            assert asyncio.run(next_queue_number("monthly")) == 1
        finally:
            core.db = original
        assert fake.counters.calls == ["QUEUE-202603", "QUEUE-202603", "QUEUE-202604"]

    def test_yearly(self, monkeypatch):
        fake = FakeDB()
        original = _with_db(fake)
        monkeypatch.setattr(core, "now_local", lambda: _at(2026, 11, 28))
        try:
            assert asyncio.run(next_queue_number("yearly")) == 1
            monkeypatch.setattr(core, "now_local", lambda: _at(2027, 1, 2))
            assert asyncio.run(next_queue_number("yearly")) == 1
        finally:
            core.db = original
        assert fake.counters.calls == ["QUEUE-2026", "QUEUE-2027"]


class TestLoadQueueResetPeriod:
    def test_reads_from_app_profile(self):
        original = _with_db(FakeDB({"_id": 1, "queueResetPeriod": "weekly"}))
        try:
            assert asyncio.run(load_queue_reset_period()) == "weekly"
        finally:
            core.db = original

    def test_defaults_to_daily_when_missing(self):
        original = _with_db(FakeDB(None))
        try:
            assert asyncio.run(load_queue_reset_period()) == "daily"
        finally:
            core.db = original

    def test_unknown_value_is_normalized(self):
        original = _with_db(FakeDB({"_id": 1, "queueResetPeriod": "setiap_jam"}))
        try:
            assert asyncio.run(load_queue_reset_period()) == "daily"
        finally:
            core.db = original


# ---------------------------------------------------------------------------
# Model + endpoint
# ---------------------------------------------------------------------------
def test_app_profile_model_exposes_queue_reset_period():
    assert server.AppProfileIn(app_name="Warkop Babba").queueResetPeriod == "daily"
    assert server.AppProfileIn(app_name="Warkop", queueResetPeriod="yearly").queueResetPeriod == "yearly"
    with pytest.raises(Exception):
        server.AppProfileIn(app_name="Warkop", queueResetPeriod="hourly")


def test_queue_number_route_registered_in_server_and_mirror():
    paths = [getattr(r, "path", "") for r in server.api.routes]
    assert "/api/queue-number" in paths
    mirror_text = MIRROR.read_text(encoding="utf-8")
    assert '@api.post("/queue-number")' in mirror_text


def test_queue_number_endpoint_returns_next_number(monkeypatch):
    monkeypatch.setattr(server, "load_queue_reset_period", lambda: _value("daily"))
    async def _value(value):
        return value

    async def _next(_period):
        return 7

    monkeypatch.setattr(server, "load_queue_reset_period", lambda: _value("daily"))
    monkeypatch.setattr(server, "next_queue_number", lambda period: _next(period))
    result = asyncio.run(server.create_queue_number(core.User(id="U-1", name="Admin", role="admin")))
    assert result == {"queueNumber": 7, "period": "daily"}


def test_app_profile_get_and_put_handle_queue_reset_period():
    """Badan GET/PUT /app-profile harus memuat field periode reset."""
    source = inspect.getsource(server.update_app_profile)
    assert 'data["queueResetPeriod"] = normalize_queue_reset_period(body.queueResetPeriod)' in source
    get_source = inspect.getsource(server.get_app_profile)
    assert '"queueResetPeriod": normalize_queue_reset_period' in get_source


# ---------------------------------------------------------------------------
# Paritas mirror Vercel
# ---------------------------------------------------------------------------
def _mirror_source():
    return MIRROR.read_text(encoding="utf-8")


def test_vercel_mirror_matches_server_queue_profile_bodies():
    """Regresi: badan fungsi terkait nomor urut identik di server & mirror."""
    mirror_text = _mirror_source()
    mirror_tree = ast.parse(mirror_text)
    mirror_lines = mirror_text.splitlines()

    def mirror_body(name):
        for node in ast.walk(mirror_tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
                end = max(getattr(n, "end_lineno", node.lineno) for n in ast.walk(node))
                return mirror_lines[node.lineno - 1:end]
        raise AssertionError(f"Fungsi {name} tidak ditemukan di api/index.py")

    def body_only(lines):
        for index, line in enumerate(lines):
            if line.lstrip().startswith(("async def ", "def ")):
                return lines[index:]
        return lines

    for name in ("get_app_profile", "update_app_profile", "create_queue_number"):
        expected = body_only(inspect.getsource(getattr(server, name)).splitlines())
        assert body_only(mirror_body(name)) == expected, (
            f"{name} di api/index.py menyimpang dari backend/server.py"
        )


def test_queue_reset_period_migration_is_idempotent():
    """Kolom queueResetPeriod wajib ada di skema + migrasi idempoten."""
    root = Path(__file__).resolve().parents[1]
    migration = (root / "supabase" / "migrate_queue_reset_period.sql").read_text(encoding="utf-8")
    assert 'ADD COLUMN IF NOT EXISTS "queueResetPeriod"' in migration
    schema = (root / "supabase" / "schema.sql").read_text(encoding="utf-8")
    assert '"queueResetPeriod" text not null default \'daily\'' in schema
    profile_migration = (root / "supabase" / "migrate_app_profile.sql").read_text(encoding="utf-8")
    assert '"queueResetPeriod"' in profile_migration
