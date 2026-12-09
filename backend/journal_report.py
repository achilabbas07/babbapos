"""Laporan Jurnal Umum — audit & rekonsiliasi ``public.general_ledger``.

Modul ini adalah ROUTER SHARED (pola ``reports.py``/``chat.py``): di-import dan
di-mount oleh KEDUA entrypoint (``backend/server.py`` dan ``api/index.py``),
sehingga paritas server/mirror otomatis tanpa duplikasi.

Isi:
  * ``GET  /api/reports/journal`` — daftar entri jurnal TERKELOMPOK per
    ``entry_id`` dengan filter wajib (rentang tanggal / pencarian teks / nominal)
    dan pembatasan ``limit``/``offset`` agar tidak menarik ribuan baris.
  * ``PUT  /api/reports/journal/entries/{entry_id}`` — mengoreksi SATU entri
    manual (seluruh baris ``entry_id``) secara atomik, hanya bila debit == kredit.
  * ``DELETE /api/reports/journal/entries/{entry_id}`` — menghapus seluruh baris
    manual dalam ``entry_id`` supaya tidak menyisakan baris yatim.

Aturan ketat:
  * Guard ``Depends(ADMIN)`` -> non-admin 403 (tidak ada kebocoran data).
  * Nilai efektif = ``coalesce(nullif(debit_amount,0), debit, 0)`` (pasangan
    kolom ganda di ``general_ledger``).
  * Edit/Hapus HANYA untuk jurnal manual (``source_type`` kosong/NULL atau
    ``manual_correction``); transaksi otomatis (purchase, POS, dll.) ditolak.

Modul ini TIDAK mengubah skema tabel apa pun dan tidak menyentuh view laporan
arus kas / neraca / laba rugi.
"""

import json
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import List, Optional
from uuid import UUID

import asyncpg
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, model_validator

from core import User, db, require_roles
from finance import account_type_from_category

router = APIRouter(prefix="/api", tags=["Laporan Jurnal Umum"])
ADMIN = require_roles("admin")

# Batas rentang tanggal per query (sesuai kebutuhan audit) dan pagination.
MAX_RANGE_DAYS = 31
MIN_SEARCH_LENGTH = 2
DEFAULT_LIMIT = 25
MAX_LIMIT = 100

# ``general_ledger`` menyimpan DUA pasangan kolom nominal. Selalu baca nilai
# efektifnya agar baris warisan maupun baris baru terbaca konsisten.
LEDGER_DEBIT_SQL = "coalesce(nullif(ledger.debit_amount, 0), ledger.debit, 0)"
LEDGER_CREDIT_SQL = "coalesce(nullif(ledger.credit_amount, 0), ledger.credit, 0)"

# ``source_type`` kosong/NULL (jurnal manual) atau nilai khusus ``manual_correction``
# dianggap jurnal MANUAL. Selain itu = transaksi otomatis (diblokir dari edit/hapus).
MANUAL_SOURCE_TYPES = {"", "manual_correction"}


def _is_manual_source(source_type: Optional[str]) -> bool:
    return (str(source_type or "").strip().lower()) in MANUAL_SOURCE_TYPES


def _to_decimal(value: object) -> Decimal:
    try:
        return Decimal(str(value or 0)).quantize(Decimal("0.01"))
    except (InvalidOperation, TypeError, ValueError):
        return Decimal("0.00")


class JournalReportLineIn(BaseModel):
    """Satu baris jurnal pada saat koreksi entri manual."""

    accountCode: Optional[str] = Field(None, min_length=1, max_length=32)
    accountName: str = Field(min_length=1, max_length=160)
    debit: Decimal = Field(default=Decimal("0"), ge=0, max_digits=16, decimal_places=2)
    credit: Decimal = Field(default=Decimal("0"), ge=0, max_digits=16, decimal_places=2)


