import logging
import math
import re
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Optional, Sequence
from uuid import uuid4

import asyncpg

# Struktur data untuk baris jurnal umum
JournalLine = tuple[str, str, Decimal, Decimal]
logger = logging.getLogger(__name__)

ACCOUNT_PERSEDIAAN_BAHAN_ID = "1-10003"
ACCOUNT_BEBAN_SELISIH_STOK_ID = "5-51099"
ACCOUNT_BEBAN_OPERASIONAL_ID = "6-60000"
ACCOUNT_HPP_ID = "5-50000"
ACCOUNT_KAS_TUNAI_ID = "1-10001"
ACCOUNT_KAS_BANK_ID = "1-10002"
# Akun pendapatan bruto (kredit) dan akun kontra pendapatan untuk diskon
# penjualan (promo + tukar poin). Diskon dicatat sebagai DEBIT pada
# ``4-40100`` berpasangan dengan KREDIT ``4-40000`` supaya pendapatan bruto
# dan potongan penjualan terlihat eksplisit di buku besar/Chart of Accounts.
ACCOUNT_PENDAPATAN_ID = "4-40000"
ACCOUNT_DISKON_PENJUALAN_ID = "4-40100"
ACCOUNT_DISKON_PENJUALAN_NAME = "Diskon Penjualan"

# Nama akun kas/bank wajib sama dengan nama di Chart of Accounts. Sebelumnya
# beberapa pembentuk baris jurnal memakai nama literal "Bank"/"Kas" sehingga
# general_ledger menyimpan nama akun yang tidak ada di COA.
CASH_ACCOUNT_NAMES = {
    ACCOUNT_KAS_TUNAI_ID: "Kas Tunai",
    ACCOUNT_KAS_BANK_ID: "Kas Bank / QRIS",
}


def cash_account_name(account_code: Optional[str]) -> str:
    """Nama akun kas/bank sesuai Chart of Accounts untuk sebuah kode akun."""
    if account_code in CASH_ACCOUNT_NAMES:
        return CASH_ACCOUNT_NAMES[account_code]
    return account_code or "Kas Tunai"

# Akun biaya penunjang produksi (air galon, bumbu, es kristal, tissu, cup, dll.)
# dipindahkan dari seri 5- ke seri 8-. Semua kode berawalan "8-" adalah rincian
# Harga Pokok Penjualan (HPP) dan ditampilkan sebagai anak dari
# "Beban Pokok Pendapatan", bukan sebagai beban operasional.
ACCOUNT_HPP_DETAIL_PREFIX = "8-"
ACCOUNT_HPP_DETAIL_CATEGORY = "Bahan Penunjang"


def is_hpp_detail_account_code(account_code: Optional[str]) -> bool:
    """True bila kode akun termasuk kelompok biaya penunjang HPP (seri 8-)."""
    return str(account_code or "").strip().startswith(ACCOUNT_HPP_DETAIL_PREFIX)

# Nama akun yang menandakan HPP / Beban Pokok Pendapatan. Gerbang anti-HPP di
# bawah memakai daftar ini agar akun HPP TIDAK PERNAH dihitung sebagai
# Pendapatan, sekalipun view/database salah melabelinya ``account_type =
# 'revenue'`` (mis. "Beban Pokok Pendapatan" 5-50000 yang namanya memuat
# "pendapatan").
HPP_ACCOUNT_NAME_MARKERS = (
    "beban pokok",
    "hpp",
    "tissu",
    "bumbu",
    "persediaan bahan",
    "persediaan barang",
)


def is_hpp_account_name(account_name: Optional[str]) -> bool:
    """True bila nama akun menandakan HPP / Beban Pokok Pendapatan."""
    normalized = str(account_name or "").strip().casefold()
    return any(marker in normalized for marker in HPP_ACCOUNT_NAME_MARKERS)

KATEGORI_PENGELUARAN_FALLBACK = {
    "pembelian bahan baku": ACCOUNT_PERSEDIAAN_BAHAN_ID,
    "biaya operasional": ACCOUNT_BEBAN_OPERASIONAL_ID,
    "biaya angkut/pengiriman": ACCOUNT_HPP_ID,
    "uang makan": "6-60153",
    "belanja bahan baku": ACCOUNT_HPP_ID,
    "operasional harian": "6-60203",
    # Biaya penunjang produksi (HPP) — seri 8-
    "air galon": "8-51001",
    "creamer/fullcream": "8-51002",
    "es kristal": "8-51004",
    "bumbu/sayur": "8-51005",
    "tissu": "8-51006",
    "cup/sealer/pipet/tutup": "8-51007",
}


async def get_account_balances(pool: Any) -> list[dict[str, Any]]:
    raw_rows = None
    try:
        raw_rows = await pool.fetch(
            """
            select
              coalesce(
                nullif(btrim(to_jsonb(account)->>'kode_akun'), ''),
                nullif(btrim(to_jsonb(account)->>'account_code'), '')
              ) as kode_akun,
              coalesce(
                nullif(btrim(to_jsonb(account)->>'nama_akun'), ''),
                nullif(btrim(to_jsonb(account)->>'account_name'), '')
              ) as nama_akun,
              coalesce(
                nullif(btrim(to_jsonb(account)->>'kategori_akun'), ''),
                nullif(btrim(to_jsonb(account)->>'account_category'), '')
              ) as kategori_akun,
              to_jsonb(account)->>'current_balance' as current_balance
            from public.chart_of_accounts as account
            order by kode_akun
            """
        )
        logger.debug("Raw chart_of_accounts balance response: %r", [dict(row) for row in raw_rows])

        accounts = []
        seen_codes = set()
        for row in raw_rows:
            account = dict(row)
            code = str(account.get("kode_akun") or "").strip()
            name = str(account.get("nama_akun") or "").strip()
            category = str(account.get("kategori_akun") or "").strip()
            if not code or not name or not category:
                raise ValueError("Chart of Accounts berisi kode, nama, atau kategori akun kosong.")
            if code in seen_codes:
                raise ValueError(f"Chart of Accounts berisi kode akun duplikat: {code}.")
            seen_codes.add(code)

            try:
                balance = Decimal(str(account["current_balance"]))
            except (InvalidOperation, KeyError, TypeError, ValueError) as error:
                raise ValueError(f"Saldo current_balance akun {code} bukan nilai numerik yang valid.") from error
            if not balance.is_finite():
                raise ValueError(f"Saldo current_balance akun {code} bukan nilai numerik yang valid.")

            accounts.append({
                "kode_akun": code,
                "nama_akun": name,
                "kategori_akun": canonical_account_category(category, code),
                "current_balance": balance,
                "saldo_terupdate": balance,
            })
        return accounts
    except Exception:
        logger.exception(
            "Gagal mengambil atau mengonversi saldo chart_of_accounts; raw_response=%r",
            [dict(row) for row in raw_rows] if raw_rows is not None else None,
        )
        raise


def account_type_from_category(
    account_category: Optional[str],
    account_code: Optional[str] = None,
) -> Optional[str]:
    category = (account_category or "").strip().casefold()
    canonical_types = {
        "asset": "asset",
        "assets": "asset",
        "aset": "asset",
        "aktiva": "asset",
        "kas": "asset",
        "cash": "asset",
        "kas & bank": "asset",
        "kas dan bank": "asset",
        "cash & bank": "asset",
        "cash and bank": "asset",
        "liability": "liability",
        "liabilities": "liability",
        "liabilitas": "liability",
        "kewajiban": "liability",
        "utang": "liability",
        "hutang": "liability",
        "equity": "equity",
        "ekuitas": "equity",
        "modal": "equity",
        "revenue": "revenue",
        "pendapatan": "revenue",
        "income": "revenue",
        "cost_of_goods_sold": "expense",
        "operating_expense": "expense",
        "expense": "expense",
        "expenses": "expense",
        "beban": "expense",
        "biaya": "expense",
        "bahan penunjang": "expense",
    }
    if category in canonical_types:
        return canonical_types[category]
    if category == "balance_sheet":
        return {
            "1": "asset",
            "2": "liability",
            "3": "equity",
            "4": "revenue",
            "5": "expense",
            "6": "expense",
            "8": "expense",
        }.get((account_code or "").strip()[:1])

    category_prefixes = (
        (("kas", "cash", "bank"), "asset"),
        (("asset", "assets", "aset", "aktiva"), "asset"),
        (("liabilit", "kewajiban", "utang", "hutang"), "liability"),
        (("equity", "ekuitas", "modal"), "equity"),
        (("revenue", "pendapatan", "income"), "revenue"),
        (("expense", "beban", "biaya"), "expense"),
    )
    for prefixes, account_type in category_prefixes:
        if category.startswith(prefixes):
            return account_type
    return {
        "1": "asset",
        "2": "liability",
        "3": "equity",
        "4": "revenue",
        "5": "expense",
        "6": "expense",
        "8": "expense",
    }.get((account_code or "").strip()[:1])


# ---------------------------------------------------------------------------
# Normalisasi kategori akun (chart_of_accounts.account_category)
# ---------------------------------------------------------------------------
# Kolom account_category dipakai sebagai FILTER di beberapa query laporan
# (klasifikasi laba-rugi, neraca, deteksi kas/bank, sisi saldo normal), jadi
# nilainya tidak boleh berupa string mentah yang berbeda-beda untuk arti yang
# sama. Tabel di bawah memetakan semua varian yang pernah muncul (warisan
# snake_case maupun label Indonesia) ke satu label baku berbahasa Indonesia.
CANONICAL_ACCOUNT_CATEGORIES: dict[str, str] = {
    # Aset
    "asset": "Aset Lancar",
    "assets": "Aset Lancar",
    "aset": "Aset Lancar",
    "aset lancar": "Aset Lancar",
    "aset tetap": "Aset Tetap",
    "aktiva": "Aset Lancar",
    "aktiva lancar": "Aset Lancar",
    # Kas & bank
    "kas": "Kas & Bank",
    "kas & bank": "Kas & Bank",
    "kas dan bank": "Kas & Bank",
    "cash": "Kas & Bank",
    "cash & bank": "Kas & Bank",
    "cash and bank": "Kas & Bank",
    "bank": "Kas & Bank",
    # Liabilitas
    "liability": "Liabilitas",
    "liabilities": "Liabilitas",
    "liabilitas": "Liabilitas",
    "kewajiban": "Liabilitas",
    "utang": "Liabilitas",
    "hutang": "Liabilitas",
    # Ekuitas
    "equity": "Ekuitas",
    "ekuitas": "Ekuitas",
    "modal": "Ekuitas",
    # Pendapatan
    "revenue": "Pendapatan",
    "pendapatan": "Pendapatan",
    "income": "Pendapatan",
    "pendapatan lainnya": "Pendapatan Lainnya",
    "pendapatan lain-lain": "Pendapatan Lainnya",
    "pendapatan lain - lain": "Pendapatan Lainnya",
    # Beban pokok pendapatan (HPP)
    "cost_of_goods_sold": "Beban Pokok Pendapatan",
    "beban pokok pendapatan": "Beban Pokok Pendapatan",
    "beban hpp": "Beban Pokok Pendapatan",
    "hpp": "Beban Pokok Pendapatan",
    "harga pokok penjualan": "Beban Pokok Pendapatan",
    # Beban operasional
    "operating_expense": "Beban Operasional",
    "beban operasional": "Beban Operasional",
    "biaya operasional": "Beban Operasional",
    "expense": "Beban Operasional",
    "expenses": "Beban Operasional",
    "beban": "Beban Operasional",
    "biaya": "Beban Operasional",
    # Bahan penunjang (rincian HPP seri 8-)
    "bahan penunjang": "Bahan Penunjang",
}

# Label baku cadangan bila kategori kosong/tidak dikenal, ditentukan dari
# awalan kode akun agar hasilnya tetap konsisten.
CANONICAL_CATEGORY_BY_CODE_PREFIX: dict[str, str] = {
    "1": "Aset Lancar",
    "2": "Liabilitas",
    "3": "Ekuitas",
    "4": "Pendapatan",
    "5": "Beban Pokok Pendapatan",
    "6": "Beban Operasional",
    "8": "Bahan Penunjang",
    "9": "Aset Tetap",
}

# Nilai kategori aset yang masih generik (belum menyebut lancar/tetap). Bila
# sebuah akun memakai salah satunya DAN berada pada seri kode 9-, akun tersebut
# adalah aset tetap, bukan aset lancar.
GENERIC_ASSET_CATEGORIES = frozenset(
    {"", "asset", "assets", "aset", "aktiva", "balance_sheet"}
)


def canonical_account_category(
    account_category: Optional[str],
    account_code: Optional[str] = None,
) -> str:
    """Kembalikan label kategori akun baku berbahasa Indonesia.

    Menerima nilai mentah apa pun yang pernah tersimpan di
    ``chart_of_accounts.account_category`` (mis. ``operating_expense``,
    ``bahan penunjang``, ``Asset``, ``Beban HPP``) dan memetakannya ke satu
    label baku. Nilai ``balance_sheet`` dan nilai tak dikenal dipetakan lewat
    awalan kode akun.
    """
    normalized = " ".join(str(account_category or "").split()).casefold()
    code_prefix = str(account_code or "").strip()[:1]
    # Seri kode 9- adalah kelompok aset tetap. Nilai kategori generik
    # ("asset"/"aset"/"aktiva") atau nilai kosong pada seri ini diperlakukan
    # sebagai Aset Tetap agar tidak dipaksa menjadi Aset Lancar.
    if code_prefix == "9" and normalized in GENERIC_ASSET_CATEGORIES:
        return "Aset Tetap"
    if normalized and normalized != "balance_sheet":
        canonical = CANONICAL_ACCOUNT_CATEGORIES.get(normalized)
        if canonical is not None:
            return canonical
        # Nilai gabungan seperti "Kas & Bank - Aset Lancar".
        # Kunci terpanjang diuji lebih dulu supaya "aset tetap" tidak tertimpa
        # oleh kunci "aset".
        for key, value in sorted(
            CANONICAL_ACCOUNT_CATEGORIES.items(),
            key=lambda item: len(item[0]),
            reverse=True,
        ):
            if normalized.startswith(f"{key} "):
                return value
    return CANONICAL_CATEGORY_BY_CODE_PREFIX.get(
        code_prefix,
        "Aset Lancar",
    )


