import asyncio
from datetime import date
from decimal import Decimal

from finance import get_profit_and_loss_report


def test_profit_loss_aggregates_account_and_expense_sources_for_requested_date_range():
    class FakePool:
        async def fetch(self, query, *args):
            normalized_query = " ".join(query.lower().split())
            assert "from public.view_profit_and_loss" in normalized_query
            assert "from public.view_profit_and_loss_summary" not in normalized_query
            assert "account_code" in normalized_query
            assert "account_category" in normalized_query
            assert "sum(balance) as balance" in normalized_query
            assert "group by account_code, account_name, account_category" in normalized_query
            # Versi lama view_profit_and_loss tidak memiliki account_code /
            # account_category; ambil secara dinamis dan lengkapi dari CoA.
            assert "to_jsonb(view_row)->>'account_code'" in normalized_query
            assert "to_jsonb(view_row)->>'account_category'" in normalized_query
            assert "to_jsonb(view_row)->>'account_id'" in normalized_query
            assert "nullif(to_jsonb(view_row)->>'account_id', '0')" in normalized_query
            assert "from public.chart_of_accounts as account_row" in normalized_query
            assert "view_row.account_code" not in normalized_query
            assert "view_row.account_category" not in normalized_query
            assert "when account_code = '5-51099' or lower(account_category) = 'operating_expense'" in normalized_query
            assert normalized_query.index("when account_code = '5-51099'") < normalized_query.index(
                "when coalesce(account_code, '') like '5-%'"
            )
            # Gerbang anti-HPP: SETIAP cabang pendapatan (kategori & nama) harus
            # menolak nama akun HPP supaya "Beban Pokok Pendapatan"/HPP tidak
            # pernah mengurangi total Pendapatan.
            assert "and lower(coalesce(account_name, '')) not like '%beban pokok%'" in normalized_query
            assert "and lower(coalesce(account_name, '')) not like '%hpp%'" in normalized_query
            assert "where account_type not in ('operating_expense', 'balance_sheet')" in normalized_query
            assert "from public.expenses as expense" in normalized_query
            assert "from public.transactions as trx" in normalized_query
            assert "jsonb_array_elements(" in normalized_query
            assert "to_jsonb(trx)->'payments'" in normalized_query
            assert "payment.value->>'payment_method'" in normalized_query
            assert "payment.value->>'metode'" in normalized_query
            assert "'cash', 'tunai', 'qris', 'card', 'credit', 'credit card', 'debit'" in normalized_query
            # `normalized_query` collapses whitespace, so a multiline
            # `coalesce(` becomes `coalesce( `. Assert the args and the
            # numeric guard regex independently to stay format-agnostic.
            assert "nullif(payment.value->>'amount', '')," in normalized_query
            assert "nullif(payment.value->>'nominal', '')," in normalized_query
            assert "~ '^[0-9]+([.][0-9]+)?$'" in normalized_query
            assert "when payment_totals.amount = trx.total::numeric then payment_totals.amount" in normalized_query
            assert "else trx.total::numeric" in normalized_query
            assert "sales_ledger.source_type = 'transaction'" in normalized_query
            assert "sales_ledger.source_id = trx.id::text" in normalized_query
            assert "sales_ledger.reference_number = 'pos-' || left(trx.id::text, 8)" in normalized_query
            assert "nullif(sales_ledger.credit_amount, 0)" in normalized_query
            assert "sales_ledger.account_type = 'revenue'" in normalized_query
            assert "coalesce(trx.status, 'paid') <> 'void'" in normalized_query
            assert "(trx.date at time zone 'asia/makassar')::date >= $1::date" in normalized_query
            assert "(trx.date at time zone 'asia/makassar')::date < $2::date" in normalized_query
            assert "from public.cash_movements as movement" not in normalized_query
            assert "from public.cash_movements" not in normalized_query
            assert "movement.type = 'out'" not in normalized_query
            assert "movement.\"timestamp\" >= $1::date" not in normalized_query
            assert "movement.\"timestamp\" < $2::date" not in normalized_query
            assert "to_jsonb(movement)->>'expense_category_id'" not in normalized_query
            assert "sum(movement.amount)::numeric as balance" not in normalized_query
            assert "from public.expenses as expense_mirror" in normalized_query
            assert "from public.expense_categories as expense_category" in normalized_query
            assert "from public.chart_of_accounts as chart_account" in normalized_query
            assert "sum(expense.amount)::numeric as balance" in normalized_query
            # Tanggal kalender bisnis memakai Asia/Makassar (WITA), bukan UTC.
            assert "(expense.date at time zone 'asia/makassar')::date >= $1::date" in normalized_query
            assert "(expense.date at time zone 'asia/makassar')::date < $2::date" in normalized_query
            assert "category.account_code" in normalized_query
            assert "source_type is distinct from 'expense'" in normalized_query
            assert "ledger.entry_date >= $1::date" in normalized_query
            assert "group by ledger.account_code, ledger.account_name, account_category" in normalized_query
            assert args == (date(2026, 11, 1), date(2026, 12, 1))
            return [
                {
                    "account_code": "4-40000",
                    "account_name": "Penjualan",
                    "account_category": "Pendapatan",
                    "account_type": "revenue",
                    "balance": Decimal("1000.00"),
                },
                {
                    "account_code": "5-50000",
                    "account_name": "HPP Barang",
                    "account_category": "Beban Pokok Pendapatan",
                    "account_type": "cost_of_goods_sold",
                    "balance": Decimal("200.00"),
                },
                {
                    "account_code": "5-50100",
                    "account_name": "Beban HPP - Tissu",
                    "account_category": "Beban Pokok Pendapatan",
                    "account_type": "cost_of_goods_sold",
                    "balance": Decimal("30.00"),
                },
                {
                    "account_code": "5-51099",
                    "account_name": "Beban Selisih Stok",
                    "account_category": "Beban Operasional",
                    "account_type": "operating_expense",
                    "balance": Decimal("12.00"),
                },
                {
                    "account_code": "6-60000",
                    "account_name": "Beban Operasional",
                    "account_category": "Beban Operasional",
                    "account_type": "operating_expense",
                    "balance": Decimal("50.00"),
                },
                {
                    "account_code": "6-60153",
                    "account_name": "Uang Makan",
                    "account_category": "Beban Operasional",
                    "account_type": "operating_expense",
                    "balance": Decimal("10.00"),
                },
                {
                    "account_code": "6-60154",
                    "account_name": "Uang Makan",
                    "account_category": "Beban Operasional",
                    "account_type": "operating_expense",
                    "balance": Decimal("5.00"),
                },
            ]

        async def fetchrow(self, query, *args):
            normalized_query = " ".join(query.lower().split())
            assert args == (date(2026, 11, 1), date(2026, 12, 1))
            if "as sales_discount" in normalized_query:
                assert "from public.transactions" in normalized_query
                assert 'coalesce("promodiscount", 0)' in normalized_query
                assert 'coalesce("pointsdiscount", 0)' in normalized_query
                assert (
                    "where (date at time zone 'asia/makassar')::date >= $1::date "
                    "and (date at time zone 'asia/makassar')::date < $2::date"
                ) in normalized_query
                return {"sales_discount": Decimal("75.00")}

            if "as ledger_discount" in normalized_query:
                # Bagian diskon yang SUDAH dijurnal ke 4-40100 di buku besar.
                # Di sini dibuat 0 supaya angka uji tetap deterministik; bagian
                # transaksi lama tetap dibaca lewat query "as sales_discount".
                assert "from public.general_ledger as ledger" in normalized_query
                assert "ledger.account_code = '4-40100'" in normalized_query
                return {"ledger_discount": Decimal("0")}

            assert "jsonb_array_elements" in normalized_query
            assert "from public.variant_ingredients" in normalized_query
            assert "join public.inventory" in normalized_query
            assert "join public.products" in normalized_query
            assert "ingredient.qty_needed * inventory.cost_per_unit" in normalized_query
            assert (
                "where (trx.date at time zone 'asia/makassar')::date >= $1::date "
                "and (trx.date at time zone 'asia/makassar')::date < $2::date"
            ) in normalized_query
            # Snapshot HPP diprioritaskan; HPP produk dan HPP varian tidak
            # boleh dijumlahkan bersamaan (dulu menyebabkan HPP membengkak).
            assert "nullif(sold.snapshot_hpp, 0)" in normalized_query
            assert "coalesce(variant.variant_hpp, product.hpp, 0)" in normalized_query
            assert "coalesce(product.hpp, 0) + case" not in normalized_query
            return {"hpp": Decimal("260.00"), "missing_products": 0}

    report = asyncio.run(
        get_profit_and_loss_report(
            FakePool(),
            start_date=date(2026, 11, 1),
            end_date=date(2026, 12, 1),
        )
    )

    assert report["summary"] == {
        "revenue": Decimal("1075.00"),
        "sales_discount": Decimal("75.00"),
        "hpp": Decimal("260.00"),
        "expenses": Decimal("77.00"),
        "net_profit": Decimal("663.00"),
    }
    assert [row["account_name"] for row in report["rows"]] == [
        "Penjualan",
        "Potongan Penjualan",
        "Beban Selisih Stok",
        "Beban Operasional",
        "Uang Makan",
        "Uang Makan",
        "Beban Pokok Pendapatan",
    ]
    assert [row["account_code"] for row in report["rows"] if row["account_name"] == "Uang Makan"] == [
        "6-60153",
        "6-60154",
    ]
    assert len([row for row in report["rows"] if row["account_code"] == "5-51099"]) == 1
    assert next(row for row in report["rows"] if row["account_code"] == "5-51099")["balance"] == Decimal("12.00")
    assert [row["account_type"] for row in report["rows"]] == [
        "revenue",
        "revenue",
        "expense",
        "expense",
        "expense",
        "expense",
        "cogs",
    ]
    assert report["rows"][-1]["balance"] == Decimal("260.00")
    # Hanya akun 5-50000 yang menjadi baris HPP; akun 5- lain (mis. 5-50100
    # "Beban HPP - Tissu") tidak lagi ditampilkan agar tidak dobel.
    assert [row["account_code"] for row in report["rows"] if row["account_type"] == "cogs"] == ["5-50000"]


