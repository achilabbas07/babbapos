"""Regresi: riwayat pergerakan stok bahan baku (`inventory_movements`).

Fitur: mencatat log keluar-masuk bahan baku untuk sumber `checkout`, `void`,
`stock_opname`, dan `purchase`, TANPA mengubah rumus perhitungan stok.

Uji ini bersifat statis (tanpa DB live) + unit murni helper pencatat, sehingga
aman dijalankan di mesin tanpa koneksi Supabase.
"""

import asyncio
import inspect
from pathlib import Path

import pytest

import variants


ROOT = Path(__file__).resolve().parents[2]


def test_migration_file_creates_table_and_indexes():
    sql = (ROOT / "backend" / "supabase" / "migrate_inventory_movements.sql").read_text(encoding="utf-8")
    lowered = sql.lower()
    assert "create table if not exists public.inventory_movements" in lowered
    # Kolom wajib.
    for column in (
        "id", "inventory_id", "direction", "source_type", "source_id", "qty",
        "stock_before", "stock_after", "notes", "created_by", "created_at",
    ):
        assert column in lowered
    # Direction & source_type terbatas.
    assert "('in', 'out')" in lowered
    for source in ("checkout", "void", "stock_opname", "purchase"):
        assert source in lowered
    # Index pada inventory_id & created_at.
    assert "inventory_movements_inventory_idx" in lowered
    assert "inventory_movements_created_at_idx" in lowered
    # Idempoten (IF NOT EXISTS) dan tanpa UPDATE/DELETE destruktif.
    assert "if not exists" in lowered
    assert "delete from public.inventory_movements" not in lowered


class FakeConn:
    """Koneksi palsu: mencatat baris yang di-`executemany`."""

    def __init__(self):
        self.calls = []

    async def executemany(self, query, rows):
        self.calls.append((query, list(rows)))


def test_log_inventory_movements_filters_and_maps_rows():
    conn = FakeConn()
    asyncio.run(
        variants.log_inventory_movements(
            conn,
            [
                {
                    "inventory_id": "INV-001",
                    "direction": "out",
                    "source_type": "checkout",
                    "source_id": "TRX-1",
                    "qty": 5,
                    "stock_before": 10,
                    "stock_after": 5,
                    "notes": "Pemakaian bahan saat checkout",
                }
            ],
            created_by="USR-1",
        )
    )
    assert len(conn.calls) == 1
    _query, rows = conn.calls[0]
    assert len(rows) == 1
    row = rows[0]
    assert row[0].startswith("MOV-")            # id unik dibuat helper
    assert row[1] == "INV-001"
    assert row[2] == "out" and row[3] == "checkout" and row[4] == "TRX-1"
    assert float(row[5]) == 5 and float(row[6]) == 10 and float(row[7]) == 5
    assert row[9] == "USR-1"


def test_log_inventory_movements_empty_rows_is_noop():
    conn = FakeConn()
    asyncio.run(variants.log_inventory_movements(conn, [], created_by="USR-1"))
    assert conn.calls == []


def test_log_inventory_movements_swallows_undefined_table():
    import asyncpg

    class MissingTableConn:
        async def executemany(self, query, rows):
            raise asyncpg.exceptions.UndefinedTableError("relation does not exist")

    # Tidak boleh melempar -> alur utama tetap jalan meski tabel belum dimigrasi.
    asyncio.run(
        variants.log_inventory_movements(
            MissingTableConn(),
            [{"inventory_id": "INV-1", "direction": "in", "source_type": "void", "source_id": "TRX-1",
              "qty": 1, "stock_before": 1, "stock_after": 2}],
            created_by="USR-1",
        )
    )


def test_consume_checkout_stock_logs_out_checkout_and_keeps_formula():
    source = inspect.getsource(variants.consume_checkout_stock)
    # Rumus stok TIDAK berubah.
    assert "SET stock = i.stock - n.qty" in source
    # Mengembalikan baris untuk log sebelum/sesudah + mencatat log keluar.
    assert "RETURNING i.id AS inventory_id" in source
    assert "log_inventory_movements(" in source
    assert '"source_type": "checkout"' in source
    assert '"direction": "out"' in source


def test_restore_checkout_stock_logs_in_void_and_keeps_formula():
    source = inspect.getsource(variants.restore_checkout_stock)
    assert "SET stock = i.stock + n.qty" in source
    assert "RETURNING i.id AS inventory_id" in source
    assert "log_inventory_movements(" in source
    assert '"source_type": "void"' in source
    assert '"direction": "in"' in source