def is_cash_bank_account(
    account_category: Optional[str],
    account_code: Optional[str],
    account_name: Optional[str],
) -> bool:
    category = (account_category or "").strip().casefold()
    if re.search(r"kas|cash|bank", category):
        return True
    return bool(
        (account_code or "").strip().startswith("1-")
        and re.search(r"kas|bank|cash|qris|rekening", account_name or "", re.IGNORECASE)
    )


async def get_cash_bank_accounts(connection: Any, account_code: Optional[str] = None) -> list[dict[str, Any]]:
    rows = await connection.fetch(
        """
        select
          coalesce(
            nullif(btrim(to_jsonb(account)->>'account_code'), ''),
            nullif(btrim(to_jsonb(account)->>'kode_akun'), ''),
            nullif(btrim(to_jsonb(account)->>'code'), ''),
            nullif(btrim(to_jsonb(account)->>'kode'), '')
          ) as account_code,
          coalesce(
            nullif(btrim(to_jsonb(account)->>'account_name'), ''),
            nullif(btrim(to_jsonb(account)->>'nama_akun'), ''),
            nullif(btrim(to_jsonb(account)->>'name'), '')
          ) as account_name,
          coalesce(
            nullif(btrim(to_jsonb(account)->>'account_category'), ''),
            nullif(btrim(to_jsonb(account)->>'kategori_akun'), ''),
            nullif(btrim(to_jsonb(account)->>'category'), '')
          ) as account_category
        from public.chart_of_accounts as account
        where ($1::text is null or coalesce(
          nullif(btrim(to_jsonb(account)->>'account_code'), ''),
          nullif(btrim(to_jsonb(account)->>'kode_akun'), ''),
          nullif(btrim(to_jsonb(account)->>'code'), ''),
          nullif(btrim(to_jsonb(account)->>'kode'), '')
        ) = $1)
        order by account_code
        """,
        account_code,
    )
    return [
        {
            "account_code": row["account_code"],
            "account_name": row["account_name"],
            "account_category": row["account_category"],
        }
        for row in rows
        if is_cash_bank_account(
            row["account_category"],
            row["account_code"],
            row["account_name"],
        )
    ]


async def get_cash_bank_balances(connection: Any) -> list[dict[str, Any]]:
    rows = await connection.fetch(
        """
        select
          coalesce(account.account_code, ledger.account_code) as account_code,
          ledger.account_name as sumber_dana,
                    sum(
                        coalesce(nullif(ledger.debit_amount, 0), ledger.debit, 0)
                        - coalesce(nullif(ledger.credit_amount, 0), ledger.credit, 0)
                    ) as saldo_berjalan
        from public.general_ledger as ledger
        left join lateral (
          select
            coalesce(
              nullif(btrim(to_jsonb(account_row)->>'account_code'), ''),
              nullif(btrim(to_jsonb(account_row)->>'kode_akun'), ''),
              nullif(btrim(to_jsonb(account_row)->>'code'), ''),
              nullif(btrim(to_jsonb(account_row)->>'kode'), '')
            ) as account_code,
            coalesce(
              nullif(btrim(to_jsonb(account_row)->>'account_category'), ''),
              nullif(btrim(to_jsonb(account_row)->>'kategori_akun'), ''),
              nullif(btrim(to_jsonb(account_row)->>'category'), '')
            ) as account_category
          from public.chart_of_accounts as account_row
          where coalesce(
                  nullif(btrim(to_jsonb(account_row)->>'account_code'), ''),
                  nullif(btrim(to_jsonb(account_row)->>'kode_akun'), ''),
                  nullif(btrim(to_jsonb(account_row)->>'code'), ''),
                  nullif(btrim(to_jsonb(account_row)->>'kode'), '')
                ) = ledger.account_code
             or coalesce(
                  nullif(btrim(to_jsonb(account_row)->>'account_name'), ''),
                  nullif(btrim(to_jsonb(account_row)->>'nama_akun'), ''),
                  nullif(btrim(to_jsonb(account_row)->>'name'), '')
                ) = ledger.account_name
          order by case
            when coalesce(
              nullif(btrim(to_jsonb(account_row)->>'account_code'), ''),
              nullif(btrim(to_jsonb(account_row)->>'kode_akun'), ''),
              nullif(btrim(to_jsonb(account_row)->>'code'), ''),
              nullif(btrim(to_jsonb(account_row)->>'kode'), '')
            ) = ledger.account_code then 0 else 1 end
          limit 1
        ) as account on true
        where nullif(btrim(ledger.account_name), '') is not null
          and (
            lower(coalesce(account.account_category, '')) like '%kas%'
            or lower(coalesce(account.account_category, '')) like '%cash%'
            or lower(coalesce(account.account_category, '')) like '%bank%'
            or (
                            (
                                coalesce(account.account_code, ledger.account_code) like '1-%'
                                or ledger.account_code is null
                            )
              and lower(ledger.account_name) ~ '(kas|bank|cash|qris|rekening)'
            )
          )
        group by coalesce(account.account_code, ledger.account_code), ledger.account_name
        order by coalesce(account.account_code, ledger.account_code), ledger.account_name
        """
    )
    return [dict(row) for row in rows]


def _normal_balance_side(account: dict, account_type: Optional[str]) -> str:
    normal_balance = str(account.get("normal_balance") or "").strip().lower()
    if normal_balance in {"debit", "debet", "dr"}:
        return "debit"
    if normal_balance in {"credit", "kredit", "cr"}:
        return "credit"
    return "debit" if account_type in {"asset", "expense"} else "credit"


async def get_funding_account_balance(connection: Any, account_code: str) -> Decimal:
    """Saldo berjalan satu akun kas/bank dari ledger resmi (general_ledger).

    `general_ledger` adalah ledger otoritatif dan menyimpan DUA pasang kolom
    nominal (legacy `debit`/`credit` dan `debit_amount`/`credit_amount`), jadi
    pembacaan wajib memakai pola coalesce ganda. Tabel legacy
    `jurnal_transaksi` TIDAK boleh dipakai untuk validasi saldo kas karena
    hanya menerima sisi keluar (pengeluaran/pembelian) sementara pendapatan POS
    hanya ditulis ke `general_ledger`, sehingga saldo di sana bisa negatif
    padahal kas fisik tersedia.
    """
    if not account_code:
        return Decimal("0.00")
    value = await connection.fetchval(
        """
        select coalesce(
            sum(
                coalesce(nullif(ledger.debit_amount, 0), ledger.debit, 0)
                - coalesce(nullif(ledger.credit_amount, 0), ledger.credit, 0)
            ),
            0
        )
        from public.general_ledger as ledger
        where ledger.account_code = $1
        """,
        account_code,
    )
    return _money(value)


async def get_chart_of_accounts(
    pool: Any,
    start_date: Optional[date] = None,
    end_date: Optional[date] = None,
) -> list[dict]:
    accounts = await pool.fetch(
        """
        select
          coalesce(
            nullif(to_jsonb(account)->>'account_code', ''),
            nullif(to_jsonb(account)->>'kode_akun', ''),
            nullif(to_jsonb(account)->>'code', ''),
            nullif(to_jsonb(account)->>'kode', ''),
            ''
          ) as account_code,
          coalesce(
            nullif(to_jsonb(account)->>'normal_balance', ''),
            nullif(to_jsonb(account)->>'normal_side', ''),
            nullif(to_jsonb(account)->>'saldo_normal', ''),
            ''
          ) as normal_balance,
          account_name,
          account_category
        from public.chart_of_accounts as account
        where nullif(btrim(account_name), '') is not null
        order by account_code, account_name, account_category
        """
    )
    ledger_rows = await pool.fetch(
        """
        select
          account_code,
          account_name,
          account_type,
                    sum(coalesce(nullif(debit_amount, 0), debit, 0)) as total_debit,
                    sum(coalesce(nullif(credit_amount, 0), credit, 0)) as total_credit,
          count(*) as mutation_count
        from public.general_ledger
        where ($1::date is null or transaction_date >= $1)
          and ($2::date is null or transaction_date <= $2)
        group by account_code, account_name, account_type
        """,
        start_date,
        end_date,
    )
    balances_by_code: dict[tuple[str, str], dict[str, Any]] = {}
    balances_by_name: dict[tuple[str, str], dict[str, Any]] = {}
    for row in ledger_rows:
        balances = balances_by_code if row["account_code"] else balances_by_name
        key = (
            (row["account_code"], row["account_type"])
            if row["account_code"]
            else (row["account_name"], row["account_type"])
        )
        if key not in balances:
            balances[key] = {
                "debit": row["total_debit"],
                "credit": row["total_credit"],
                "mutation_count": row["mutation_count"],
            }
        else:
            balances[key]["debit"] += row["total_debit"]
            balances[key]["credit"] += row["total_credit"]
            balances[key]["mutation_count"] += row["mutation_count"]

    result = []
    for account_row in accounts:
        account = dict(account_row)
        account_type = account_type_from_category(account["account_category"], account["account_code"])
        mutation = balances_by_code.get((account["account_code"], account_type))
        if mutation is None:
            mutation = balances_by_name.get((account["account_name"], account_type))
        normal_balance = _normal_balance_side(account, account_type)
        debit = mutation["debit"] if mutation else 0
        credit = mutation["credit"] if mutation else 0
        account.update({
            "account_category": canonical_account_category(
                account["account_category"], account["account_code"]
            ),
            "account_type": account_type,
            "balance": debit - credit if normal_balance == "debit" else credit - debit,
            "has_mutations": bool(mutation and mutation["mutation_count"]),
        })
        result.append(account)
    return sorted(result, key=lambda account: (account["account_code"], account["account_name"]))