def test_hpp_account_never_counted_as_revenue_even_when_view_mislabels_it():
    """Akun HPP/Beban Pokok Pendapatan tidak pernah dihitung sebagai Pendapatan.

    Perbaikan utama ada di definisi view (migrasi
    ``migrate_profit_loss_revenue_classification.sql``) yang menguji pola HPP
    lebih dulu. Sebagai jaring pengaman di sisi Python, baris apa pun yang
    NAMANYA memuat HPP ("beban pokok"/"hpp") tidak boleh dihitung sebagai
    ``revenue`` meski ``account_type`` dari view/DB salah melabelinya
    ``revenue``. Uji ini memasukkan baris akun 5-50000 ("Beban Pokok Pendapatan")
    dengan label revenue dan saldo debit pecahan, lalu memastikan laporan
    membuangnya dari Pendapatan sehingga total Pendapatan tetap bulat.
    """

    class FakePool:
        async def fetch(self, query, *args):
            normalized_query = " ".join(query.lower().split())
            # Gerbang anti-HPP ada di cabang kategori maupun nama akun.
            assert "not like '%beban pokok%'" in normalized_query
            assert "not like '%hpp%'" in normalized_query
            return [
                {
                    "account_code": "4-40000",
                    "account_name": "Pendapatan",
                    "account_category": "Pendapatan",
                    "account_type": "revenue",
                    "balance": Decimal("38633000.00"),
                },
                {
                    # Baris yang SALAH dilabeli view lama: account_type='revenue'
                    # padahal ini HPP (kode 5-50000) dengan saldo debit pecahan.
                    "account_code": "5-50000",
                    "account_name": "Beban Pokok Pendapatan",
                    "account_category": "Pendapatan",
                    "account_type": "revenue",
                    "balance": Decimal("-172362.72"),
                },
            ]

        async def fetchrow(self, query, *args):
            normalized_query = " ".join(query.lower().split())
            if "as sales_discount" in normalized_query:
                return {"sales_discount": Decimal("0")}
            if "as ledger_discount" in normalized_query:
                return {"ledger_discount": Decimal("0")}
            return {"hpp": Decimal("5000000.00"), "missing_products": 0}

    report = asyncio.run(
        get_profit_and_loss_report(
            FakePool(),
            start_date=date(2026, 11, 1),
            end_date=date(2026, 12, 1),
        )
    )

    # Pendapatan TIDAK boleh dipotong saldo HPP pecahan -> tetap bulat.
    assert report["summary"]["revenue"] == Decimal("38633000.00")
    assert report["summary"]["revenue"] == report["summary"]["revenue"].to_integral_value()
    # Tidak ada baris Pendapatan yang berasal dari akun HPP.
    revenue_rows = [row for row in report["rows"] if row["account_type"] == "revenue"]
    assert [row["account_code"] for row in revenue_rows] == ["4-40000"]
    assert "Beban Pokok Pendapatan" not in [row["account_name"] for row in revenue_rows]


