import { useCallback, useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { BookOpen, Download } from "lucide-react";
import { PageHeader, StatCard } from "@/components/PageHeader";
import { api, errMsg, rp, todayStr } from "@/lib/api";
import { FinanceError, FinanceTable, LoadingPanel, Money } from "./FinanceShared";

const CANONICAL_INVENTORY_CODE = "1-10003";
const CANONICAL_INVENTORY_NAME = "Persediaan Bahan Baku";
const OPENING_DIFF_CODE = "3-30000";
const OPENING_DIFF_NAME = "Selisih Penyesuaian Saldo Awal";
const LEGACY_CASH_BANK_NAMES = new Set(["bank", "kas"]);

const normalizeKey = (value) => String(value ?? "").trim().toLowerCase();

const hasNoAccountCode = (code) => {
  const normalized = normalizeKey(code);
  return !normalized || normalized === "-";
};

const isCanonicalInventory = (account) =>
  normalizeKey(account?.account_code) === normalizeKey(CANONICAL_INVENTORY_CODE) ||
  normalizeKey(account?.account_name) === normalizeKey(CANONICAL_INVENTORY_NAME);

const isLegacyUnassignedCashBank = (account) =>
  hasNoAccountCode(account?.account_code) &&
  LEGACY_CASH_BANK_NAMES.has(normalizeKey(account?.account_name));

const numberValue = (value) => {
  const amount = Number(value);
  return Number.isFinite(amount) ? amount : 0;
};

export default function FinanceDashboard() {
  // Satu tanggal acuan "Per Tanggal": neraca adalah posisi saldo kumulatif
  // (ending balance) sejak awal usaha sampai tanggal tersebut, bukan mutasi
  // pada rentang. Jadi hanya perlu satu input tanggal, bukan dua.
  const [asOfDate, setAsOfDate] = useState(() => todayStr());
  const [positionSummary, setPositionSummary] = useState({});
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [pdfError, setPdfError] = useState("");

  const position = useMemo(() => {
    const summary = positionSummary || {};
    const totalAssets = numberValue(summary.total_assets);
    const totalLiabilities = numberValue(summary.total_liabilities);
    const equityAccounts = numberValue(summary.equity_accounts);
    const netProfit = numberValue(summary.net_profit);
    const totalEquity = numberValue(summary.total_equity ?? equityAccounts + netProfit);
    const totalLiabilitiesEquity = numberValue(
      summary.total_liabilities_equity ?? totalLiabilities + totalEquity,
    );
    return {
      hasPosition: Object.keys(summary).length > 0,
      cashBank: numberValue(summary.cash_bank),
      inventory: numberValue(summary.inventory),
      totalAssets,
      totalLiabilities,
      equityAccounts,
      hpp: numberValue(summary.hpp),
      totalExpense: numberValue(summary.total_expense),
      netProfit,
      totalEquity,
      totalLiabilitiesEquity,
      difference: numberValue(summary.difference ?? totalAssets - totalLiabilitiesEquity),
    };
  }, [positionSummary]);

  const legacyCashBankAdjustment = useMemo(() => {
    const accounts = Array.isArray(positionSummary?.accounts) ? positionSummary.accounts : [];
    return accounts
      .filter((account) => account.account_type === "asset" && isLegacyUnassignedCashBank(account))
      .reduce((total, account) => total + numberValue(account.balance), 0);
  }, [positionSummary]);

  const assetAccounts = useMemo(() => {
    const rawAssets = (Array.isArray(positionSummary?.accounts) ? positionSummary.accounts : [])
      .filter((account) => account.account_type === "asset" && !isLegacyUnassignedCashBank(account));

    const mergedMap = new Map();
    const order = [];

    for (const account of rawAssets) {
      const asInventory = isCanonicalInventory(account);
      const code = asInventory
        ? CANONICAL_INVENTORY_CODE
        : String(account.account_code ?? "").trim();
      const name = asInventory
        ? CANONICAL_INVENTORY_NAME
        : String(account.account_name ?? "").trim();
      const groupKey = asInventory
        ? `code:${normalizeKey(CANONICAL_INVENTORY_CODE)}`
        : code && code !== "-"
          ? `code:${normalizeKey(code)}`
          : `name:${normalizeKey(name)}`;

      if (!mergedMap.has(groupKey)) {
        mergedMap.set(groupKey, {
          ...account,
          account_code: code || "-",
          account_name: name || "-",
          balance: numberValue(account.balance),
        });
        order.push(groupKey);
      } else {
        const current = mergedMap.get(groupKey);
        current.balance += numberValue(account.balance);
        if ((!current.account_code || current.account_code === "-") && code && code !== "-") {
          current.account_code = code;
        }
      }
    }

    return order.map((key) => mergedMap.get(key));
  }, [positionSummary]);

  const liabilityEquityAccounts = useMemo(() => {
    const accounts = Array.isArray(positionSummary?.accounts) ? positionSummary.accounts : [];
    const filtered = accounts
      .filter((account) => account.account_type === "liability" || account.account_type === "equity")
      .map((account) => {
        const isOpeningDiff =
          normalizeKey(account.account_code) === normalizeKey(OPENING_DIFF_CODE) ||
          normalizeKey(account.account_name) === normalizeKey(OPENING_DIFF_NAME);
        if (!isOpeningDiff) return account;
        return {
          ...account,
          balance: numberValue(account.balance) + legacyCashBankAdjustment,
        };
      });

    const hasOpeningDiff = filtered.some(
      (account) =>
        normalizeKey(account.account_code) === normalizeKey(OPENING_DIFF_CODE) ||
        normalizeKey(account.account_name) === normalizeKey(OPENING_DIFF_NAME),
    );

    if (!hasOpeningDiff && legacyCashBankAdjustment !== 0) {
      filtered.push({
        account_code: OPENING_DIFF_CODE,
        account_name: OPENING_DIFF_NAME,
        account_type: "equity",
        balance: legacyCashBankAdjustment,
      });
    }

    return filtered.sort((left, right) =>
      String(left.account_code || "").localeCompare(String(right.account_code || "")),
    );
  }, [positionSummary, legacyCashBankAdjustment]);

  const loadDashboard = useCallback(async () => {
    setError("");
    setPdfError("");
    setLoading(true);
    try {
      const { data } = await api.get("/v1/finance/position-summary", { params: { as_of_date: asOfDate } });
      const payload = data?.data ?? data;
      setPositionSummary(payload && typeof payload === "object" ? payload : {});
    } catch (requestError) {
      setPositionSummary({});
      setError(errMsg(requestError));
    } finally {
      setLoading(false);
    }
  }, [asOfDate]);

  useEffect(() => { loadDashboard(); }, [loadDashboard]);

  const handleDownloadPdf = async () => {
    setPdfError("");
    try {
      const { downloadFinancePositionPDF } = await import("@/lib/financePositionPdf");
      downloadFinancePositionPDF({
        position: {
          cash_bank: position.cashBank,
          inventory: position.inventory,
          total_assets: position.totalAssets,
          total_liabilities: position.totalLiabilities,
          equity_accounts: position.equityAccounts,
          hpp: position.hpp,
          total_expense: position.totalExpense,
          net_profit: position.netProfit,
          total_equity: position.totalEquity,
          total_liabilities_equity: position.totalLiabilitiesEquity,
          difference: position.difference,
        },
        assetAccounts,
        liabilityEquityAccounts,
        asOfDate,
      });
    } catch (pdfGenerationError) {
      setPdfError(pdfGenerationError?.message || "Gagal membuat dokumen PDF. Silakan coba lagi.");
    }
  };

  return (
    <div>
      <PageHeader title="Laporan Posisi Keuangan (Neraca)" subtitle="Posisi saldo akhir kumulatif kas, aset, liabilitas, dan ekuitas sejak awal usaha hingga tanggal acuan terpilih.">
        <Link
          to="/admin/jurnal"
          data-testid="neraca-journal-link"
          className="inline-flex h-10 items-center gap-2 rounded-lg border border-border bg-card px-4 text-sm font-semibold hover:border-primary"
        >
          <BookOpen className="h-4 w-4" /> Jurnal Transaksi
        </Link>
        <button type="button" onClick={loadDashboard} className="h-10 rounded-lg border border-border bg-card px-4 text-sm font-medium hover:border-primary">Perbarui</button>
        <button type="button" onClick={handleDownloadPdf} className="flex h-10 items-center gap-2 rounded-lg bg-primary px-4 text-sm font-semibold text-primary-foreground hover:bg-primary/90">
          <Download className="h-4 w-4" /> Download PDF
        </button>
      </PageHeader>
      <section className="mb-6 flex flex-wrap items-end gap-4 rounded-2xl border border-border bg-white p-5 shadow-sm">
        <label className="grid gap-1.5 text-sm font-medium">
          Per Tanggal
          <input
            type="date"
            data-testid="neraca-as-of-date"
            value={asOfDate}
            onChange={(event) => setAsOfDate(event.target.value)}
            className="h-10 rounded-lg border border-border bg-background px-3"
          />
        </label>
        <p className="pb-2 text-sm text-muted-foreground">
          Neraca menampilkan saldo kumulatif sejak awal usaha sampai tanggal acuan.
        </p>
      </section>
      {error && <div className="mb-5"><FinanceError message={error} onRetry={loadDashboard} /></div>}
      {pdfError && <div className="mb-4"><FinanceError message={pdfError} /></div>}
      {loading ? <LoadingPanel /> : (
        <>
          <div className="mb-6 grid gap-4 sm:grid-cols-2 xl:grid-cols-5">
            <StatCard label="Total Kas & Bank" value={rp(position.cashBank)} />
            <StatCard label="Total Aset" value={rp(position.totalAssets)} />
            <StatCard label="Persediaan" value={rp(position.inventory)} />
            <StatCard label="Total Liabilitas & Ekuitas" value={rp(position.totalLiabilitiesEquity)} />
            <StatCard label="Laba Berjalan (Kumulatif)" value={rp(position.netProfit)} />
          </div>
          {position.hasPosition && (
            <section className="mb-6 grid gap-4 rounded-2xl border border-white bg-white p-5 shadow-sm sm:grid-cols-2 xl:grid-cols-3">
              <div>
                <p className="text-xs uppercase tracking-[0.18em] text-muted-foreground">Total Liabilitas</p>
                <p className="mt-2 font-mono text-xl font-semibold">{rp(position.totalLiabilities)}</p>
              </div>
              <div>
                <p className="text-xs uppercase tracking-[0.18em] text-muted-foreground">Ekuitas (Akun Modal)</p>
                <p className="mt-2 font-mono text-xl font-semibold">{rp(position.equityAccounts)}</p>
              </div>
              <div>
                <p className="text-xs uppercase tracking-[0.18em] text-muted-foreground">Laba Berjalan (Kumulatif)</p>
                <p className="mt-2 font-mono text-xl font-semibold">{rp(position.netProfit)}</p>
              </div>
              <div>
                <p className="text-xs uppercase tracking-[0.18em] text-muted-foreground">Total Pendapatan (Kumulatif)</p>
                <p className="mt-2 font-mono text-xl font-semibold">{rp(position.netProfit + position.hpp + position.totalExpense)}</p>
              </div>
              <div>
                <p className="text-xs uppercase tracking-[0.18em] text-muted-foreground">Harga Pokok Penjualan (HPP)</p>
                <p className="mt-2 font-mono text-xl font-semibold">{rp(position.hpp)}</p>
              </div>
              <div>
                <p className="text-xs uppercase tracking-[0.18em] text-muted-foreground">Total Beban Operasional</p>
                <p className="mt-2 font-mono text-xl font-semibold">{rp(position.totalExpense)}</p>
              </div>
              <div className="sm:col-span-2 xl:col-span-3">
                <p className="text-xs uppercase tracking-[0.18em] text-muted-foreground">Status Keseimbangan</p>
                <p className={`mt-2 text-sm font-semibold ${Math.abs(position.difference) < 0.5 ? "text-emerald-600" : "text-destructive"}`}>
                  {Math.abs(position.difference) < 0.5 ? "Seimbang (Aset = Liabilitas + Ekuitas)" : `Selisih ${rp(position.difference)}`}
                </p>
              </div>
            </section>
          )}
          <div className="grid items-start gap-4 xl:grid-cols-2">
            <section className="rounded-2xl border border-border bg-white p-5 shadow-sm">
              <h2 className="mb-4 text-base font-semibold">Rincian Aset</h2>
              <FinanceTable
                rows={assetAccounts}
                emptyText="Belum ada saldo aset tercatat hingga tanggal ini."
                columns={[
                  { key: "account_code", label: "Kode akun" },
                  { key: "account_name", label: "Nama akun" },
                  { key: "balance", label: "Saldo akhir", className: "text-right whitespace-nowrap", render: (row) => <Money value={row.balance} /> },
                ]}
              />
            </section>

            <section className="rounded-2xl border border-border bg-white p-5 shadow-sm">
              <h2 className="mb-4 text-base font-semibold">Rincian Liabilitas & Ekuitas</h2>
              <FinanceTable
                rows={liabilityEquityAccounts}
                emptyText="Belum ada saldo liabilitas atau ekuitas tercatat hingga tanggal ini."
                columns={[
                  { key: "account_code", label: "Kode akun" },
                  { key: "account_name", label: "Nama akun" },
                  { key: "account_type", label: "Kelompok", render: (row) => ({ liability: "Liabilitas", equity: "Ekuitas" }[row.account_type] || row.account_type) },
                  { key: "balance", label: "Saldo akhir", className: "text-right whitespace-nowrap", render: (row) => <Money value={row.balance} /> },
                ]}
              />
            </section>
          </div>
        </>
      )}
    </div>
  );
}