def test_signatures_accept_optional_source_and_user():
    sig = inspect.signature(variants.consume_checkout_stock)
    assert "source_id" in sig.parameters and "created_by" in sig.parameters
    assert sig.parameters["source_id"].kind is inspect.Parameter.KEYWORD_ONLY
    sig2 = inspect.signature(variants.restore_checkout_stock)
    assert "source_id" in sig2.parameters and "created_by" in sig2.parameters

    helper_sig = inspect.signature(variants.log_inventory_movements)
    assert helper_sig.parameters["created_by"].kind is inspect.Parameter.KEYWORD_ONLY


def test_purchase_log_helpers_compare_snapshots_without_duplicate_stock():
    """`log_purchase_stock_movements` hanya mencatat selisih aktual (tanpa
    menambah stok sendiri), sehingga tidak ada duplikasi stok/log."""
    source = inspect.getsource(variants.log_purchase_stock_movements)
    assert '"source_type": "purchase"' in source
    # Hanya baris yang berubah yang dicatat.
    assert "if delta == 0:" in source
    # Tidak ada penulisan stok di helper ini.
    assert "update public.inventory" not in source.lower()

    snapshot_src = inspect.getsource(variants.inventory_stock_snapshot)
    assert "select id, stock from public.inventory" in snapshot_src


def test_server_and_mirror_log_stock_movements_for_all_sources():
    server_src = (ROOT / "backend" / "server.py").read_text(encoding="utf-8")
    mirror_src = (ROOT / "api" / "index.py").read_text(encoding="utf-8")
    for src in (server_src, mirror_src):
        # Checkout & void meneruskan source_id/created_by.
        assert "source_id=trx.id, created_by=user.id" in src
        assert "source_id=tid, created_by=user.id" in src
        # Pembelian: snapshot sebelum + log sesudah insert.
        assert "inventory_stock_snapshot(conn, ids)" in src
        assert "log_purchase_stock_movements(" in src
        # Endpoint riwayat.
        assert '@api.get("/inventory/movements")' in src
    # Stok opname hanya di server.py (mirror tidak punya opname).
    assert "log_inventory_movements(" in server_src
    assert '"source_type": "stock_opname"' in server_src


def test_movement_endpoint_supports_optional_date_range_in_both_entrypoints():
    """`GET /inventory/movements` menerima start_date/end_date (YYYY-MM-DD) +
    tetap mendukung filter lama (inventory_id, direction, source_type, limit)."""
    for path in ("backend/server.py", "api/index.py"):
        src = (ROOT / path).read_text(encoding="utf-8")
        assert "start_date: Optional[str] = None" in src
        assert "end_date: Optional[str] = None" in src
        # Filter tanggal pakai kalender WITA pada kolom created_at.
        assert "(m.created_at at time zone 'Asia/Makassar')::date >= " in src
        assert "(m.created_at at time zone 'Asia/Makassar')::date <= " in src
        # Parameter lama tetap ada.
        assert "if inventory_id:" in src
        assert 'if direction in ("in", "out"):' in src
        assert "if source_type:" in src
        assert "limit: int = 100" in src


def test_frontend_has_dedicated_movements_page_and_route():
    """Halaman khusus riwayat keluar-masuk bahan + filter nama bahan & tanggal."""
    page = (ROOT / "frontend" / "src" / "pages" / "InventoryMovements.jsx").read_text(encoding="utf-8")
    assert '@api.get' not in page  # halaman murni konsumen endpoint
    assert 'api.get("/inventory/movements"' in page
    assert 'api.get("/inventory")' in page                 # dropdown nama bahan
    assert 'start_date' in page and 'end_date' in page     # rentang tanggal
    assert "movement-inventory-filter" in page             # filter nama bahan
    assert "movement-source-filter" in page
    assert "movement-reset-filter" in page                 # tombol reset
    assert "DateRangeFilter" in page
    # Badge Masuk/Keluar.
    assert '"Masuk"' in page and '"Keluar"' in page

    app = (ROOT / "frontend" / "src" / "App.js").read_text(encoding="utf-8")
    assert "InventoryMovements" in app
    assert '"/inventory/movements": InventoryMovements' in app

    nav = (ROOT / "frontend" / "src" / "lib" / "nav.js").read_text(encoding="utf-8")
    assert 'to: "/inventory/movements"' in nav

    inventory_page = (ROOT / "frontend" / "src" / "pages" / "Inventory.jsx").read_text(encoding="utf-8")
    # Tautan ke halaman khusus ditambahkan...
    assert 'to="/inventory/movements"' in inventory_page
    assert "inventory-movements-link" in inventory_page
    # ...dan Riwayat Stok Opname TETAP ada.
    assert "Riwayat Stok Opname" in inventory_page
    assert 'api.get("/inventory/opname")' in inventory_page

