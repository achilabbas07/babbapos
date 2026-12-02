-- migrate_cash_flow_manual_journals.sql
--
-- Tujuan:
--   Menghubungkan entri "Input Jurnal Umum" (POST /api/finance/journals, lihat
--   backend/server.py::create_finance_journal) ke Laporan Arus Kas.
--
-- Masalah:
--   Jurnal umum ditulis ke public.general_ledger TANPA source_type / source_id /
--   reference_number. Branch ledger pada view arus kas hanya memancarkan baris
--   bila ada kaki lawan berawalan "3-" (CFF) atau "9-" (CFI). Beban operasional
--   (mis. Gaji Karyawan, Tunjangan, Gaji Manager, Beban Pembulatan Gaji) memakai
--   kode "5-"/"6-"/"8-", sehingga target_activity NULL dan baris tidak pernah
--   muncul. Akibatnya kas keluar dari jurnal umum HILANG dari arus kas dan
--   Total_Bersih menjadi terlalu besar.
--
-- Solusi (idempoten, hanya MENAMBAH sumber baru):
--   1. Baris lama (definisi view saat ini) dipertahankan apa adanya melalui
--      "existing_rows".
--   2. Ditambahkan branch baru "manual_rows": untuk tiap entri general_ledger
--      yang berasal dari jurnal umum (seluruh barisnya tanpa source_type dan
--      tanpa reference_number) DAN memiliki kaki kas/bank DAN kaki lawan
--      operasional ("4-" / "5-" / "6-" / "8-"), arus kas entri dibagi
--      proporsional ke kaki lawan (sama seperti branch CFF/CFI) sehingga satu
--      entri tidak dihitung dobel.
--
-- Deduplikasi ketat:
--   * Hanya entri TANPA source_type DAN TANPA reference_number -> POS
--     (source_type='transaction'), pembelian ('purchase'), pengeluaran
--     (reference 'EXP-%') otomatis dikecualikan karena sudah disajikan oleh
--     branch lain / Total_Kas_Masuk.
--   * Entri yang menyentuh "3-" / "9-" dikecualikan karena sudah disajikan
--     oleh branch Pendanaan / Investasi.
--   * Baris dengan tanggal + akun + aktivitas + nominal yang sudah ada di
--     existing_rows tidak diulang.
--
-- Catatan penting soal kas masuk:
--   Kas masuk dari jurnal umum (debit kas) sekarang dipancarkan sebagai baris
--   CFO. Agar TIDAK dobel dengan kolom Total_Kas_Masuk (yang menjumlahkan seluruh
--   debit kas), get_laporan_arus_kas() di backend mengecualikan entri jurnal
--   umum operasional dari Total_Kas_Masuk. Kedua tempat memakai kriteria yang
--   sama (tanpa source_type/reference_number + ada kaki "4/5/6/8-").
--
-- Catatan: gunakan kedua pasangan kolom jumlah general_ledger
--   (debit_amount/credit_amount) dan warisan (debit/credit).

DO $migration$
DECLARE
  existing_view_definition text;
  required_column text;