def _money(value: Any) -> Decimal:
    return Decimal(str(value or 0)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def exclude_void_transactions(txs: Sequence[Any]) -> list[Any]:
    """Buang transaksi void dari agregasi laporan (pendapatan/HPP/metode/harian).

    Transaksi dengan ``status == "void"`` penjualan + HPP-nya sudah dibalik oleh
    entri jurnal pembalik (``reverse_checkout_journal_entries``), sehingga
    membaca ulang transaksi tersebut dari tabel ``transactions`` akan menghitung
    gandanya (pendapatan/HPP jadi terkoreksi dua kali). Agregasi berbasis buku
    besar sudah bersih dengan sendirinya karena pembalik juga tercatat di
    ``general_ledger``.

    Fungsi murni (tanpa I/O) supaya bisa dipakai seragam oleh ``server.py``
    (``report_summary``) dan ``reports.py``. Kolom ``status`` hanya muncul
    setelah migrasi ``supabase/migrate_transaction_void_columns.sql``; sebelum
    itu tidak ada transaksi yang terfilter sehingga perilaku lama tetap sama.
    """
    return [t for t in (txs or []) if str((t or {}).get("status") or "").strip().lower() != "void"]


async def get_profit_and_loss_report(
    pool: Any,
    start_date: date,
    end_date: date,
) -> dict[str, Any]:
    rows = await pool.fetch(
        """
        with report_rows as (
          select account_code, account_name, account_category, account_type, balance
          from (
            select
              account_code,
              account_name,
              account_category,
              case
                when lower(account_category) = 'cost_of_goods_sold'
                  or lower(account_category) like 'beban pokok%'
                  then 'cost_of_goods_sold'
                when account_code = '5-51099'
                  or lower(account_category) = 'operating_expense'
                  or lower(account_category) like 'beban operasional%'
                  then 'operating_expense'
                                when coalesce(account_code, '') like '8-%'
                                    or lower(account_category) like 'bahan penunjang%'
                                    then 'cost_of_goods_sold'
                -- Gerbang anti-HPP ditempel di SETIAP cabang pendapatan: nama
                -- akun yang memuat 'beban pokok'/'hpp' TIDAK PERNAH dianggap
                -- pendapatan meski kategori/kode akunnya "Pendapatan"/"4-".
                -- Inilah yang mencegah "Beban Pokok Pendapatan" (5-50000)
                -- mengurangi total Pendapatan.
                when (
                    lower(account_category) in ('revenue', 'income')
                    or lower(account_category) like 'pendapatan%'
                  )
                  and lower(coalesce(account_name, '')) not like '%beban pokok%'
                  and lower(coalesce(account_name, '')) not like '%hpp%'
                  then 'revenue'
                when coalesce(account_code, '') like '5-%'
                  then 'cost_of_goods_sold'
                when lower(account_name) like '%beban pokok%'
                  or lower(account_name) like '%hpp%'
                  or lower(account_name) like '%tissu%'
                  or lower(account_name) like '%bumbu%'
                  or lower(account_name) like '%persediaan bahan%'
                  or lower(account_name) like '%persediaan barang%'
                  then 'cost_of_goods_sold'
                when coalesce(account_code, '') like '4-%'
                  or lower(account_category) like 'revenue%'
                  or lower(account_category) like 'pendapatan%'
                  or lower(account_category) like 'income%'
                  then 'revenue'
                when coalesce(account_code, '') like '6-%'
                  or lower(account_category) in ('expense', 'expenses')
                  or lower(account_category) like 'biaya%'
                  or lower(account_category) like 'beban%'
                  then 'operating_expense'
                when lower(account_category) like 'expense%'
                  then 'operating_expense'
                when coalesce(account_code, '') like '1-%'
                  or coalesce(account_code, '') like '2-%'
                  or coalesce(account_code, '') like '3-%'
                  or lower(account_category) in ('asset', 'liability', 'equity', 'balance_sheet')
                  then 'balance_sheet'
                -- Cabang pendapatan dari NAMA akun juga dijaga agar nama yang
                -- memuat 'beban pokok'/'hpp' (HPP) tidak pernah masuk Pendapatan.
                when (
                    lower(account_name) like '%pendapatan%'
                    or lower(account_name) like '%omset%'
                  )
                  and lower(coalesce(account_name, '')) not like '%beban pokok%'
                  and lower(coalesce(account_name, '')) not like '%hpp%'
                  then 'revenue'
                when lower(account_name) like '%kas%'
                  or lower(account_name) like '%bank%'
                  or lower(account_name) like '%qris%'
                  or lower(account_name) like '%utang%'
                  then 'balance_sheet'
                else 'balance_sheet'
              end as account_type,
              sum(balance) as balance
            from (
              select
                coalesce(
                  nullif(to_jsonb(view_row)->>'account_code', ''),
                  chart_account.account_code
                ) as account_code,
                coalesce(
                  nullif(to_jsonb(view_row)->>'account_name', ''),
                  chart_account.account_name
                ) as account_name,
                coalesce(
                  nullif(to_jsonb(view_row)->>'account_category', ''),
                  chart_account.account_category
                ) as account_category,
                coalesce(
                  nullif(to_jsonb(view_row)->>'balance', '')::numeric,
                  0
                ) as balance
              from public.view_profit_and_loss as view_row
              left join lateral (
                select
                  coalesce(
                    nullif(btrim(to_jsonb(account_row)->>'account_code'), ''),
                    nullif(btrim(to_jsonb(account_row)->>'kode_akun'), ''),
                    nullif(btrim(to_jsonb(account_row)->>'code'), ''),
                    nullif(btrim(to_jsonb(account_row)->>'kode'), '')
                  ) as account_code,
                  coalesce(
                    nullif(btrim(to_jsonb(account_row)->>'account_name'), ''),
                    nullif(btrim(to_jsonb(account_row)->>'nama_akun'), ''),
                    nullif(btrim(to_jsonb(account_row)->>'name'), '')
                  ) as account_name,
                  coalesce(
                    nullif(btrim(to_jsonb(account_row)->>'account_category'), ''),
                    nullif(btrim(to_jsonb(account_row)->>'kategori_akun'), ''),
                    nullif(btrim(to_jsonb(account_row)->>'category'), '')
                  ) as account_category
                from public.chart_of_accounts as account_row
                where (
                  nullif(to_jsonb(view_row)->>'account_id', '') is not null
                  and nullif(to_jsonb(view_row)->>'account_id', '0')
                    = nullif(to_jsonb(account_row)->>'id', '')
                )
                  or lower(btrim(coalesce(
                    to_jsonb(account_row)->>'account_name',
                    to_jsonb(account_row)->>'nama_akun',
                    to_jsonb(account_row)->>'name',
                    ''
                  ))) = lower(btrim(coalesce(
                    to_jsonb(view_row)->>'account_name',
                    ''
                  )))
                order by (
                  nullif(to_jsonb(view_row)->>'account_id', '0')
                  = nullif(to_jsonb(account_row)->>'id', '')
                ) desc, account_code
                limit 1
              ) as chart_account on true
              where view_row.transaction_date >= $1::date
                and view_row.transaction_date < $2::date
            ) as source_rows
            group by account_code, account_name, account_category
          ) as summary_rows
          where account_type not in ('operating_expense', 'balance_sheet')
                        and coalesce(account_code, '') not like '8-%'
                        -- Akun kontra pendapatan "Diskon Penjualan" (4-40100)
                        -- ditampilkan sebagai satu baris "Potongan Penjualan"
                        -- di bawah ini, bukan sebagai baris pendapatan buku
                        -- besar, supaya tidak terhitung dua kali.
                        and coalesce(account_code, '') <> '4-40100'
                        -- Akun transit/penampungan aset (mis. 1-10004 "Rek. Belanja")
                        -- dikecualikan agar tidak ikut sebagai Beban Operasional.
                        and coalesce(account_code, '') not like '1-%'
                        and lower(coalesce(account_category, '')) not like 'bahan penunjang%'

          union all

          -- Transaksi yang belum memiliki kredit pendapatan di buku besar
          -- tetap masuk satu kali. Rincian split payment hanya dipakai jika
          -- kaki pembayaran validnya tepat sama dengan total transaksi.
          select
            '4-40000' as account_code,
            'Pendapatan' as account_name,
            'Pendapatan' as account_category,
            'revenue' as account_type,
            sum(
              case
                when payment_totals.amount = trx.total::numeric then payment_totals.amount
                else trx.total::numeric
              end
            ) as balance
          from public.transactions as trx
          left join lateral (
            select sum(
              case
                when lower(btrim(coalesce(
                  nullif(btrim(payment.value->>'method'), ''),
                  nullif(btrim(payment.value->>'payment_method'), ''),
                  nullif(btrim(payment.value->>'metode'), ''),
                  ''
                ))) in ('cash', 'tunai', 'qris', 'card', 'credit', 'credit card', 'debit')
                  and coalesce(
                    nullif(payment.value->>'amount', ''),
                    nullif(payment.value->>'nominal', ''),
                    ''
                  ) ~ '^[0-9]+([.][0-9]+)?$'
                  then coalesce(
                    nullif(payment.value->>'amount', ''),
                    nullif(payment.value->>'nominal', '')
                  )::numeric
                else 0::numeric
              end
            ) as amount
            from jsonb_array_elements(
              case
                when jsonb_typeof(to_jsonb(trx)->'payments') = 'array'
                  then to_jsonb(trx)->'payments'
                else '[]'::jsonb
              end
            ) as payment(value)
          ) as payment_totals on true
          where (trx.date at time zone 'Asia/Makassar')::date >= $1::date
            and (trx.date at time zone 'Asia/Makassar')::date < $2::date
            and coalesce(trx.status, 'paid') <> 'void'
            and trx.total > 0
            and not exists (
              select 1
              from public.general_ledger as sales_ledger
              where (
                (
                  sales_ledger.source_type = 'transaction'
                  and sales_ledger.source_id = trx.id::text
                )
                or sales_ledger.reference_number = trx.id::text
                or sales_ledger.reference_number = 'POS-' || left(trx.id::text, 8)
              )
                and coalesce(
                  nullif(sales_ledger.credit_amount, 0),
                  sales_ledger.credit,
                  0
                ) > 0
                and (
                  sales_ledger.account_type = 'revenue'
                  or coalesce(sales_ledger.account_code, '') like '4-%'
                )
            )

          union all

                    select
                        ledger.account_code,
                        ledger.account_name,
                        coalesce(
                            nullif(btrim(account.account_category), ''),
                            'Bahan Penunjang'
                        ) as account_category,
                        'cost_of_goods_sold' as account_type,
                        sum(
                            coalesce(nullif(ledger.debit_amount, 0), ledger.debit, 0)
                            - coalesce(nullif(ledger.credit_amount, 0), ledger.credit, 0)
                        ) as balance
                    from public.general_ledger as ledger
                    left join lateral (
                        select coalesce(
                                         nullif(btrim(to_jsonb(account_row)->>'account_category'), ''),
                                         nullif(btrim(to_jsonb(account_row)->>'kategori_akun'), ''),
                                         nullif(btrim(to_jsonb(account_row)->>'category'), '')
                                     ) as account_category
                        from public.chart_of_accounts as account_row
                        where coalesce(
                                        nullif(to_jsonb(account_row)->>'account_code', ''),
                                        nullif(to_jsonb(account_row)->>'kode_akun', ''),
                                        nullif(to_jsonb(account_row)->>'code', ''),
                                        nullif(to_jsonb(account_row)->>'kode', '')
                                    ) = ledger.account_code
                        limit 1
                    ) as account on true
                    where ledger.entry_date >= $1::date
                        and ledger.entry_date < $2::date
                        and coalesce(ledger.account_code, '') like '8-%'
                        and ledger.source_type is distinct from 'expense'
                        and not exists (
                            select 1
                            from public.expenses as expense_mirror
                            where coalesce(ledger.reference_number, '') = 'EXP-' || left(expense_mirror.id::text, 8)
                        )
                    group by ledger.account_code, ledger.account_name, account.account_category

                    union all

          select
                                                coalesce(
                                                        nullif(btrim(ledger.account_code), ''),
                                                        account.account_code
                                                ) as account_code,
            ledger.account_name,
            coalesce(nullif(btrim(account.account_category), ''), 'Beban Operasional') as account_category,
            'operating_expense' as account_type,
                        sum(
                            coalesce(nullif(ledger.debit_amount, 0), ledger.debit, 0)
                            - coalesce(nullif(ledger.credit_amount, 0), ledger.credit, 0)
                        ) as balance
          from public.general_ledger as ledger
          left join lateral (
                        select coalesce(
                                         nullif(btrim(to_jsonb(account_row)->>'account_code'), ''),
                                         nullif(btrim(to_jsonb(account_row)->>'kode_akun'), ''),
                                         nullif(btrim(to_jsonb(account_row)->>'code'), ''),
                                         nullif(btrim(to_jsonb(account_row)->>'kode'), '')
                                     ) as account_code,
                                     coalesce(
                     nullif(btrim(to_jsonb(account_row)->>'account_category'), ''),
                     nullif(btrim(to_jsonb(account_row)->>'kategori_akun'), ''),
                     nullif(btrim(to_jsonb(account_row)->>'category'), '')
                   ) as account_category
            from public.chart_of_accounts as account_row
                        where coalesce(
                    nullif(to_jsonb(account_row)->>'account_code', ''),
                    nullif(to_jsonb(account_row)->>'kode_akun', ''),
                    nullif(to_jsonb(account_row)->>'code', ''),
                    nullif(to_jsonb(account_row)->>'kode', '')
                  ) = ledger.account_code
                             or (
                                 nullif(btrim(ledger.account_code), '') is null
                                 and lower(btrim(ledger.account_name)) = lower(btrim(coalesce(
                                     to_jsonb(account_row)->>'account_name',
                                     to_jsonb(account_row)->>'nama_akun',
                                     ''
                                 )))
                             )
                        order by (
                            coalesce(
                                nullif(to_jsonb(account_row)->>'account_code', ''),
                                nullif(to_jsonb(account_row)->>'kode_akun', ''),
                                nullif(to_jsonb(account_row)->>'code', ''),
                                nullif(to_jsonb(account_row)->>'kode', '')
                            ) = ledger.account_code
                        ) desc
            limit 1
          ) as account on true
          where ledger.entry_date >= $1::date
            and ledger.entry_date < $2::date
                        and (
                            coalesce(ledger.account_code, '') like '6-%'
                            or coalesce(ledger.account_code, '') = '5-51099'
                            or (
                                nullif(btrim(ledger.account_code), '') is null
                                and coalesce(account.account_code, '') like '6-%'
                            )
                        )
            and ledger.source_type is distinct from 'expense'
                        -- Aset transit/penampungan (mis. 1-10004 "Rek. Belanja") bukan
                        -- beban operasional; jangan sampai terbaca ke Laba Rugi.
                        and coalesce(ledger.account_code, '') not like '1-%'
                        and not exists (
                            select 1
                            from public.expenses as expense_mirror
                            where coalesce(ledger.reference_number, '') = 'EXP-' || left(expense_mirror.id::text, 8)
                        )
            and lower(ledger.account_name) not like '%beban pokok%'
            and lower(ledger.account_name) not like '%hpp%'
            and lower(ledger.account_name) not like '%tissu%'
            and lower(ledger.account_name) not like '%bumbu%'
            and lower(ledger.account_name) not like '%persediaan bahan%'
            and lower(ledger.account_name) not like '%persediaan barang%'
                    group by ledger.account_code, ledger.account_name, account_category,
                                     account.account_code, account.account_category

          union all

          select
                        coalesce(
                            account.account_code,
                            category.account_code,
                            case
                                when coalesce(category.account_code, '') like '8-%' then category.account_code
                                when coalesce(category.account_code, '') like '5-%' then '5-51099'
                                else '6-9999'
                            end
                        ) as account_code,
            coalesce(
              nullif(btrim(account.account_name), ''),
              nullif(btrim(category.category_name), ''),
              nullif(btrim(expense.category), '')
            ) as account_name,
            coalesce(
              nullif(btrim(account.account_category), ''),
              case
                                when coalesce(account.account_code, category.account_code, '') like '8-%'
                                    then 'Bahan Penunjang'
                when coalesce(account.account_code, category.account_code, '') like '5-%'
                  then 'Beban Pokok Pendapatan'
                else 'Beban Operasional'
              end
            ) as account_category,
            case
                            when coalesce(category.account_code, '') like '8-%'
                                or coalesce(account.account_code, '') like '8-%'
                                then 'cost_of_goods_sold'
                            when coalesce(category.account_code, '') like '5-%'
                or lower(coalesce(account.account_name, category.category_name, expense.category, ''))
                   like '%beban pokok%'
                or lower(coalesce(account.account_name, category.category_name, expense.category, ''))
                   like '%hpp%'
                or lower(coalesce(account.account_name, category.category_name, expense.category, ''))
                   like '%tissu%'
                or lower(coalesce(account.account_name, category.category_name, expense.category, ''))
                   like '%bumbu%'
                or lower(coalesce(account.account_name, category.category_name, expense.category, ''))
                   like '%persediaan bahan%'
                or lower(coalesce(account.account_name, category.category_name, expense.category, ''))
                   like '%persediaan barang%'
                then 'cost_of_goods_sold'
              else 'operating_expense'
            end as account_type,
            sum(expense.amount)::numeric as balance
          from public.expenses as expense
          left join lateral (
            select
              nullif(btrim(expense_category.name), '') as category_name,
              nullif(btrim(expense_category.account_code), '') as account_code
            from public.expense_categories as expense_category
            where coalesce(
                    to_jsonb(expense_category)->>'id',
                    to_jsonb(expense_category)->>'_id'
                  ) = to_jsonb(expense)->>'category_id'
               or lower(btrim(expense_category.name)) = lower(btrim(expense.category))
            order by (
              coalesce(
                to_jsonb(expense_category)->>'id',
                to_jsonb(expense_category)->>'_id'
              ) = to_jsonb(expense)->>'category_id'
            ) desc
            limit 1
          ) as category on true
          left join lateral (
            select coalesce(
                     nullif(btrim(to_jsonb(chart_account)->>'account_name'), ''),
                     nullif(btrim(to_jsonb(chart_account)->>'nama_akun'), '')
                   ) as account_name,
                   coalesce(
                     nullif(btrim(to_jsonb(chart_account)->>'account_code'), ''),
                     nullif(btrim(to_jsonb(chart_account)->>'kode_akun'), ''),
                     nullif(btrim(to_jsonb(chart_account)->>'code'), ''),
                     nullif(btrim(to_jsonb(chart_account)->>'kode'), '')
                   ) as account_code,
                   coalesce(
                     nullif(btrim(to_jsonb(chart_account)->>'account_category'), ''),
                     nullif(btrim(to_jsonb(chart_account)->>'kategori_akun'), ''),
                     nullif(btrim(to_jsonb(chart_account)->>'category'), '')
                   ) as account_category
            from public.chart_of_accounts as chart_account
            where coalesce(
                    nullif(to_jsonb(chart_account)->>'account_code', ''),
                    nullif(to_jsonb(chart_account)->>'kode_akun', ''),
                    nullif(to_jsonb(chart_account)->>'code', ''),
                    nullif(to_jsonb(chart_account)->>'kode', '')
                  ) = category.account_code
            limit 1
          ) as account on true
                    where (expense.date at time zone 'Asia/Makassar')::date >= $1::date
                        and (expense.date at time zone 'Asia/Makassar')::date < $2::date
            and expense.amount > 0
                        -- Aset transit/penampungan (mis. 1-10004 "Rek. Belanja")
                        -- bukan beban operasional; jangan muncul di Laba Rugi.
                        and coalesce(nullif(btrim(account.account_code), ''), nullif(btrim(category.account_code), ''), '') not like '1-%'
          group by 1, 2, 3, 4
        )
        select
          account_code,
          account_name,
          account_category,
          max(account_type) as account_type,
          sum(balance) as balance
        from report_rows
                -- Jaring pengaman terakhir: akun aset transit/penampungan (prefix 1-,
                -- mis. 1-10004 "Rek. Belanja") tidak boleh masuk ke baris Laba Rugi.
                where coalesce(account_code, '') not like '1-%'
        group by account_code, account_name, account_category
        order by account_type, account_code, account_name
        """,
        start_date,
        end_date,
    )
    discount_row = await pool.fetchrow(
        """
        select coalesce(
          sum(
            coalesce("promoDiscount", 0)::numeric
            + coalesce("pointsDiscount", 0)::numeric
          ),
          0
        ) as sales_discount
        from public.transactions
        where (date at time zone 'Asia/Makassar')::date >= $1::date
            and (date at time zone 'Asia/Makassar')::date < $2::date
            -- Transaksi void dilewati: pendapatan + diskonnya sudah dibalik oleh
            -- entri jurnal pembalik (reverse_checkout_journal_entries) sehingga
            -- tidak boleh dihitung ganda. coalesce() menjaga perilaku lama bila
            -- kolom `status` (migrate_transaction_void_columns.sql) belum ada.
            and coalesce(status, 'paid') <> 'void'
            -- Diskon yang SUDAH punya jurnal (DEBIT "Diskon Penjualan")
            -- tidak dihitung lagi di sini karena sudah masuk lewat buku
            -- besar; sisanya (transaksi pra-backfill) tetap dibaca dari
            -- nilai transaksi supaya angka laporan tidak hilang.
            and not exists (
                select 1
                from public.general_ledger as ledger
                where ledger.source_type = 'transaction'
                    and ledger.source_id = transactions.id
                    and ledger.account_code = '4-40100'
            )
        """,
        start_date,
        end_date,
    )
    ledger_discount_row = await pool.fetchrow(
        """
        select coalesce(
          sum(
            coalesce(nullif(ledger.debit_amount, 0), ledger.debit, 0)
            - coalesce(nullif(ledger.credit_amount, 0), ledger.credit, 0)
          ),
          0
        ) as ledger_discount
        from public.general_ledger as ledger
        where ledger.account_code = '4-40100'
            and ledger.transaction_date >= $1::date
            and ledger.transaction_date < $2::date
        """,
        start_date,
        end_date,
    )
    hpp_row = await pool.fetchrow(
        """
        with sold_items as (
          select
            nullif(item.value ->> 'productId', '') as product_id,
            nullif(item.value ->> 'variantId', '')::bigint as variant_id,
                        coalesce(nullif(item.value ->> 'qty', '')::numeric, 0) as qty,
                        coalesce(nullif(item.value ->> 'hpp', '')::numeric, 0) as snapshot_hpp
          from public.transactions as trx
          cross join lateral jsonb_array_elements(
            coalesce(trx.items_json, '[]'::jsonb)
          ) as item(value)
                    where (trx.date at time zone 'Asia/Makassar')::date >= $1::date
                        and (trx.date at time zone 'Asia/Makassar')::date < $2::date
                                                -- Transaksi void dilewati dari sumber HPP (snapshot hpp x qty).
                                                and coalesce(trx.status, 'paid') <> 'void'
        ),
        variant_costs as (
          select
            ingredient.variant_id,
            sum(ingredient.qty_needed * inventory.cost_per_unit) as variant_hpp
          from public.variant_ingredients as ingredient
          join public.inventory as inventory
            on inventory.id = ingredient.inventory_id
          group by ingredient.variant_id
        )
        select
          coalesce(
            sum(
                            -- HPP per baris penjualan diambil dari snapshot HPP yang sudah
                            -- dibekukan saat transaksi terjadi (items_json.hpp). Bila snapshot
                            -- belum ada, pakai HPP master: varian bila ada, jika tidak HPP
                            -- produk. Kedua sumber TIDAK dijumlahkan agar tidak dobel.
                            coalesce(
                                nullif(sold.snapshot_hpp, 0),
                                case
                                    when sold.variant_id is null then coalesce(product.hpp, 0)
                                    else coalesce(variant.variant_hpp, product.hpp, 0)
                                end
                            ) * sold.qty
            ),
            0
          ) as hpp,
          count(*) filter (where product.id is null) as missing_products
        from sold_items as sold
        left join public.products as product
          on product.id = sold.product_id
        left join variant_costs as variant
          on variant.variant_id = sold.variant_id
        """,
        start_date,
        end_date,
    )
    account_type_aliases = {
        "revenue": "revenue",
        "cost_of_goods_sold": "cogs",
        "cogs": "cogs",
        "operating_expense": "expense",
        "expense": "expense",
    }
    report_rows = []
    hpp_detail_index: dict[Any, int] = {}
    hpp_detail_rows: list[dict[str, Any]] = []
    totals = {"revenue": Decimal("0"), "cogs": Decimal("0"), "expense": Decimal("0")}
    for row in rows:
        report_row = dict(row)
        account_type = account_type_aliases.get(str(report_row.get("account_type") or "").strip().lower())
        if account_type is None:
            raise ValueError(f"Tipe akun laporan laba-rugi tidak didukung: {report_row.get('account_type')!r}.")
        # Gerbang anti-HPP: akun bernama HPP/Beban Pokok Pendapatan tidak pernah
        # dihitung sebagai Pendapatan, apa pun label account_type dari view/DB
        # (mis. "Beban Pokok Pendapatan" 5-50000 yang memuat kata "pendapatan").
        # Ini mencegah nilai debit pecahan HPP mengurangi total Pendapatan.
        if account_type == "revenue" and is_hpp_account_name(report_row.get("account_name")):
            account_type = "cogs"
        try:
            balance = Decimal(str(report_row["balance"]))
        except (KeyError, TypeError, ValueError, InvalidOperation) as error:
            raise ValueError("Saldo akun laporan laba-rugi tidak valid.") from error
        if not balance.is_finite() or not isinstance(report_row.get("account_name"), str):
            raise ValueError("Akun atau saldo laporan laba-rugi tidak valid.")
        if account_type == "cogs":
            # HPP dihitung ulang dari transaksi penjualan untuk akun induk
            # 5-50000. Baris jurnal 5-50000 dari buku besar dilewati karena
            # sebagian transaksi tercatat ganda (nama akun "Beban HPP" dan
            # "Beban Pokok Pendapatan" untuk transaksi yang sama).
            is_hpp_detail = (
                is_hpp_detail_account_code(report_row.get("account_code"))
                or str(report_row.get("account_category") or "").strip().casefold()
                == ACCOUNT_HPP_DETAIL_CATEGORY.casefold()
            )
            if not is_hpp_detail:
                continue
            report_row["account_type"] = "cogs"
            report_row["balance"] = balance
            report_row["is_hpp_detail"] = True
            report_row["parent_account_code"] = ACCOUNT_HPP_ID
            # Satu baris per kode akun. Penggabungan HANYA dilakukan untuk kode
            # akun yang sama (mis. "Air Galon" dan "Beban HPP - Air Galon"),
            # tidak pernah antar akun berbeda.
            detail_key = str(report_row.get("account_code") or "").strip() or report_row.get("account_name")
            if detail_key in hpp_detail_index:
                existing = hpp_detail_rows[hpp_detail_index[detail_key]]
                existing["balance"] += balance
                candidate_name = str(report_row.get("account_name") or "").strip()
                current_name = str(existing.get("account_name") or "").strip()
                if candidate_name and len(candidate_name) < len(current_name):
                    existing["account_name"] = candidate_name
                continue
            hpp_detail_index[detail_key] = len(hpp_detail_rows)
            hpp_detail_rows.append(report_row)
            continue
        # Aset transit/penampungan (prefix 1-, mis. 1-10004 "Rek. Belanja")
        # TIDAK pernah menjadi Beban Operasional Laba Rugi, apa pun sumbernya.
        if account_type == "expense" and str(report_row.get("account_code") or "").strip().startswith("1-"):
            continue
        report_row["account_type"] = account_type
        report_row["balance"] = balance
        report_rows.append(report_row)
        totals[account_type] += balance

    try:
        missing_products = int(hpp_row["missing_products"] if hpp_row else 0)
        calculated_hpp = Decimal(str(hpp_row["hpp"] if hpp_row else 0))
    except (KeyError, TypeError, ValueError, InvalidOperation) as error:
        raise ValueError("Nilai HPP berdasarkan transaksi tidak valid.") from error
    if missing_products:
        raise ValueError(
            f"HPP tidak dapat dihitung karena {missing_products} baris penjualan merujuk ke produk yang tidak ditemukan."
        )
    if not calculated_hpp.is_finite() or calculated_hpp < 0:
        raise ValueError("Nilai HPP berdasarkan transaksi tidak valid.")
    # Setiap akun HPP tampil sebagai baris independen: satu baris untuk akun
    # induk 5-50000 (nilai HPP hasil perhitungan transaksi) dan satu baris untuk
    # setiap akun biaya penunjang seri 8-. Tidak ada akumulasi antar akun di
    # dalam baris; total HPP murni penjumlahan seluruh baris tersebut.
    hpp_rows = [
        {
            "account_name": "Beban Pokok Pendapatan",
            "account_code": ACCOUNT_HPP_ID,
            "account_category": "Beban Pokok Pendapatan",
            "account_type": "cogs",
            "balance": calculated_hpp,
            # Penanda urutan tampil (pos induk selalu di atas rincian).
            "is_hpp_parent": True,
        }
    ]
    hpp_rows.extend(
        sorted(hpp_detail_rows, key=lambda detail: str(detail.get("account_code") or "")),
    )
    totals["cogs"] = sum((row["balance"] for row in hpp_rows), Decimal("0"))
    report_rows.extend(hpp_rows)

    try:
        legacy_discount = Decimal(str(discount_row["sales_discount"] if discount_row else 0))
        ledger_discount = Decimal(str(
            ledger_discount_row["ledger_discount"] if ledger_discount_row else 0
        ))
    except (KeyError, TypeError, ValueError, InvalidOperation) as error:
        raise ValueError("Nilai potongan penjualan tidak valid.") from error
    if not legacy_discount.is_finite() or legacy_discount < 0:
        raise ValueError("Nilai potongan penjualan tidak valid.")
    if not ledger_discount.is_finite() or ledger_discount < 0:
        raise ValueError("Nilai potongan penjualan buku besar tidak valid.")
    # Total potongan penjualan = bagian transaksi lama yang BELUM dijurnal
    # (``legacy_discount``) + bagian yang sudah punya jurnal DEBIT 4-40100
    # (``ledger_discount``). Keduanya saling eksklusif karena query transaksi
    # menyaring transaksi yang sudah punya baris 4-40100.
    sales_discount = legacy_discount + ledger_discount
    # Pendapatan dilaporkan BRUTO. Baris jurnal 4-40000 sudah bruto untuk
    # transaksi pascabackfill, sedangkan transaksi lama masih neto (diskon belum
    # pernah dinaikkan), sehingga HANYA bagian lama yang perlu dinaikkan sebesar
    # diskonnya. Bagian pascabackfill sudah bruto di buku besar sehingga tidak
    # boleh dinaikkan lagi (menghindari pendapatan ganda).
    totals["revenue"] += legacy_discount

    if sales_discount:
        revenue_end = next(
            (index for index, row in enumerate(report_rows) if row["account_type"] != "revenue"),
            len(report_rows),
        )
        report_rows.insert(revenue_end, {
            "account_name": "Potongan Penjualan",
            "account_code": None,
            "account_category": "Pendapatan",
            "account_type": "revenue",
            "balance": -sales_discount,
        })

    return {
        "rows": report_rows,
        "summary": {
            "revenue": totals["revenue"],
            "sales_discount": sales_discount,
            "hpp": totals["cogs"],
            "expenses": totals["expense"],
            "net_profit": totals["revenue"] - sales_discount - totals["cogs"] - totals["expense"],
        },
    }


def normalize_payment_method(payment_method: str) -> str:
    if not isinstance(payment_method, str):
        raise ValueError("Metode pembayaran tidak valid.")

    methods = {
        "cash": "Cash",
        "tunai": "Cash",
        "qris": "QRIS",
        "debit": "Debit",
        "card": "Card",
        "credit": "Card",
        "credit card": "Card",
    }
    method = methods.get(payment_method.strip().casefold())
    if method is None:
        raise ValueError(f"Metode pembayaran tidak didukung: {payment_method!r}.")
    return method


def get_account_by_payment_method(payment_method: str) -> str:
    method = normalize_payment_method(payment_method)
    return "1-10001" if method == "Cash" else "1-10002"


def _required_journal_id(payload: Any, *keys: str, label: str) -> str:
    if not isinstance(payload, dict):
        raise ValueError(f"Data {label} tidak valid.")
    value = next((payload.get(key) for key in keys if payload.get(key) is not None), None)
    if value is None or not str(value).strip():
        raise ValueError(f"ID {label} wajib diisi.")
    return str(value)


def _positive_journal_amount(value: Any, label: str) -> Decimal:
    if value is None or isinstance(value, bool):
        raise ValueError(f"Nominal {label} harus lebih besar dari 0.")
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as error:
        raise ValueError(f"Nominal {label} harus berupa angka yang valid.") from error
    if not math.isfinite(amount) or amount <= 0:
        raise ValueError(f"Nominal {label} harus lebih besar dari 0.")
    return amount


async def post_stok_pembelian(connection: Any, purchase_data: Any) -> None:
    if not isinstance(purchase_data, dict):
        raise ValueError("Data pembelian tidak valid.")
    purchase_id = _required_journal_id(
        purchase_data,
        "purchase_id",
        "id",
        label="pembelian",
    )
    amount = _positive_journal_amount(
        purchase_data.get("total_harga"),
        "pembelian",
    )
    supplier_id = purchase_data.get("supplier_id")
    description = f"Pembelian Stok Kredit | Purchase: {purchase_id}"
    if supplier_id is not None:
        description += f" | Supplier: {str(supplier_id)}"
    group_id = str(uuid4())
    description += f" | Group_ID: {group_id}"
    await connection.executemany(
        """
        insert into public.jurnal_transaksi
          (kode_akun, debit, kredit, keterangan)
        values ($1, $2, $3, $4)
        """,
        [
            ("1-10003", amount, Decimal("0"), description),
            ("2-20001", Decimal("0"), amount, description),
        ],
    )


async def post_hpp_checkout(connection: Any, checkout_data: Any) -> None:
    if not isinstance(checkout_data, dict):
        raise ValueError("Data transaksi tidak valid.")
    transaction_id = _required_journal_id(
        checkout_data,
        "transaction_id",
        "id",
        label="transaksi",
    )
    amount = _positive_journal_amount(
        checkout_data.get("total_hpp"),
        "HPP",
    )
    group_id = str(uuid4())
    description = f"HPP Checkout | Transaction: {transaction_id} | Group: {group_id}"
    await connection.executemany(
        """
        insert into public.jurnal_transaksi
          (kode_akun, debit, kredit, keterangan)
        values ($1, $2, $3, $4)
        """,
        [
            ("5-50000", amount, Decimal("0"), description),
            ("1-10003", Decimal("0"), amount, description),
        ],
    )


async def post_checkout_journal_entries(
    connection: Any,
    payload: Any,
) -> None:
    if not isinstance(payload, dict):
        raise ValueError("Payload jurnal checkout tidak valid.")

    transaction_id = (
        payload.get("transaction_id")
        or payload.get("id")
        or payload.get("no_invoice")
    )
    if transaction_id is None or not str(transaction_id).strip():
        raise ValueError("ID transaksi wajib diisi untuk membuat jurnal checkout.")

    provided_entries = payload.get("journal_entries")
    if provided_entries is not None:
        try:
            journal_entries = [
                (str(transaction_id), str(code), str(position).upper(), float(amount))
                for code, position, amount in provided_entries
            ]
        except (TypeError, ValueError) as error:
            raise ValueError("Baris jurnal checkout tidak valid.") from error
        if not journal_entries:
            raise ValueError("Baris jurnal checkout tidak boleh kosong.")
        await connection.executemany(
            """
            insert into public.jurnal_entries
              (transaction_id, account_code, position, amount)
            values ($1, $2, $3, $4)
            """,
            journal_entries,
        )
        return

    payment_method = (
        payload.get("payment_method")
        or payload.get("method")
        or payload.get("metode_pembayaran")
        or ""
    )
    payment_method = str(payment_method).strip().lower()
    cash_account_code = "1-10001" if payment_method in {"tunai", "cash"} else "1-10002"

    total = payload.get("total")
    if total is None:
        total = payload.get("amount", payload.get("nominal"))
    if total is None:
        raise ValueError("Total transaksi wajib diisi untuk membuat jurnal checkout.")

    try:
        if isinstance(total, str):
            if total.strip().startswith("-"):
                raise ValueError("Nominal negatif tidak valid.")
            cleaned_total = re.sub(r"[^\d.]", "", total)
            if not cleaned_total:
                raise ValueError("Nominal kosong setelah sanitasi.")

            if "," in total:
                integer_part, decimal_part = total.rsplit(",", 1)
                decimal_digits = re.sub(r"\D", "", decimal_part)
                integer_digits = re.sub(r"\D", "", integer_part)
                if len(decimal_digits) in (1, 2):
                    cleaned_total = f"{integer_digits}.{decimal_digits}"
                else:
                    cleaned_total = re.sub(r"\.", "", cleaned_total)
            elif cleaned_total.count(".") > 1:
                cleaned_total = cleaned_total.replace(".", "")
            elif "." in cleaned_total:
                integer_part, decimal_part = cleaned_total.rsplit(".", 1)
                if len(decimal_part) == 3 and integer_part:
                    cleaned_total = cleaned_total.replace(".", "")

            amount = float(cleaned_total)
        else:
            amount = float(total)
    except (InvalidOperation, TypeError, ValueError, OverflowError) as error:
        raise ValueError("Total transaksi bukan nilai nominal yang valid.") from error

    if not amount > 0 or amount == float("inf"):
        raise ValueError("Total transaksi harus berupa nilai positif yang valid.")

    journal_entries = [
        (str(transaction_id), cash_account_code, str("DEBIT"), amount),
        (str(transaction_id), "4-40000", str("KREDIT"), amount),
    ]
    await connection.executemany(
        """
        insert into public.jurnal_entries
          (transaction_id, account_code, position, amount)
        values ($1, $2, $3, $4)
        """,
        journal_entries,
    )


async def reverse_checkout_journal_entries(
    connection: Any,
    transaction_id: str,
    total_hpp: Any = None,
    created_by: Any = None,
    reason: Optional[str] = None,
) -> None:
    """Membalik jurnal transaksi checkout yang sudah diposting.

    Baris asal di ``public.jurnal_entries`` dibalik posisinya (DEBIT <-> KREDIT)
    dan disimpan kembali dengan ``transaction_id`` yang sama. Jurnal otoritatif
    di ``public.general_ledger`` ikut dibalik (DEBIT <-> KREDIT) dan ditandai
    ``source_type = 'void'`` + ``reference_number = 'VOID-<transaction_id>'``
    agar saldo Kas/Bank, Pendapatan, Persediaan, dan Beban HPP pada buku besar
    kembali seimbang setelah void. Jika ``total_hpp`` bernilai lebih dari 0,
    pasangan jurnal HPP pembalik juga dicatat ke ``public.jurnal_transaksi``.
    Bila tidak ada baris asal, fungsi ini tidak melakukan apa pun (tanpa error).
    """
    transaction_id = _required_journal_id(
        {"transaction_id": transaction_id},
        "transaction_id",
        label="transaksi",
    )

    rows = await connection.fetch(
        """
        select account_code, position, amount
        from public.jurnal_entries
        where transaction_id = $1
        """,
        transaction_id,
    )
    if rows:
        reversal_entries = []
        for row in rows:
            position = str(row["position"]).strip().upper()
            reversed_position = "KREDIT" if position == "DEBIT" else "DEBIT"
            reversal_entries.append(
                (
                    transaction_id,
                    str(row["account_code"]),
                    reversed_position,
                    row["amount"],
                )
            )
        await connection.executemany(
            """
            insert into public.jurnal_entries
              (transaction_id, account_code, position, amount)
            values ($1, $2, $3, $4)
            """,
            reversal_entries,
        )

    # --- Pembalikan otoritatif di public.general_ledger (idempoten) ---
    void_reference = f"VOID-{transaction_id}"
    existing_void = await connection.fetchval(
        """
        select 1
        from public.general_ledger
        where reference_number = $1
           or (source_type = 'void' and source_id = $2)
        limit 1
        """,
        void_reference,
        transaction_id,
    )
    if existing_void is None:
        gl_rows = await connection.fetch(
            """
            select transaction_date, entry_date, account_name, account_type,
                   account_code, account_id, debit, credit
            from public.general_ledger
            where source_type = 'transaction' and source_id = $1
            """,
            transaction_id,
        )
        if not gl_rows:
            gl_rows = await connection.fetch(
                """
                select transaction_date, entry_date, account_name, account_type,
                       account_code, account_id, debit, credit
                from public.general_ledger
                where reference_number = $1
                """,
                transaction_id,
            )
        if gl_rows:
            void_entry_id = uuid4()
            void_description = f"VOID Penjualan {transaction_id}"
            if reason and str(reason).strip():
                void_description += f" | Alasan: {str(reason).strip()}"
            reversal_rows = []
            for row in gl_rows:
                reversal_rows.append((
                    void_entry_id,
                    row["transaction_date"],
                    row["entry_date"],
                    void_description,
                    row["account_name"],
                    row["account_type"],
                    row["account_code"],
                    row["account_id"],
                    _money(row["credit"]),
                    _money(row["debit"]),
                    created_by,
                    "void",
                    transaction_id,
                    void_reference,
                ))
            await connection.executemany(
                """
                insert into public.general_ledger
                  (entry_id, transaction_date, entry_date, description, account_name, account_type,
                   account_code, account_id, debit, credit, debit_amount, credit_amount,
                   created_by, source_type, source_id, reference_number)
                values ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $9, $10, $11, $12, $13, $14)
                """,
                reversal_rows,
            )

    if total_hpp is not None:
        try:
            hpp_candidate = Decimal(str(total_hpp))
        except (InvalidOperation, TypeError, ValueError):
            hpp_candidate = None
        if hpp_candidate is not None and math.isfinite(hpp_candidate) and hpp_candidate > 0:
            hpp_amount = _positive_journal_amount(total_hpp, "HPP")
            group_id = str(uuid4())
            description = (
                f"VOID HPP Checkout | Transaction: {transaction_id}"
                f" | Group: {group_id}"
            )
            await connection.executemany(
                """
                insert into public.jurnal_transaksi
                  (kode_akun, debit, kredit, keterangan)
                values ($1, $2, $3, $4)
                """,
                [
                    ("1-10003", hpp_amount, Decimal("0"), description),
                    ("5-50000", Decimal("0"), hpp_amount, description),
                ],
            )


def _transaction_amounts(total: Any, admin_fee: Any) -> tuple[Decimal, Decimal]:
    try:
        amount = _money(total)
        fee = _money(admin_fee)
    except (InvalidOperation, TypeError, ValueError) as error:
        raise ValueError("Total transaksi atau biaya admin/MDR tidak valid.") from error
    if not amount.is_finite() or amount < 0:
        raise ValueError("Total transaksi harus berupa nilai positif yang valid.")
    if not fee.is_finite() or fee < 0 or fee > amount:
        raise ValueError("Biaya admin/MDR harus bernilai antara nol dan total transaksi.")
    return amount, fee


def _discount_amount(value: Any) -> Decimal:
    """Nilai diskon penjualan yang valid (nol atau positif).

    Dipakai oleh pembentuk jurnal checkout. Nilai tak valid ditolak sebagai
    ``ValueError`` supaya pemanggil mengembalikan HTTP 400, bukan 500.
    """
    try:
        amount = _money(value)
    except (InvalidOperation, TypeError, ValueError) as error:
        raise ValueError("Diskon penjualan bukan nilai nominal yang valid.") from error
    if not amount.is_finite() or amount < 0:
        raise ValueError("Diskon penjualan harus bernilai nol atau positif.")
    return amount


def transaction_lines(
    total: float,
    method: str,
    items: list[dict],
    admin_fee: Any = 0,
) -> list[JournalLine]:
    amount, fee = _transaction_amounts(total, admin_fee)
    payment_account_code = get_account_by_payment_method(method)
    lines: list[JournalLine] = []
    if amount > 0:
        settlement_amount = amount - fee
        if settlement_amount > 0:
            payment_account_name = cash_account_name(payment_account_code)
            lines.append((payment_account_name, "asset", settlement_amount, Decimal("0")))
        if fee > 0:
            lines.append(("Beban MDR", "expense", fee, Decimal("0")))
        lines.append(("Pendapatan", "revenue", Decimal("0"), amount))

    cost_of_goods = _money(sum(
        Decimal(str(item.get("hpp", 0) or 0)) * Decimal(str(item.get("qty", 0) or 0))
        for item in items
    ))
    if cost_of_goods > 0:
        lines.extend([
            ("Beban HPP", "expense", cost_of_goods, Decimal("0")),
            ("Persediaan bahan baku", "asset", Decimal("0"), cost_of_goods),
        ])
    return lines


def transaction_account_codes(
    total: float,
    method: str,
    items: list[dict],
    admin_fee: Any = 0,
) -> list[Optional[str]]:
    amount, fee = _transaction_amounts(total, admin_fee)
    payment_account_code = get_account_by_payment_method(method)
    account_codes: list[Optional[str]] = []
    if amount > 0:
        if amount - fee > 0:
            account_codes.append(payment_account_code)
        if fee > 0:
            account_codes.append("6-60203")
        account_codes.append("4-40000")
    if _money(sum(
        Decimal(str(item.get("hpp", 0) or 0)) * Decimal(str(item.get("qty", 0) or 0))
        for item in items
    )) > 0:
        account_codes.extend(["5-50000", "1-10003"])
    return account_codes


def normalize_checkout_payments(
    total: Any,
    payments: Any,
    method: str,
) -> list[dict]:
    """Normalisasi pembayaran kasir menjadi daftar kaki pembayaran yang valid.

    Mendukung pembayaran tunggal (kompatibilitas mundur: hanya ``method``) maupun
    pembayaran terbagi (``payments`` = daftar metode + nominal). Semua kaki
    pembayaran wajib berjumlah ``total`` agar jurnal tidak selisih.
    """
    try:
        total_amount = _money(total)
    except (InvalidOperation, TypeError, ValueError) as error:
        raise ValueError("Total transaksi tidak valid.") from error
    if not total_amount.is_finite() or total_amount < 0:
        raise ValueError("Total transaksi tidak valid.")
    total_integer = int(total_amount.to_integral_value(rounding=ROUND_HALF_UP))

    legs: list[dict] = []
    if payments:
        if not isinstance(payments, (list, tuple)):
            raise ValueError("Data pembayaran tidak valid.")
        for payment in payments:
            if not isinstance(payment, dict):
                raise ValueError("Data pembayaran tidak valid.")
            raw_method = payment.get("method") or payment.get("payment_method") or payment.get("metode")
            try:
                payment_method = normalize_payment_method(raw_method or "")
            except ValueError as error:
                raise ValueError(str(error)) from error
            try:
                amount = _money(payment.get("amount", payment.get("nominal")))
            except (InvalidOperation, TypeError, ValueError) as error:
                raise ValueError("Nominal pembayaran tidak valid.") from error
            if not amount.is_finite() or amount <= 0:
                raise ValueError("Nominal tiap metode pembayaran harus lebih besar dari 0.")
            legs.append({
                "method": payment_method,
                "amount": int(amount.to_integral_value(rounding=ROUND_HALF_UP)),
            })
    elif total_amount > 0:
        try:
            legs.append({
                "method": normalize_payment_method(method),
                "amount": total_integer,
            })
        except ValueError as error:
            raise ValueError(str(error)) from error

    leg_total = sum(leg["amount"] for leg in legs)
    if total_amount > 0 and leg_total != total_integer:
        raise ValueError("Total pembayaran harus pas dengan total tagihan.")

    legs.sort(key=lambda leg: (leg["method"] != "Cash", -leg["amount"]))
    return legs


def checkout_cash_amounts(
    payments: Sequence[dict],
    total: Any,
    cash_given: Any = None,
) -> tuple[int, int]:
    """Hitung ``cashGiven`` (uang diserahkan) dan ``change`` (kembalian).

    Menjaga kompatibilitas mundur: pembayaran non-tunai tunggal menyimpan
    ``cashGiven = total`` dan ``change = 0`` seperti perilaku lama.
    """
    try:
        total_integer = int(_money(total).to_integral_value(rounding=ROUND_HALF_UP))
    except (InvalidOperation, TypeError, ValueError) as error:
        raise ValueError("Total transaksi tidak valid.") from error
    try:
        requested = int(_money(cash_given)) if cash_given not in (None, "") else 0
    except (InvalidOperation, TypeError, ValueError):
        requested = 0
    cash_portion = sum(leg.get("amount", 0) for leg in payments if leg.get("method") == "Cash")
    if cash_portion <= 0:
        return total_integer, 0
    tendered = max(requested, cash_portion)
    return tendered, tendered - cash_portion


def _payment_leg_lines(payments: Sequence[dict]) -> list[tuple[str, Decimal]]:
    aggregated: dict[str, Decimal] = {}
    for leg in payments:
        amount = _money(leg.get("amount", 0))
        if amount <= 0:
            continue
        account_code = get_account_by_payment_method(leg.get("method", ""))
        aggregated[account_code] = aggregated.get(account_code, Decimal("0")) + amount
    return [
        (account_code, amount)
        for account_code, amount in aggregated.items()
        if amount > 0
    ]


def payment_journal_lines(payments: Sequence[dict]) -> list[JournalLine]:
    """Baris jurnal pendapatan dari multi-pembayaran (satu debit per akun kas/bank)."""
    lines: list[JournalLine] = []
    for account_code, amount in _payment_leg_lines(payments):
        account_name = cash_account_name(account_code)
        lines.append((account_name, "asset", amount, Decimal("0")))
    return lines


def payment_account_codes(payments: Sequence[dict]) -> list[Optional[str]]:
    return [account_code for account_code, _amount in _payment_leg_lines(payments)]


def checkout_journal_lines(
    total: float,
    method: str,
    items: list[dict],
    payments: Optional[Sequence[dict]] = None,
    discount: Any = 0,
) -> list[JournalLine]:
    """Baris jurnal checkout lengkap (pendapatan multi-metode + HPP).

    Dipakai oleh ``general_ledger`` (via ``post_finance_source``) sekaligus
    ``jurnal_entries`` agar kedua catatan selalu identik.

    ``discount`` adalah total diskon penjualan (promo + tukar poin). Bila ada,
    ditambahkan pasangan eksplisit DEBIT ``4-40100`` (Diskon Penjualan) dan
    KREDIT ``4-40000`` (Pendapatan) sebesar nilai diskon. Nilai ``total`` yang
    diterima sudah bersih setelah diskon, sehingga pasangan ini membuat
    pendapatan bruto (``4-40000``) dan potongan penjualan (``4-40100``)
    tercatat terpisah tanpa mengubah total debit/kredit jurnal.

    Gerbang nilai dipisah: kaki pembayaran (kas/bank) hanya dibuat saat
    ``amount > 0``, sedangkan kaki pendapatan + diskon dibuat saat
    ``amount > 0`` ATAU ``discount > 0``. Dengan begitu transaksi diskon penuh
    (``total == 0``, mis. promo komplimen ``COMP``) tetap mencatat
    DEBIT ``4-40100`` dan KREDIT ``4-40000`` secara seimbang tanpa baris
    kas/bank.
    """
    payment_lines = payment_journal_lines(payments or [])
    if not payment_lines:
        payment_lines = [
            line
            for line in transaction_lines(total, method, [])
            if line[1] == "asset" and line[2] > 0 and line[3] == 0
        ]
    amount, _fee = _transaction_amounts(total, 0)
    discount_amount = _discount_amount(discount)
    lines: list[JournalLine] = []
    if amount > 0:
        lines.extend(payment_lines)
    # Kaki pendapatan + diskon: saat total == 0 namun ada diskon (mis. promo
    # komplimen 100%), pasangan kontra pendapatan tetap dicatat agar seimbang
    # dan tidak menyentuh kas/bank.
    if amount > 0 or discount_amount > 0:
        # Pendapatan bruto = penerimaan bersih + diskon yang mengurangi tagihan.
        lines.append(("Pendapatan", "revenue", Decimal("0"), amount + discount_amount))
        if discount_amount > 0:
            lines.append((ACCOUNT_DISKON_PENJUALAN_NAME, "revenue", discount_amount, Decimal("0")))
    cost_of_goods = _money(sum(
        Decimal(str(item.get("hpp", 0) or 0)) * Decimal(str(item.get("qty", 0) or 0))
        for item in items
    ))
    if cost_of_goods > 0:
        lines.append(("Beban HPP", "expense", cost_of_goods, Decimal("0")))
        lines.append(("Persediaan bahan baku", "asset", Decimal("0"), cost_of_goods))
    return lines


def checkout_journal_account_codes(
    total: float,
    method: str,
    items: list[dict],
    payments: Optional[Sequence[dict]] = None,
    discount: Any = 0,
) -> list[Optional[str]]:
    payment_codes = payment_account_codes(payments or [])
    if not payment_codes:
        fallback_codes = transaction_account_codes(total, method, [])
        payment_codes = [fallback_codes[0]] if fallback_codes[:1] in (["1-10001"], ["1-10002"]) else []
    amount, _fee = _transaction_amounts(total, 0)
    discount_amount = _discount_amount(discount)
    codes: list[Optional[str]] = []
    if amount > 0:
        codes.extend(payment_codes)
    # Kode akun pendapatan + diskon mengikuti aturan yang sama dengan
    # `checkout_journal_lines` agar baris ledger tidak pernah berkode NULL.
    if amount > 0 or discount_amount > 0:
        codes.append(ACCOUNT_PENDAPATAN_ID)
        if discount_amount > 0:
            codes.append(ACCOUNT_DISKON_PENJUALAN_ID)
    if _money(sum(
        Decimal(str(item.get("hpp", 0) or 0)) * Decimal(str(item.get("qty", 0) or 0))
        for item in items
    )) > 0:
        codes.extend(["5-50000", "1-10003"])
    return codes


def primary_checkout_method(payments: Sequence[dict], fallback: str) -> str:
    """Metode dominan untuk kolom ``transactions.method`` (legacy/laporan)."""
    if not payments:
        return fallback
    cash_only = all(leg.get("method") == "Cash" for leg in payments)
    if cash_only:
        return "Cash"
    non_cash = [leg for leg in payments if leg.get("method") != "Cash"]
    dominant = max(non_cash or payments, key=lambda leg: leg.get("amount", 0))
    return dominant.get("method") or fallback


_CHECKOUT_FALLBACK_CODES = {
    "Kas Tunai": "1-10001",
    "Kas Bank / QRIS": "1-10002",
    "Bank": "1-10002",
    "Pendapatan": "4-40000",
    ACCOUNT_DISKON_PENJUALAN_NAME: ACCOUNT_DISKON_PENJUALAN_ID,
    "Beban HPP": "5-50000",
    "Persediaan bahan baku": "1-10003",
}


def legacy_checkout_journal_entries(
    lines: Sequence[JournalLine],
    account_codes: Optional[Sequence[Optional[str]]] = None,
) -> list[tuple[str, str, float]]:
    """Konversi baris jurnal checkout menjadi pasangan debit/kredit ``jurnal_entries``."""
    entries: list[tuple[str, str, float]] = []
    for index, (account_name, _account_type, debit, credit) in enumerate(lines):
        code = None
        if account_codes is not None and index < len(account_codes):
            code = account_codes[index]
        code = code or _CHECKOUT_FALLBACK_CODES.get(account_name)
        if not code or debit == credit:
            continue
        entries.append((
            code,
            "DEBIT" if debit > credit else "KREDIT",
            float(debit if debit > credit else credit),
        ))
    return entries


def purchase_lines(total_cost: float) -> list[JournalLine]:
    amount = Decimal(int(round(total_cost)))
    if amount <= 0:
        return []
    return [
        ("Persediaan bahan baku", "asset", amount, Decimal("0")),
        (cash_account_name(ACCOUNT_KAS_TUNAI_ID), "asset", Decimal("0"), amount),
    ]


def purchase_journal_lines(
    total_cost: Any,
    payment_method: str,
    funding_account_code: Optional[str] = None,
) -> list[JournalLine]:
    amount = _money(total_cost)
    if amount <= 0:
        return []
    if payment_method == "credit":
        credit_account, credit_type = "Utang Usaha", "liability"
    else:
        credit_account = cash_account_name(funding_account_code)
        if not isinstance(credit_account, str) or not credit_account.strip():
            raise ValueError("Sumber dana pembelian tunai tidak valid.")
        credit_type = "asset"
    return [
        ("Persediaan Barang", "asset", amount, Decimal("0")),
        (credit_account, credit_type, Decimal("0"), amount),
    ]


def debt_payment_lines(amount: Any, funding_account_code: str) -> list[JournalLine]:
    value = _money(amount)
    funding_account = cash_account_name(funding_account_code)
    if value <= 0:
        return []
    if not isinstance(funding_account, str) or not funding_account.strip():
        raise ValueError("Sumber dana pelunasan tidak valid.")
    return [
        ("Utang Usaha", "liability", value, Decimal("0")),
        (funding_account, "asset", Decimal("0"), value),
    ]


async def post_purchase_journal(
    connection: Any,
    amount: Any,
    payment_method: str,
    funding_account_code: Optional[str],
    description: str,
) -> None:
    if payment_method == "credit":
        credit_code = "2-20001"
    else:
        if not isinstance(funding_account_code, str) or not funding_account_code.strip():
            raise ValueError("Sumber dana pembelian tunai tidak valid.")
        credit_code = funding_account_code
    value = _positive_journal_amount(amount, "pembelian").quantize(
        Decimal("0.01"),
        rounding=ROUND_HALF_UP,
    )
    if value <= 0:
        return
    group_id = str(uuid4())
    description = f"{description.strip()} | Group_ID: {group_id}"
    await connection.executemany(
        """
        insert into public.jurnal_transaksi
          (kode_akun, debit, kredit, keterangan)
        values ($1, $2, $3, $4)
        """,
        [
            ("1-10003", value, Decimal("0"), description),
            (credit_code, Decimal("0"), value, description),
        ],
    )


async def post_debt_payment_journal(
    connection: Any,
    amount: Any,
    funding_account_code: str,
    description: str,
) -> None:
    if not isinstance(funding_account_code, str) or not funding_account_code.strip():
        raise ValueError("Sumber dana pelunasan tidak valid.")
    value = _money(amount)
    if value <= 0:
        return
    await connection.executemany(
        """
        insert into public.jurnal_transaksi
          (kode_akun, debit, kredit, keterangan)
        values ($1, $2, $3, $4)
        """,
        [
            ("2-20001", value, Decimal("0"), description),
            (funding_account_code, Decimal("0"), value, description),
        ],
    )


def expense_lines(category: str, amount: float) -> list[JournalLine]:
    value = Decimal(int(round(amount)))
    if value <= 0:
        return []
    return [
        (category.strip(), "expense", value, Decimal("0")),
        (cash_account_name(ACCOUNT_KAS_TUNAI_ID), "asset", Decimal("0"), value),
    ]


ACCOUNT_BEBAN_OPERASIONAL_LAINNYA_ID = "6-9999"


async def resolve_expense_account_code(
    connection: Any,
    category: str,
    category_id: Any = None,
) -> str:
    """
    Menentukan kode akun beban untuk sebuah pengeluaran.

    Urutan pencarian: kategori berdasarkan id, kategori berdasarkan nama pada
    public.expense_categories, lalu peta fallback lokal. Bila semuanya gagal,
    pengeluaran dibukukan ke akun penampung 6-9999 agar laporan laba rugi tetap
    memuat bebannya dan kode akun tidak pernah NULL.
    """
    if category_id is not None:
        try:
            row = await connection.fetchrow(
                """
                select nullif(btrim(account_code), '') as account_code
                from public.expense_categories
                where id = $1
                """,
                category_id,
            )
        except (
            asyncpg.PostgresConnectionError,
            asyncpg.InterfaceError,
            ConnectionError,
            OSError,
            TimeoutError,
        ):
            row = None
        if row is not None:
            resolved = str(row["account_code"] or "").strip()
            if resolved:
                return resolved

    if isinstance(category, str) and category.strip():
        try:
            return await _cash_movement_account_code(connection, category)
        except ValueError:
            pass

    return ACCOUNT_BEBAN_OPERASIONAL_LAINNYA_ID


def expense_account_codes(
    amount: float,
    account_code: Optional[str] = None,
) -> list[Optional[str]]:
    """Kode akun pendamping expense_lines() agar baris ledger tidak berkode NULL."""
    if Decimal(int(round(amount))) <= 0:
        return []
    return [
        account_code or ACCOUNT_BEBAN_OPERASIONAL_LAINNYA_ID,
        ACCOUNT_KAS_TUNAI_ID,
    ]


async def post_cash_expense_journal(
    connection: Any,
    amount: Any,
    description: str,
    account_code: Optional[str] = None,
) -> None:
    """
    Mencatat pengeluaran tunai pada jurnal kasir (public.jurnal_transaksi).

    Jurnal ditulis BERPASANGAN: debit akun beban + kredit kas. Sebelumnya hanya
    sisi kredit kas yang ditulis sehingga jurnal tidak seimbang; selisih itulah
    yang dahulu "ditambal" trigger ke akun penampung 41999.
    """
    value = _money(amount)
    if value <= 0:
        return
    expense_code = account_code or ACCOUNT_BEBAN_OPERASIONAL_LAINNYA_ID
    keterangan = f"Pembayaran Tunai Kasir: {description}"
    await connection.executemany(
        """
        insert into public.jurnal_transaksi
          (kode_akun, debit, kredit, keterangan)
        values ($1, $2, $3, $4)
        """,
        [
            (expense_code, value, Decimal("0"), keterangan),
            (ACCOUNT_KAS_TUNAI_ID, Decimal("0"), value, keterangan),
        ],
    )


async def _cash_movement_account_code(connection: Any, category: str) -> str:
    normalized_category = " ".join(category.strip().casefold().split())
    escaped_category = (
        category.strip()
        .replace("!", "!!")
        .replace("%", "!%")
        .replace("_", "!_")
    )

    try:
        rows = await connection.fetch(
            """
            select nullif(btrim(account_code), '') as account_code
            from public.expense_categories
            where trim(name) ilike trim($1) escape '!'
            limit 2
            """,
            escaped_category,
        )
    except (
        asyncpg.PostgresConnectionError,
        asyncpg.InterfaceError,
        ConnectionError,
        OSError,
        TimeoutError,
    ):
        logger.exception(
            "Gagal membaca public.expense_categories untuk kategori kas keluar %r; "
            "mencoba pemetaan lokal.",
            normalized_category,
        )
    else:
        if len(rows) > 1:
            raise ValueError(
                f"Kategori kas keluar {category.strip()!r} memiliki lebih dari satu "
                "pemetaan di public.expense_categories."
            )
        if rows:
            account_code = rows[0]["account_code"]
            if not account_code:
                raise ValueError(
                    f"Kode akun kategori kas keluar {category.strip()!r} kosong."
                )
            return str(account_code).strip()

    account_code = KATEGORI_PENGELUARAN_FALLBACK.get(normalized_category)
    if account_code is None:
        raise ValueError(
            f"Kategori kas keluar belum dipetakan ke akun jurnal: {category!r}."
        )
    return account_code


async def post_cash_movement_journal(
    connection: Any,
    amount: Any,
    category: str,
    note: str,
) -> str:
    if not isinstance(category, str) or not category.strip():
        raise ValueError("Kategori kas keluar wajib diisi.")
    category = category.strip()
    debit_account_code = await _cash_movement_account_code(connection, category)

    value = _positive_journal_amount(amount, "kas keluar").quantize(
        Decimal("0.01"),
        rounding=ROUND_HALF_UP,
    )
    if value <= 0:
        raise ValueError("Nominal kas keluar harus lebih besar dari 0.01.")

    group_id = str(uuid4())
    description = " - ".join(part.strip() for part in (category, note) if part.strip())
    description = f"{description} | Group_ID: {group_id}"
    await connection.executemany(
        """
        insert into public.jurnal_transaksi
          (kode_akun, debit, kredit, keterangan)
        values ($1, $2, $3, $4)
        """,
        [
            (debit_account_code, value, Decimal("0.00"), description),
            (ACCOUNT_KAS_TUNAI_ID, Decimal("0.00"), value, description),
        ],
    )
    return group_id


async def post_purchase_payment_journal(
    connection: Any,
    amount: Any,
    account_code: str,
    description: str,
) -> None:
    await connection.execute(
        """
        insert into public.jurnal_transaksi
          (kode_akun, debit, kredit, keterangan)
        values ($1, 0, $2, $3)
        """,
        account_code,
        _money(amount),
        description,
    )


async def post_finance_source(
    connection: Any,
    source_type: str,
    source_id: str,
    entry_date: date,
    description: Optional[str],
    created_by: Optional[str],
    lines: Sequence[JournalLine],
    account_codes: Optional[Sequence[Optional[str]]] = None,
    reference_number: Optional[str] = None,
) -> Any:
    if not lines:
        return None

    source_type = str(source_type or "").strip()
    source_id = str(source_id or "").strip()
    if not source_type or not source_id:
        raise ValueError("source_type dan source_id wajib diisi untuk jurnal general ledger.")
    if account_codes is not None and len(account_codes) != len(lines):
        raise ValueError("Kode akun harus sesuai dengan jumlah baris jurnal.")

    entry_id = uuid4()
    try:
        normalized_lines: list[tuple[Optional[str], str, Decimal, Decimal]] = []
        total_debit = Decimal("0.00")
        total_credit = Decimal("0.00")
        for line in lines:
            try:
                account_name, account_type, raw_debit, raw_credit = line
                debit = Decimal(str(raw_debit)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                credit = Decimal(str(raw_credit)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            except (InvalidOperation, TypeError, ValueError) as error:
                raise ValueError("Nominal atau baris jurnal tidak valid.") from error
            if (
                not debit.is_finite()
                or not credit.is_finite()
                or debit < 0
                or credit < 0
                or (debit > 0) == (credit > 0)
            ):
                raise ValueError("Setiap baris jurnal harus memiliki tepat satu nominal debit/kredit positif.")
            if not isinstance(account_name, str) or not account_name.strip():
                raise ValueError("Nama akun general ledger wajib diisi.")
            if account_type not in {"asset", "liability", "equity", "revenue", "expense"}:
                raise ValueError(f"Tipe akun general ledger tidak valid: {account_type!r}.")
            code = account_codes[len(normalized_lines)] if account_codes is not None else None
            code = str(code).strip() if code is not None else None
            normalized_lines.append((code or None, account_name.strip(), debit, credit))
            total_debit += debit
            total_credit += credit

        difference = abs(total_debit - total_credit)
        if difference >= Decimal("0.01"):
            logger.error(
                "Menolak jurnal general_ledger tidak seimbang "
                "source_type=%s source_id=%s entry_id=%s debit=%s credit=%s selisih=%s",
                source_type, source_id, entry_id, total_debit, total_credit, difference,
            )
            raise ValueError(
                f"Jurnal tidak seimbang untuk source_type={source_type}, "
                f"source_id={source_id}, entry_id={entry_id}: "
                f"debit={total_debit}, credit={total_credit}."
            )

        description = description.strip() if isinstance(description, str) else ""
        if not description:
            label = "Transaksi Kasir POS" if source_type == "transaction" else source_type.replace("_", " ").capitalize()
            description = f"{label} - {source_id}"
        if reference_number is None:
            reference_number = source_id
        else:
            reference_number = reference_number.strip() or None

        requested_codes = sorted({code for code, _, _, _ in normalized_lines if code})
        requested_names = sorted({
            name.casefold() for _, name, _, _ in normalized_lines
        })

        async with connection.transaction():
            lock_key = f"{source_type}\x1f{source_id}"
            await connection.fetchval(
                "select pg_advisory_xact_lock(hashtextextended($1, 0))",
                lock_key,
            )
            existing_rows = await connection.fetch(
                """
                select
                  entry_id, account_code, account_name, account_type,
                  debit, credit, debit_amount, credit_amount
                from public.general_ledger
                where source_type = $1 and source_id = $2
                for update
                """,
                source_type,
                source_id,
            )
            if existing_rows:
                existing_ids = {row["entry_id"] for row in existing_rows}
                existing_debit = Decimal("0.00")
                existing_credit = Decimal("0.00")
                rows_valid = len(existing_ids) == 1 and None not in existing_ids
                existing_codes: set[str] = set()
                for row in existing_rows:
                    try:
                        debit = Decimal(str(row["debit"]))
                        credit = Decimal(str(row["credit"]))
                        debit_amount = Decimal(str(row["debit_amount"]))
                        credit_amount = Decimal(str(row["credit_amount"]))
                    except (KeyError, InvalidOperation, TypeError, ValueError):
                        rows_valid = False
                        break
                    rows_valid = rows_valid and (
                        bool(str(row.get("account_code") or "").strip())
                        and bool(str(row.get("account_name") or "").strip())
                        and row.get("account_type") in {"asset", "liability", "equity", "revenue", "expense"}
                        and debit == debit_amount
                        and credit == credit_amount
                        and debit >= 0
                        and credit >= 0
                        and (debit > 0) != (credit > 0)
                    )
                    existing_codes.add(str(row.get("account_code") or "").strip())
                    existing_debit += debit
                    existing_credit += credit
                if rows_valid:
                    existing_accounts = await connection.fetch(
                        """
                        select
                          coalesce(
                            nullif(to_jsonb(account)->>'account_code', ''),
                            nullif(to_jsonb(account)->>'kode_akun', ''),
                            nullif(to_jsonb(account)->>'code', ''),
                            nullif(to_jsonb(account)->>'kode', '')
                          ) as account_code,
                          coalesce(
                            nullif(btrim(to_jsonb(account)->>'account_name'), ''),
                            nullif(btrim(to_jsonb(account)->>'nama_akun'), ''),
                            nullif(btrim(to_jsonb(account)->>'name'), '')
                          ) as account_name,
                          coalesce(
                            nullif(btrim(to_jsonb(account)->>'account_category'), ''),
                            nullif(btrim(to_jsonb(account)->>'kategori_akun'), ''),
                            nullif(btrim(to_jsonb(account)->>'category'), '')
                          ) as account_category
                        from public.chart_of_accounts as account
                        where coalesce(
                          nullif(to_jsonb(account)->>'account_code', ''),
                          nullif(to_jsonb(account)->>'kode_akun', ''),
                          nullif(to_jsonb(account)->>'code', ''),
                          nullif(to_jsonb(account)->>'kode', '')
                        ) = any($1::text[])
                        """,
                        sorted(existing_codes),
                    )
                    existing_master_by_code = {
                        str(account.get("account_code") or "").strip(): dict(account)
                        for account in existing_accounts
                    }
                    for row in existing_rows:
                        code = str(row.get("account_code") or "").strip()
                        master = existing_master_by_code.get(code)
                        if (
                            master is None
                            or len([
                                account for account in existing_accounts
                                if str(account.get("account_code") or "").strip() == code
                            ]) != 1
                            or str(master.get("account_name") or "").strip().casefold()
                            != str(row.get("account_name") or "").strip().casefold()
                            or account_type_from_category(master.get("account_category"), code)
                            != row.get("account_type")
                        ):
                            rows_valid = False
                            break
                if not rows_valid or abs(existing_debit - existing_credit) >= Decimal("0.01"):
                    logger.error(
                        "Jurnal sumber yang sudah ada tidak valid "
                        "source_type=%s source_id=%s entry_ids=%s debit=%s credit=%s",
                        source_type, source_id, sorted(map(str, existing_ids)),
                        existing_debit, existing_credit,
                    )
                    raise ValueError(
                        f"Jurnal existing untuk source_type={source_type}, "
                        f"source_id={source_id} tidak valid; tidak menambah baris."
                    )
                return next(iter(existing_ids))

            accounts = await connection.fetch(
                """
                select
                  coalesce(
                    nullif(to_jsonb(account)->>'account_code', ''),
                    nullif(to_jsonb(account)->>'kode_akun', ''),
                    nullif(to_jsonb(account)->>'code', ''),
                    nullif(to_jsonb(account)->>'kode', '')
                  ) as account_code,
                  coalesce(
                    nullif(btrim(to_jsonb(account)->>'account_name'), ''),
                    nullif(btrim(to_jsonb(account)->>'nama_akun'), ''),
                    nullif(btrim(to_jsonb(account)->>'name'), '')
                  ) as account_name,
                  coalesce(
                    nullif(btrim(to_jsonb(account)->>'account_category'), ''),
                    nullif(btrim(to_jsonb(account)->>'kategori_akun'), ''),
                    nullif(btrim(to_jsonb(account)->>'category'), '')
                  ) as account_category,
                  nullif(to_jsonb(account)->>'id', '')::uuid as account_id
                from public.chart_of_accounts as account
                where coalesce(
                  nullif(to_jsonb(account)->>'account_code', ''),
                  nullif(to_jsonb(account)->>'kode_akun', ''),
                  nullif(to_jsonb(account)->>'code', ''),
                  nullif(to_jsonb(account)->>'kode', '')
                ) = any($1::text[])
                   or lower(btrim(coalesce(
                     to_jsonb(account)->>'account_name',
                     to_jsonb(account)->>'nama_akun',
                     to_jsonb(account)->>'name',
                     ''
                   ))) = any($2::text[])
                """,
                requested_codes,
                requested_names,
            )

            accounts_by_code: dict[str, dict[str, Any]] = {}
            accounts_by_name: dict[str, list[dict[str, Any]]] = {}
            for raw_account in accounts:
                account = dict(raw_account)
                code = str(account.get("account_code") or "").strip()
                name = str(account.get("account_name") or "").strip()
                if not code or not name:
                    raise ValueError("Chart of Accounts memiliki kode atau nama kosong.")
                if code in accounts_by_code:
                    raise ValueError(f"Kode akun {code} memiliki lebih dari satu akun master.")
                accounts_by_code[code] = account
                accounts_by_name.setdefault(name.casefold(), []).append(account)

            rows = []
            for index, (requested_code, requested_name, debit, credit) in enumerate(normalized_lines):
                account = accounts_by_code.get(requested_code) if requested_code else None
                if account is None and not requested_code:
                    matches = accounts_by_name.get(requested_name.casefold(), [])
                    account = matches[0] if len(matches) == 1 else None
                if account is None:
                    raise ValueError(
                        f"Akun general ledger tidak ditemukan atau ambigu: "
                        f"code={requested_code!r}, name={requested_name!r}."
                    )
                account_code = account["account_code"]
                expected_type = account_type_from_category(
                    account.get("account_category"),
                    account_code,
                )
                if expected_type is None or expected_type != lines[index][1]:
                    raise ValueError(
                        f"Tipe akun {requested_name!r} tidak sesuai Chart of Accounts "
                        f"(code={account_code}, expected={expected_type!r})."
                    )
                rows.append((
                    entry_id,
                    entry_date,
                    entry_date,
                    description,
                    account["account_name"],
                    lines[index][1],
                    account_code,
                    account.get("account_id"),
                    debit,
                    credit,
                    created_by,
                    source_type,
                    source_id,
                    reference_number,
                ))

            await connection.executemany(
                """
                insert into public.general_ledger
                  (entry_id, transaction_date, entry_date, description, account_name, account_type,
                   account_code, account_id, debit, credit, debit_amount, credit_amount,
                   created_by, source_type, source_id, reference_number)
                values ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $9, $10, $11, $12, $13, $14)
                """,
                rows,
            )
        return entry_id
    except Exception:
        logger.exception(
            "Gagal menulis jurnal general_ledger "
            "source_type=%s source_id=%s entry_id=%s",
            source_type, source_id, entry_id,
        )
        raise


async def get_laporan_arus_kas(
    connection: Any,
    start_date: date,
    end_date: date
) -> dict[str, Any]:
    """
    Menarik ringkasan Laporan Arus Kas langsung dari Supabase View
    berdasarkan rentang tanggal yang ditentukan untuk konsumsi UI.
    """
    rows = await connection.fetch(
        """
        SELECT 
            aktivitas_arus_kas,
            nama_akun_lawan,
            SUM(nilai_neto) AS total_nilai_neto
        FROM public.view_laporan_arus_kas_final
        WHERE tanggal_transaksi BETWEEN $1 AND $2
        GROUP BY aktivitas_arus_kas, nama_akun_lawan
        ORDER BY aktivitas_arus_kas ASC;
        """,
        start_date,
        end_date
    )
    cash_totals = await connection.fetchrow(
        """
        select coalesce(sum(coalesce(nullif(ledger.debit_amount, 0), ledger.debit, 0)), 0) as total_kas_masuk
        from public.general_ledger as ledger
        left join lateral (
          select coalesce(
                   nullif(btrim(to_jsonb(account)->>'account_category'), ''),
                   nullif(btrim(to_jsonb(account)->>'kategori_akun'), ''),
                   nullif(btrim(to_jsonb(account)->>'category'), '')
                 ) as account_category
          from public.chart_of_accounts as account
          where coalesce(
                  nullif(btrim(to_jsonb(account)->>'account_code'), ''),
                  nullif(btrim(to_jsonb(account)->>'kode_akun'), ''),
                  nullif(btrim(to_jsonb(account)->>'code'), ''),
                  nullif(btrim(to_jsonb(account)->>'kode'), '')
                ) = ledger.account_code
          limit 1
        ) as account on true
        where ledger.transaction_date >= $1::date
          and ledger.transaction_date < ($2::date + interval '1 day')
          and coalesce(nullif(ledger.debit_amount, 0), ledger.debit, 0) > 0
          and (
            lower(coalesce(account.account_category, '')) like '%kas%'
            or lower(coalesce(account.account_category, '')) like '%bank%'
            or lower(coalesce(account.account_category, '')) like '%cash%'
            or (
                            (ledger.account_code like '1-%' or ledger.account_code is null)
              and lower(ledger.account_name) ~ '(kas|bank|cash|qris|rekening)'
            )
          )
                    -- Jangan hitung dua kali: kas masuk yang berasal dari transaksi
                    -- modal/ekuitas ('3-') atau aset investasi ('9-') sudah disajikan
                    -- pada Aktivitas Pendanaan (CFF) / Aktivitas Investasi (CFI).
                    and not exists (
                        select 1
                        from public.general_ledger as funding
                        where funding.entry_id is not distinct from ledger.entry_id
                            and (
                                funding.account_code like '3-%'
                                or funding.account_code like '9-%'
                            )
                    )
                    -- Jurnal umum operasional sudah dipancarkan oleh view
                    -- arus kas melalui branch manual_rows. Mengecualikannya
                    -- dari kolom kas masuk mencegah penghitungan ganda.
                    and not (
                        coalesce(ledger.source_type, '') = ''
                        and coalesce(ledger.reference_number, '') = ''
                        and exists (
                            select 1
                            from public.general_ledger as operating
                            where operating.entry_id is not distinct from ledger.entry_id
                              and (
                                  operating.account_code like '4-%'
                                  or operating.account_code like '5-%'
                                  or operating.account_code like '6-%'
                                  or operating.account_code like '8-%'
                              )
                              and lower(coalesce(operating.account_name, '')) not similar to '%(kas|bank|cash|qris|rekening)%'
                        )
                    )
        """,
        start_date,
        end_date,
    )

    report = {
        "1. Aktivitas Operasional (CFO)": {},
        "2. Aktivitas Investasi (CFI)": {},
        "3. Aktivitas Pendanaan (CFF)": {},
        "Total_Kas_Masuk": _money(cash_totals["total_kas_masuk"]),
        "Total_Bersih": Decimal("0.00")
    }

    for row in rows:
        kategori = row['aktivitas_arus_kas']
        akun = row['nama_akun_lawan']
        nilai = _money(row['total_nilai_neto'])

        if kategori in report:
            report[kategori][akun] = nilai
            report["Total_Bersih"] += nilai

    return report


async def get_dashboard_neraca_kas(connection: Any) -> dict[str, Any]:
    row = await connection.fetchrow(
        """
        select
          kas_bank_akhir,
          persediaan_bahan_baku,
          total_aset,
          total_liabilitas_ekuitas
        from public.view_dashboard_neraca_kas
        """
    )
    if row is None:
        raise RuntimeError("View view_dashboard_neraca_kas tidak mengembalikan data.")
    return dict(row)


_POSITION_ACCOUNT_TYPE_SQL = """
                        case
                            when lower(coalesce(account.account_category, '')) = 'balance_sheet'
                                then case left(ledger.account_code, 1)
                                    when '1' then 'asset'
                                    when '2' then 'liability'
                                    when '3' then 'equity'
                                    when '4' then 'revenue'
                                    when '5' then 'expense'
                                    when '6' then 'expense'
                                    when '8' then 'expense'
                                    when '9' then 'asset'
                                    else ledger.account_type
                                end
                            when lower(coalesce(account.account_category, '')) like 'asset%'
                                or lower(coalesce(account.account_category, '')) like 'aset%'
                                or lower(coalesce(account.account_category, '')) like 'aktiva%'
                                or lower(coalesce(account.account_category, '')) like 'kas%'
                                or lower(coalesce(account.account_category, '')) like 'cash%'
                                then 'asset'
                            when lower(coalesce(account.account_category, '')) like 'liabilit%'
                                or lower(coalesce(account.account_category, '')) like 'kewajiban%'
                                or lower(coalesce(account.account_category, '')) like 'utang%'
                                or lower(coalesce(account.account_category, '')) like 'hutang%'
                                then 'liability'
                            when lower(coalesce(account.account_category, '')) like 'equity%'
                                or lower(coalesce(account.account_category, '')) like 'ekuitas%'
                                or lower(coalesce(account.account_category, '')) like 'modal%'
                                then 'equity'
                            when lower(coalesce(account.account_category, '')) like 'revenue%'
                                or lower(coalesce(account.account_category, '')) like 'pendapatan%'
                                or lower(coalesce(account.account_category, '')) like 'income%'
                                then 'revenue'
                            when lower(coalesce(account.account_category, '')) like 'expense%'
                                or lower(coalesce(account.account_category, '')) like 'beban%'
                                or lower(coalesce(account.account_category, '')) like 'biaya%'
                                or lower(coalesce(account.account_category, '')) in ('cost_of_goods_sold', 'operating_expense')
                                then 'expense'
                            when ledger.account_code like '1-%' then 'asset'
                            when ledger.account_code like '2-%' then 'liability'
                            when ledger.account_code like '3-%' then 'equity'
                            when ledger.account_code like '4-%' then 'revenue'
                            when ledger.account_code like '5-%'
                                or ledger.account_code like '6-%'
                                or ledger.account_code like '8-%' then 'expense'
                            when ledger.account_code like '9-%' then 'asset'
                            else ledger.account_type
                        end
"""


async def get_financial_position_summary(
        pool: Any,
        as_of_date: Optional[date] = None,
        end_date: Optional[date] = None,
) -> dict[str, Any]:
        """Ringkasan posisi keuangan (neraca) kumulatif sampai ``as_of_date``.

        Berbeda dari ``get_chart_of_accounts`` yang menghitung *mutasi* pada rentang
        tanggal, fungsi ini menarik *saldo akhir* (ending balance) dari seluruh
        mutasi ``general_ledger`` sejak awal usaha sampai tanggal tersebut. Laba
        berjalan (pendapatan - beban kumulatif) dimasukkan ke komponen ekuitas agar
        Aset = Liabilitas + Ekuitas tetap seimbang.

        ``end_date`` dipertahankan sebagai alias kompatibilitas: pemanggil lama
        yang masih mengirim ``end_date`` diperlakukan sama seperti ``as_of_date``
        (hanya dipakai bila ``as_of_date`` kosong), sehingga kontrak tanggal acuan
        tidak pernah berubah menjadi filter rentang.
        """
        as_of_date = as_of_date or end_date
        rows = await pool.fetch(
                f"""
                with classified_ledger as (
                    select
                        ledger.account_code,
                        ledger.account_name,
                        coalesce(nullif(ledger.debit_amount, 0), ledger.debit, 0) as debit,
                        coalesce(nullif(ledger.credit_amount, 0), ledger.credit, 0) as credit,
                        {_POSITION_ACCOUNT_TYPE_SQL} as account_type
                    from public.general_ledger as ledger
                    left join lateral (
                        select coalesce(
                                         nullif(btrim(to_jsonb(account_row)->>'account_category'), ''),
                                         nullif(btrim(to_jsonb(account_row)->>'kategori_akun'), ''),
                                         nullif(btrim(to_jsonb(account_row)->>'category'), '')
                                     ) as account_category
                        from public.chart_of_accounts as account_row
                        where coalesce(
                                        nullif(btrim(to_jsonb(account_row)->>'account_code'), ''),
                                        nullif(btrim(to_jsonb(account_row)->>'kode_akun'), ''),
                                        nullif(btrim(to_jsonb(account_row)->>'code'), ''),
                                        nullif(btrim(to_jsonb(account_row)->>'kode'), '')
                                    ) = ledger.account_code
                        limit 1
                    ) as account on true
                    where ($1::date is null or ledger.transaction_date <= $1)
                )
                select
                    account_code,
                    account_name,
                    account_type,
                    sum(
                        case
                            when account_type in ('asset', 'expense') then debit - credit
                            else credit - debit
                        end
                    ) as balance
                from classified_ledger
                where account_type in ('asset', 'liability', 'equity', 'revenue', 'expense')
                group by account_code, account_name, account_type
                """,
                as_of_date,
        )

        cash_bank = Decimal("0.00")
        inventory = Decimal("0.00")
        total_assets = Decimal("0.00")
        total_liabilities = Decimal("0.00")
        equity_accounts = Decimal("0.00")
        total_revenue = Decimal("0.00")
        total_hpp = Decimal("0.00")
        total_expense = Decimal("0.00")
        accounts: list[dict[str, Any]] = []

        for row in rows:
                account_type = row["account_type"]
                balance = _money(row["balance"])
                if account_type == "asset":
                        total_assets += balance
                        if is_cash_bank_account(None, row["account_code"], row["account_name"]):
                                cash_bank += balance
                        if re.search(r"persediaan|inventory", row["account_name"] or "", re.IGNORECASE):
                                inventory += balance
                        accounts.append({
                                "account_code": row["account_code"],
                                "account_name": row["account_name"],
                                "account_type": account_type,
                                "balance": balance,
                        })
                elif account_type == "liability":
                        total_liabilities += balance
                        accounts.append({
                                "account_code": row["account_code"],
                                "account_name": row["account_name"],
                                "account_type": account_type,
                                "balance": balance,
                        })
                elif account_type == "equity":
                        equity_accounts += balance
                        accounts.append({
                                "account_code": row["account_code"],
                                "account_name": row["account_name"],
                                "account_type": account_type,
                                "balance": balance,
                        })
                elif account_type == "revenue":
                        # Akun HPP yang (salah) dilabeli Pendapatan oleh view/database
                        # TIDAK boleh menambah Pendapatan: "Beban Pokok Pendapatan"
                        # memuat kata "pendapatan" sehingga rawan salah klasifikasi.
                        # Klasifikasi harus konsisten dengan laporan Laba Rugi.
                        if is_hpp_account_name(row["account_name"]):
                                total_hpp += balance
                        else:
                                total_revenue += balance
                elif account_type == "expense":
                    if is_hpp_account_name(row["account_name"]):
                        total_hpp += balance
                    else:
                        total_expense += balance

        net_profit = _money(total_revenue - total_hpp - total_expense)
        total_equity = _money(equity_accounts + net_profit)
        total_liabilities_equity = _money(total_liabilities + total_equity)

        return {
                "as_of": as_of_date.isoformat() if as_of_date else None,
                "cash_bank": _money(cash_bank),
                "inventory": _money(inventory),
                "total_assets": _money(total_assets),
                "total_liabilities": _money(total_liabilities),
                "equity_accounts": _money(equity_accounts),
                "hpp": _money(total_hpp),
                "total_expense": _money(total_expense),
                "net_profit": net_profit,
                "total_equity": total_equity,
                "total_liabilities_equity": total_liabilities_equity,
                "difference": _money(total_assets - total_liabilities_equity),
                "accounts": accounts,
        }


async def get_recent_finance_transactions(
    connection: Any,
    start_date: Optional[date] = None,
    end_date: Optional[date] = None,
) -> list[dict[str, Any]]:
    rows = await connection.fetch(
        """
        select tanggal, keterangan, kode_akun, debit, kredit
        from public.jurnal_transaksi
                where ($1::date is null
                             or (tanggal::timestamptz at time zone 'Asia/Makassar')::date >= $1::date)
                    and ($2::date is null
                             or (tanggal::timestamptz at time zone 'Asia/Makassar')::date <= $2::date)
        order by tanggal desc, id desc
        limit 5
        """,
        start_date,
        end_date,
    )
    return [dict(row) for row in rows]