def test_profit_loss_view_sql_classifies_hpp_before_revenue():
    """Definisi view (migrasi) harus menguji HPP SEBELUM pola '%pendapatan%'.

    Ini adalah akar masalah: bila cabang '%pendapatan%' diperiksa lebih dulu,
    akun "Beban Pokok Pendapatan" ikut dilabeli revenue. Selain urutan, definisi
    harus memuat gerbang ``account_type <> 'expense'`` sebagai jaring pengaman.
    """
    import re
    from pathlib import Path

    def strip_sql_comments(sql: str) -> str:
        sql = re.sub(r"/\*.*?\*/", " ", sql, flags=re.DOTALL)
        sql = re.sub(r"--[^\n]*", " ", sql)
        return sql

    backend_dir = Path(__file__).resolve().parents[1]
    migration = (backend_dir / "supabase" / "migrate_profit_loss_revenue_classification.sql").read_text(
        encoding="utf-8"
    )
    canonical = (backend_dir / "supabase" / "migrate_finance_module.sql").read_text(encoding="utf-8")

    for sql, label in ((migration, "migration"), (canonical, "canonical")):
        lowered = strip_sql_comments(sql).lower()
        beban_pokok_pos = lowered.index("like '%beban pokok%'")
        hpp_pos = lowered.index("like '%hpp%'")
        pendapatan_pos = lowered.index("like '%pendapatan%'")
        # HPP diuji lebih dulu di dalam CASE account_type.
        assert beban_pokok_pos < pendapatan_pos, label
        assert hpp_pos < pendapatan_pos, label
        # Gerbang account_type sebagai jaring pengaman pada cabang pendapatan.
        assert "coalesce(gl.account_type, '') <> 'expense'" in lowered, label
        # View tetap hanya membaca kolom legacy debit/credit (bukan *_amount).
        assert "coalesce(gl.debit, 0)" in lowered and "coalesce(gl.credit, 0)" in lowered, label
        assert "debit_amount" not in lowered, label