BEGIN
  IF to_regclass('public.view_laporan_arus_kas_final') IS NULL THEN
    RAISE EXCEPTION 'View public.view_laporan_arus_kas_final tidak ditemukan.';
  END IF;

  IF to_regclass('public.general_ledger') IS NULL THEN
    RAISE EXCEPTION 'Tabel public.general_ledger tidak ditemukan.';
  END IF;

  FOREACH required_column IN ARRAY ARRAY[
    'tanggal_transaksi',
    'keterangan',
    'kode_akun_lawan',
    'nama_akun_lawan',
    'nilai_neto',
    'aktivitas_arus_kas'
  ]
  LOOP
    IF NOT EXISTS (
      SELECT 1
      FROM pg_attribute
      WHERE attrelid = 'public.view_laporan_arus_kas_final'::regclass
        AND attname = required_column
        AND attnum > 0
        AND NOT attisdropped
    ) THEN
      RAISE EXCEPTION
        'Kolom wajib % tidak ditemukan pada public.view_laporan_arus_kas_final.',
        required_column;
    END IF;
  END LOOP;

  SELECT pg_get_viewdef('public.view_laporan_arus_kas_final'::regclass, false)
  INTO existing_view_definition;

  IF existing_view_definition IS NULL THEN
    RAISE EXCEPTION 'Definisi public.view_laporan_arus_kas_final tidak dapat dibaca.';
  END IF;
  existing_view_definition := regexp_replace(
    rtrim(existing_view_definition),
    ';[[:space:]]*$',
    ''
  );

  EXECUTE format(
    $view$
      CREATE OR REPLACE VIEW public.view_laporan_arus_kas_final AS
      WITH existing_rows AS (
        %s
      ),
      -- Baris general_ledger dari jurnal umum: TANPA source_type/source_id/
      -- reference_number. POS/pembelian/pengeluaran selalu punya salah satunya.
      manual_ledger AS (
        SELECT
          g.entry_id,
          g.transaction_date,
          g.description,
          g.created_at,
          g.account_code,
          g.account_name,
          coalesce(nullif(g.debit_amount, 0), g.debit, 0) AS dr,
          coalesce(nullif(g.credit_amount, 0), g.credit, 0) AS cr,
          (lower(g.account_name) ~ '(kas|bank|cash|qris|rekening)') AS is_cash_account,
          (
            coalesce(g.source_type, '') <> ''
            OR coalesce(g.reference_number, '') <> ''
          ) AS is_sourced,
          (
            g.account_code LIKE '4-%%'
            OR g.account_code LIKE '5-%%'
            OR g.account_code LIKE '6-%%'
            OR g.account_code LIKE '8-%%'
          ) AS is_operating,
          (g.account_code LIKE '3-%%' OR g.account_code LIKE '9-%%') AS is_financing
        FROM public.general_ledger AS g
      ),
      -- Hanya entri jurnal umum yang menyentuh kas DAN kaki lawan operasional.
      manual_entries AS (
        SELECT DISTINCT leg.entry_id
        FROM manual_ledger AS leg
        WHERE leg.is_cash_account
          AND EXISTS (
            SELECT 1
            FROM manual_ledger AS op
            WHERE op.entry_id IS NOT DISTINCT FROM leg.entry_id
              AND op.is_operating
              AND NOT op.is_cash_account
          )
          AND NOT EXISTS (
            SELECT 1
            FROM manual_ledger AS src
            WHERE src.entry_id IS NOT DISTINCT FROM leg.entry_id
              AND src.is_sourced
          )
          AND NOT EXISTS (
            SELECT 1
            FROM manual_ledger AS fin
            WHERE fin.entry_id IS NOT DISTINCT FROM leg.entry_id
              AND fin.is_financing
          )
      ),
      -- Total arus kas (neto) tiap entri jurnal umum (kas bertambah = debit).
      manual_cash_flow AS (
        SELECT
          leg.entry_id,
          coalesce(sum(leg.dr) - sum(leg.cr), 0) AS cash_flow
        FROM manual_ledger AS leg
        JOIN manual_entries AS matched
          ON matched.entry_id IS NOT DISTINCT FROM leg.entry_id
        WHERE leg.is_cash_account
        GROUP BY leg.entry_id
      ),
      -- Kaki lawan operasional + totalnya untuk pembagian proporsional.
      manual_counterparts AS (
        SELECT DISTINCT
          other.entry_id,
          other.transaction_date,
          other.description,
          other.account_code,
          other.account_name,
          CASE
            WHEN manual_cash_flow.cash_flow >= 0 THEN greatest(other.cr, 0)
            ELSE greatest(other.dr, 0)
          END AS counterpart_weight,
          sum(
            CASE
              WHEN manual_cash_flow.cash_flow >= 0 THEN greatest(other.cr, 0)
              ELSE greatest(other.dr, 0)
            END
          ) OVER (PARTITION BY other.entry_id) AS counterpart_total
        FROM manual_ledger AS other
        JOIN manual_entries AS matched
          ON matched.entry_id IS NOT DISTINCT FROM other.entry_id
        JOIN manual_cash_flow
          ON manual_cash_flow.entry_id IS NOT DISTINCT FROM other.entry_id
        WHERE other.is_operating
          AND NOT other.is_cash_account
          AND (other.dr <> 0 OR other.cr <> 0)
      ),
      manual_rows AS (
        SELECT
          counterpart.transaction_date AS transaction_date,
          counterpart.description AS description,
          counterpart.account_code AS account_code,
          counterpart.account_name AS account_name,
          CASE
            WHEN counterpart.counterpart_total <> 0 THEN
              manual_cash_flow.cash_flow
                * counterpart.counterpart_weight
                / counterpart.counterpart_total
            ELSE 0
          END AS nilai_neto
        FROM manual_counterparts AS counterpart
        JOIN manual_cash_flow
          ON manual_cash_flow.entry_id IS NOT DISTINCT FROM counterpart.entry_id
      )
      SELECT
        tanggal_transaksi,
        keterangan,
        kode_akun_lawan,
        nama_akun_lawan,
        nilai_neto,
        aktivitas_arus_kas
      FROM existing_rows

      UNION ALL

      SELECT
        manual_rows.transaction_date AS tanggal_transaksi,
        manual_rows.description AS keterangan,
        manual_rows.account_code::text AS kode_akun_lawan,
        manual_rows.account_name::text AS nama_akun_lawan,
        manual_rows.nilai_neto::bigint AS nilai_neto,
        '1. Aktivitas Operasional (CFO)' AS aktivitas_arus_kas
      FROM manual_rows
      WHERE manual_rows.nilai_neto <> 0
        AND NOT EXISTS (
          SELECT 1
          FROM existing_rows AS old
          WHERE old.tanggal_transaksi = manual_rows.transaction_date
            AND old.kode_akun_lawan = manual_rows.account_code
            AND old.aktivitas_arus_kas = '1. Aktivitas Operasional (CFO)'
            AND old.nilai_neto = manual_rows.nilai_neto::bigint
        )
    $view$,
    existing_view_definition
  );
END
$migration$;

-- ============================================================================
-- VERIFIKASI setelah migrasi
-- ============================================================================
-- a) Jurnal gaji harus muncul sebagai kas keluar (nilai negatif) di CFO.
--    select aktivitas_arus_kas, nama_akun_lawan, nilai_neto, keterangan
--    from public.view_laporan_arus_kas_final
--    where keterangan ilike '%gaji%'
--    order by tanggal_transaksi desc
--    limit 20;
--
-- b) Tidak boleh ada penggandaan: satu entri jurnal umum hanya sekali.
--    select entry_id, count(distinct description)
--    from public.general_ledger
--    where coalesce(source_type, '') = '' and coalesce(reference_number, '') = ''
--    group by entry_id
--    having count(distinct description) > 1;
-- ============================================================================
