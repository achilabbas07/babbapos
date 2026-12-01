-- Periode reset nomor urut pesanan (Harian/Mingguan/Bulanan/Tahunan).
--
-- Nilai disimpan pada tabel pengaturan `app_profile` (id = 1), BUKAN pada tabel
-- transaksional POS. Nilai yang sah: 'daily', 'weekly', 'monthly', 'yearly'.
-- Default 'daily' agar perilaku lama (reset tiap hari) tetap dipertahankan bila
-- kolom ini belum pernah diisi.
--
-- Penomoran sendiri memakai tabel `counters` dengan kunci `QUEUE-<kunci periode>`
-- (lihat `backend/core.py`), sehingga tidak ada data nomor yang perlu dihapus
-- saat periode berganti.
--
-- Safe to run more than once.

BEGIN;

ALTER TABLE public.app_profile
  ADD COLUMN IF NOT EXISTS "queueResetPeriod" text NOT NULL DEFAULT 'daily';

COMMIT;