class JournalReportUpdateIn(BaseModel):
    """Payload koreksi satu entri manual (seluruh baris ``entry_id``)."""

    entryDate: date
    description: str = Field(min_length=1, max_length=240)
    lines: List[JournalReportLineIn] = Field(min_length=2)

    @model_validator(mode="after")
    def validate_entry(self):
        if not self.description.strip():
            raise ValueError("Keterangan jurnal wajib diisi.")
        # Setiap baris harus berisi TEPAT SATU sisi (debit atau kredit).
        for line in self.lines:
            if (line.debit > 0) == (line.credit > 0):
                raise ValueError(
                    "Setiap baris jurnal harus memiliki tepat satu nominal debit/kredit positif."
                )
        # WAJIB seimbang: total debit == total kredit (selisih harus 0).
        total_debit = sum((line.debit for line in self.lines), Decimal("0"))
        total_credit = sum((line.credit for line in self.lines), Decimal("0"))
        if total_debit != total_credit:
            raise ValueError("Total debit harus sama dengan total kredit (selisih harus 0).")
        return self


class JournalReportDeleteIn(BaseModel):
    """Konfirmasi tegas penghapusan entri: ``confirm`` harus sama dengan entry_id."""

    confirm: str = Field(min_length=1, max_length=64)


async def _resolve_accounts(connection, lines: List[JournalReportLineIn]) -> list[dict]:
    """Memetakan setiap baris ke akun master Chart of Accounts (read-only)."""
    codes = sorted({line.accountCode.strip() for line in lines if line.accountCode})
    names = sorted({line.accountName.strip() for line in lines if line.accountName})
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
          ) as account_category,
          nullif(to_jsonb(account)->>'id', '')::uuid as account_id
        from public.chart_of_accounts as account
        where coalesce(
            nullif(btrim(to_jsonb(account)->>'account_code'), ''),
            nullif(btrim(to_jsonb(account)->>'kode_akun'), ''),
            nullif(btrim(to_jsonb(account)->>'code'), ''),
            nullif(btrim(to_jsonb(account)->>'kode'), '')
          ) = any($1::text[])
           or coalesce(
            nullif(btrim(to_jsonb(account)->>'account_name'), ''),
            nullif(btrim(to_jsonb(account)->>'nama_akun'), ''),
            nullif(btrim(to_jsonb(account)->>'name'), '')
          ) = any($2::text[])
        """,
        codes,
        names,
    )
    by_code: dict[str, dict] = {}
    by_name: dict[str, list[dict]] = {}
    for row in rows:
        code = str(row["account_code"] or "").strip()
        name = str(row["account_name"] or "").strip()
        if not code or not name or code in by_code:
            raise HTTPException(
                422,
                "Chart of accounts memiliki kode/nama kosong atau kode akun duplikat.",
            )
        record = dict(row)
        by_code[code] = record
        by_name.setdefault(name.casefold(), []).append(record)

    resolved: list[dict] = []
    for line in lines:
        account = None
        if line.accountCode:
            account = by_code.get(line.accountCode.strip())
        if account is None and not line.accountCode:
            matches = by_name.get(line.accountName.strip().casefold(), [])
            account = matches[0] if len(matches) == 1 else None
        if account is None:
            raise HTTPException(
                422,
                f"Akun '{line.accountName}' tidak ditemukan atau ambigu di Chart of Accounts.",
            )
        expected_type = account_type_from_category(account.get("account_category"), account.get("account_code"))
        if expected_type is None:
            raise HTTPException(
                422,
                f"Kategori akun '{line.accountName}' belum didukung untuk jurnal manual.",
            )
        resolved.append({**account, "account_type": expected_type, "line": line})
    return resolved


async def _load_entry_rows(connection, entry_id: UUID) -> list:
    return await connection.fetch(
        """
        select id, entry_id, source_type
        from public.general_ledger
        where entry_id = $1
        for update
        """,
        entry_id,
    )


@router.get("/reports/journal")
async def journal_report(
    start: Optional[str] = Query(None),
    end: Optional[str] = Query(None),
    search: Optional[str] = Query(None),
    exact_amount: Optional[Decimal] = Query(None, ge=0),
    min_amount: Optional[Decimal] = Query(None, ge=0),
    max_amount: Optional[Decimal] = Query(None, ge=0),
    limit: int = Query(DEFAULT_LIMIT, ge=1, le=MAX_LIMIT),
    offset: int = Query(0, ge=0),
    _: User = Depends(ADMIN),
):
    """Daftar entri jurnal terkelompok per ``entry_id`` (ADMIN-only).

    WAJIB memakai minimal satu filter: rentang tanggal (``start``/``end``,
    maksimal 31 hari), pencarian teks (``search``, minimal 2 karakter), atau
    nominal (``exact_amount`` / ``min_amount`` / ``max_amount``). Tanpa filter
    endpoint mengembalikan 400 supaya tidak menarik seluruh buku besar.
    """
    search_term = (search or "").strip()
    if search_term and len(search_term) < MIN_SEARCH_LENGTH:
        raise HTTPException(400, f"Pencarian minimal {MIN_SEARCH_LENGTH} karakter.")

    start_date: Optional[date] = None
    end_date: Optional[date] = None
    try:
        if start:
            start_date = date.fromisoformat(start)
        if end:
            end_date = date.fromisoformat(end)
    except ValueError as error:
        raise HTTPException(400, "Format tanggal tidak valid (YYYY-MM-DD).") from error

    if start_date and end_date:
        if end_date < start_date:
            raise HTTPException(400, "Tanggal akhir tidak boleh lebih awal dari tanggal mulai.")
        if (end_date - start_date).days + 1 > MAX_RANGE_DAYS:
            raise HTTPException(400, f"Rentang tanggal maksimal {MAX_RANGE_DAYS} hari per pencarian.")
    elif start_date or end_date:
        # Satu sisi saja: perlakukan sebagai rentang satu hari agar tetap terbatas.
        start_date = start_date or end_date
        end_date = end_date or start_date

    if max_amount is not None and min_amount is not None and max_amount < min_amount:
        raise HTTPException(400, "Nominal maksimal tidak boleh lebih kecil dari nominal minimal.")

    has_date = start_date is not None
    has_search = bool(search_term)
    has_amount = exact_amount is not None or min_amount is not None or max_amount is not None
    if not (has_date or has_search or has_amount):
        raise HTTPException(
            400,
            "Isi minimal satu filter: rentang tanggal, pencarian teks (minimal 2 karakter), atau nominal.",
        )

    await db.connect()

    conditions: list[str] = []
    params: list[object] = []

    def bind(value: object) -> str:
        params.append(value)
        return f"${len(params)}"

    if start_date is not None:
        conditions.append(f"ledger.entry_date >= {bind(start_date)}::date")
    if end_date is not None:
        conditions.append(f"ledger.entry_date <= {bind(end_date)}::date")

    score_sql = "0"
    if search_term:
        like = bind(f"%{search_term}%")
        desc_cond = f"coalesce(ledger.description, '') ilike {like}"
        name_cond = f"coalesce(ledger.account_name, '') ilike {like}"
        code_cond = f"coalesce(ledger.account_code, '') ilike {like}"
        id_cond = f"ledger.entry_id::text ilike {like}"
        conditions.append(f"({desc_cond} or {name_cond} or {code_cond} or {id_cond})")
        score_sql = (
            f"case when {desc_cond} then 4 when {name_cond} then 3 "
            f"when {code_cond} then 2 else 1 end"
        )

    if exact_amount is not None:
        side = bind(exact_amount)
        conditions.append(f"({LEDGER_DEBIT_SQL} = {side} or {LEDGER_CREDIT_SQL} = {side})")
    if min_amount is not None:
        side = bind(min_amount)
        conditions.append(f"({LEDGER_DEBIT_SQL} >= {side} or {LEDGER_CREDIT_SQL} >= {side})")
    if max_amount is not None:
        side = bind(max_amount)
        conditions.append(f"({LEDGER_DEBIT_SQL} <= {side} or {LEDGER_CREDIT_SQL} <= {side})")

    where_sql = " and ".join(conditions)
    summary_params = list(params)
    limit_param = bind(limit)
    offset_param = bind(offset)

    summary_sql = f"""
        select
          coalesce(sum({LEDGER_DEBIT_SQL}), 0)::numeric as total_debit,
          coalesce(sum({LEDGER_CREDIT_SQL}), 0)::numeric as total_credit,
          count(*)::bigint as total_rows,
          count(distinct ledger.entry_id)::bigint as total_entries
        from public.general_ledger as ledger
        where {where_sql}
    """

    entries_sql = f"""
        with filter_matches as (
          select
            ledger.entry_id as entry_id,
            max(ledger.entry_date) as entry_date,
            max({score_sql}) as match_score
          from public.general_ledger as ledger
          where {where_sql}
          group by ledger.entry_id
          order by match_score desc, entry_date desc, entry_id
          limit {limit_param} offset {offset_param}
        ),
        entry_rows as (
          select
            ledger.entry_id,
            filter_matches.match_score,
            ledger.transaction_date,
            ledger.entry_date,
            ledger.description,
            ledger.account_code,
            ledger.account_name,
            ledger.account_type,
            ledger.source_type,
            ledger.reference_number,
            {LEDGER_DEBIT_SQL}::numeric as debit_amount,
            {LEDGER_CREDIT_SQL}::numeric as credit_amount
          from public.general_ledger as ledger
          join filter_matches on filter_matches.entry_id = ledger.entry_id
        )
        select
          entry_id,
          min(entry_date) as entry_date,
          min(transaction_date) as transaction_date,
          min(description) as description,
          min(source_type) as source_type,
          min(reference_number) as reference_number,
          max(match_score) as match_score,
          count(*) as line_count,
          sum(debit_amount) as total_debit,
          sum(credit_amount) as total_credit,
          json_agg(
            json_build_object(
              'account_code', account_code,
              'account_name', account_name,
              'account_type', account_type,
              'description', description,
              'debit_amount', debit_amount,
              'credit_amount', credit_amount
            )
            order by account_code nulls last, account_name, debit_amount desc
          ) as lines
        from entry_rows
        group by entry_id
        order by max(match_score) desc, min(entry_date) desc, entry_id
    """

    try:
        async with db.pool.acquire() as connection:
            summary = await connection.fetchrow(summary_sql, *summary_params)
            rows = await connection.fetch(entries_sql, *params)
    except asyncpg.PostgresError as error:
        raise HTTPException(500, "Gagal membaca jurnal umum dari buku besar.") from error

    def _iso(value):
        return value.isoformat() if value is not None else None

    entries = []
    for row in rows:
        total_debit = _to_decimal(row["total_debit"])
        total_credit = _to_decimal(row["total_credit"])
        difference = (total_debit - total_credit).quantize(Decimal("0.01"))
        raw_lines = row["lines"]
        if isinstance(raw_lines, str):
            raw_lines = json.loads(raw_lines)
        source_type = row["source_type"]
        entries.append({
            "entry_id": str(row["entry_id"]),
            "entry_date": _iso(row["entry_date"]),
            "transaction_date": _iso(row["transaction_date"]),
            "description": row["description"],
            "source_type": source_type,
            "reference_number": row["reference_number"],
            "is_manual": _is_manual_source(source_type),
            "line_count": int(row["line_count"] or 0),
            "total_debit": float(total_debit),
            "total_credit": float(total_credit),
            "difference": float(difference),
            "balanced": abs(difference) < Decimal("0.01"),
            "lines": [
                {
                    "account_code": line.get("account_code"),
                    "account_name": line.get("account_name"),
                    "account_type": line.get("account_type"),
                    "description": line.get("description"),
                    "debit_amount": float(_to_decimal(line.get("debit_amount"))),
                    "credit_amount": float(_to_decimal(line.get("credit_amount"))),
                }
                for line in (raw_lines or [])
            ],
        })

    total_entries = int(summary["total_entries"] or 0)
    total_debit = _to_decimal(summary["total_debit"])
    total_credit = _to_decimal(summary["total_credit"])
    return {
        "active": True,
        "filters": {
            "start": _iso(start_date),
            "end": _iso(end_date),
            "search": search_term or None,
            "exact_amount": float(exact_amount) if exact_amount is not None else None,
            "min_amount": float(min_amount) if min_amount is not None else None,
            "max_amount": float(max_amount) if max_amount is not None else None,
        },
        "limit": limit,
        "offset": offset,
        "total_entries": total_entries,
        "returned_entries": len(entries),
        "total_rows": int(summary["total_rows"] or 0),
        "has_more": offset + len(entries) < total_entries,
        "summary": {
            "total_debit": float(total_debit),
            "total_credit": float(total_credit),
            "difference": float((total_debit - total_credit).quantize(Decimal("0.01"))),
            "balanced": abs(total_debit - total_credit) < Decimal("0.01"),
            "total_entries": total_entries,
            "total_rows": int(summary["total_rows"] or 0),
        },
        "entries": entries,
    }


@router.put("/reports/journal/entries/{entry_id}")
async def update_journal_entry(
    entry_id: str,
    body: JournalReportUpdateIn,
    user: User = Depends(ADMIN),
):
    """Koreksi SELURUH baris satu entri jurnal MANUAL secara atomik (ADMIN-only).

    Hanya jurnal manual (``source_type`` kosong/NULL atau ``manual_correction``)
    yang boleh diubah; transaksi otomatis ditolak 403. Validasi ``debit == kredit``
    dilakukan sebelum menulis apa pun.
    """
    try:
        entry_uuid = UUID(entry_id)
    except (ValueError, TypeError) as error:
        raise HTTPException(404, "Entri jurnal tidak ditemukan.") from error

    await db.connect()
    try:
        async with db.pool.acquire() as connection:
            resolved = await _resolve_accounts(connection, body.lines)
            async with connection.transaction():
                existing = await _load_entry_rows(connection, entry_uuid)
                if not existing:
                    raise HTTPException(404, "Entri jurnal tidak ditemukan.")
                if not all(_is_manual_source(row["source_type"]) for row in existing):
                    raise HTTPException(
                        403,
                        "Jurnal transaksi otomatis tidak boleh diubah di laporan jurnal umum.",
                    )
                await connection.execute(
                    "delete from public.general_ledger where entry_id = $1",
                    entry_uuid,
                )
                description = body.description.strip()
                values = [
                    (
                        entry_uuid,
                        body.entryDate,
                        body.entryDate,
                        description,
                        account["account_name"],
                        account["account_type"],
                        account["account_code"],
                        account.get("account_id"),
                        account["line"].debit,
                        account["line"].credit,
                        user.id,
                        str(entry_uuid),
                    )
                    for account in resolved
                ]
                await connection.executemany(
                    """
                    insert into public.general_ledger
                      (entry_id, transaction_date, entry_date, description, account_name,
                       account_type, account_code, account_id, debit, credit,
                       debit_amount, credit_amount, created_by, source_type, source_id,
                       reference_number)
                    values ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $9, $10, $11, NULL, $12, NULL)
                    """,
                    values,
                )
    except HTTPException:
        raise
    except asyncpg.PostgresError as error:
        if error.sqlstate in {"P0001", "23514", "42703", "42P01", "42804", "42883"}:
            raise HTTPException(
                422,
                "Jurnal ditolak oleh validasi integritas buku besar atau skema database.",
            ) from error
        raise HTTPException(500, "Gagal memperbarui entri jurnal.") from error

    return {
        "entry_id": str(entry_uuid),
        "rows": len(body.lines),
        "total_debit": float(sum((line.debit for line in body.lines), Decimal("0"))),
        "total_credit": float(sum((line.credit for line in body.lines), Decimal("0"))),
    }


@router.delete("/reports/journal/entries/{entry_id}")
async def delete_journal_entry(
    entry_id: str,
    body: JournalReportDeleteIn,
    _: User = Depends(ADMIN),
):
    """Hapus SELURUH baris satu entri jurnal MANUAL (ADMIN-only).

    ``confirm`` wajib berisi ``entry_id`` persis sebagai konfirmasi tegas. Hanya
    jurnal manual yang boleh dihapus sehingga tidak menyisakan baris yatim /
    tidak seimbang.
    """
    try:
        entry_uuid = UUID(entry_id)
    except (ValueError, TypeError) as error:
        raise HTTPException(404, "Entri jurnal tidak ditemukan.") from error

    if body.confirm.strip() != entry_id:
        raise HTTPException(400, "Konfirmasi tidak cocok dengan ID entri jurnal.")

    await db.connect()
    try:
        async with db.pool.acquire() as connection:
            async with connection.transaction():
                existing = await _load_entry_rows(connection, entry_uuid)
                if not existing:
                    raise HTTPException(404, "Entri jurnal tidak ditemukan.")
                if not all(_is_manual_source(row["source_type"]) for row in existing):
                    raise HTTPException(
                        403,
                        "Jurnal transaksi otomatis tidak boleh dihapus di laporan jurnal umum.",
                    )
                await connection.execute(
                    "delete from public.general_ledger where entry_id = $1",
                    entry_uuid,
                )
    except HTTPException:
        raise
    except asyncpg.PostgresError as error:
        if error.sqlstate in {"P0001", "23514", "42703", "42P01", "42804", "42883"}:
            raise HTTPException(
                422,
                "Penghapusan ditolak oleh validasi integritas buku besar atau skema database.",
            ) from error
        raise HTTPException(500, "Gagal menghapus entri jurnal.") from error

    return {"entry_id": str(entry_uuid), "rowsDeleted": len(existing)}
