import { Printer } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { flushSync } from "react-dom";
import { toast } from "sonner";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { api, fmtDate, itemName, rp } from "@/lib/api";
import { printBluetoothReceipt, printerTypeForDocType } from "@/lib/bluetoothThermalPrinter";
import { useProfile } from "@/context/ProfileContext";
import { BrandLogo } from "@/components/BrandLogo";
import { buildPaidReceiptLines, incrementPrintCount, printCountKey, readPrintCount, wrapPrintText } from "@/lib/thermalPrint";
import { ReceiptActivityHistory } from "@/components/ReceiptActivityHistory";

export const PrintHeader = ({ profile: override, testid }) => {
  const ctx = useProfile().profile;
  const profile = override || ctx;
  return (
    <div className="flex flex-col items-center gap-1 text-center">
      <BrandLogo url={profile.logo_url} className="h-12 w-12" iconClass="h-6 w-6" testid={`${testid}-logo`} />
      <p data-testid={`${testid}-name`} className="mt-1 font-bold">{profile.app_name || "Kedai POS"}</p>
      {profile.address && <p data-testid={`${testid}-address`} className="whitespace-pre-line text-xs text-muted-foreground">{profile.address}</p>}
      {profile.phone && <p data-testid={`${testid}-phone`} className="text-xs text-muted-foreground">Telp. {profile.phone}</p>}
    </div>
  );
};

export const PrintFooter = ({ profile: override, paid }) => {
  const ctx = useProfile().profile;
  const profile = override || ctx;
  if (!profile.additional_info && !paid) return null;
  return (
    <div data-testid="print-footer" className="space-y-1 border-t border-dashed border-border pt-3 text-center text-xs">
      {profile.additional_info && <p data-testid="print-footer-info" className="whitespace-pre-line text-muted-foreground">{profile.additional_info}</p>}
      {paid && <p data-testid="print-footer-thanks" className="font-semibold">Terima Kasih Atas Kunjungan Anda</p>}
    </div>
  );
};

const ThermalBusinessHeader = ({ testid }) => {
  const { profile } = useProfile();
  const lines = [
    ...wrapPrintText(profile.app_name || "Kedai POS"),
    ...(profile.address ? wrapPrintText(profile.address) : []),
    ...(profile.phone ? wrapPrintText(`Telp. ${profile.phone}`) : []),
  ];
  return (
    <div className="flex flex-col items-center text-center">
      <BrandLogo url={profile.logo_url} className="h-12 w-12" iconClass="h-6 w-6" testid={`${testid}-logo`} />
      <pre data-testid={testid} className="thermal-lines mt-1 font-bold">{lines.join("\n")}</pre>
    </div>
  );
};

export const ReceiptDialog = ({ trx, onClose, autoPrint = false }) => {
  const { profile } = useProfile();
  const [, setPrintRevision] = useState(0);
  const [printing, setPrinting] = useState(false);
  // Dipakai untuk "Cetak Struk Otomatis (Kasir)": cetak sekali per transaksi
  // begitu struk muncul, tanpa mengubah fungsi cetak yang sudah berjalan.
  const autoPrintedRef = useRef(null);
  // Saldo poin terbaru pelanggan (best-effort) untuk ditampilkan di struk. Bila
  // gagal diambil, bagian ini dilewati tanpa mengganggu alur pembayaran.
  const [customerBalance, setCustomerBalance] = useState({ customerId: null, points: null });
  const [customerPointsError, setCustomerPointsError] = useState(null);
  const pointsLookupRef = useRef({ customerId: null, promise: null, status: "idle" });
  const printKey = printCountKey("receipt", trx?.id);
  const printCount = readPrintCount(printKey);
  const dateText = trx ? fmtDate(trx.orderTime || trx.createdAt || trx.date) : "";
  // Transaksi void: tampilkan penanda VOID (bukan "LUNAS") + alasan bila ada.
  const voided = String(trx?.status || "").trim().toLowerCase() === "void";
  const voidReason = trx?.voidReason == null ? "" : String(trx.voidReason).trim();

  useEffect(() => {
    const customerId = trx?.customerId;
    if (!customerId) {
      setCustomerBalance({ customerId: null, points: null });
      setCustomerPointsError(null);
      pointsLookupRef.current = { customerId: null, promise: null, status: "idle" };
      return undefined;
    }
    let cancelled = false;
    const receiptPoints = trx.customerPoints == null ? null : Number(trx.customerPoints);
    setCustomerBalance({
      customerId,
      points: Number.isFinite(receiptPoints) ? receiptPoints : null,
    });
    setCustomerPointsError(null);
    const lookup = { customerId, promise: null, status: "pending" };
    lookup.promise = api.get(`/customers/${customerId}`).then(({ data }) => {
      const points = data?.points == null ? null : Number(data.points);
      const latestPoints = Number.isFinite(points) ? points : null;
      lookup.status = "resolved";
      if (!cancelled) {
        setCustomerBalance({ customerId, points: latestPoints });
        setCustomerPointsError(null);
      }
      return latestPoints;
    }).catch((error) => {
      lookup.status = "rejected";
      if (!cancelled) setCustomerPointsError({ customerId, error });
      return null;
    });
    pointsLookupRef.current = lookup;
    return () => { cancelled = true; };
  }, [trx?.customerId, trx?.customerPoints]);

  const customerPoints = trx?.customerId && customerBalance.customerId === trx.customerId
    ? customerBalance.points
    : (trx?.customerPoints == null || !Number.isFinite(Number(trx.customerPoints)) ? null : Number(trx.customerPoints));

  const resolveCustomerPoints = async () => {
    if (!trx?.customerId) return null;
    const lookup = pointsLookupRef.current;
    if (lookup.customerId !== trx.customerId || !lookup.promise) return customerPoints;
    const points = await lookup.promise;
    if (lookup.status === "rejected") {
      toast.error("Saldo poin pelanggan gagal dimuat; struk tetap dicetak tanpa saldo terbaru.");
    }
    return points ?? customerPoints;
  };

  const lines = trx ? buildPaidReceiptLines({
    trx,
    printCount,
    dateText,
    paidAtText: fmtDate(trx.paidAt || trx.date),
    currency: rp,
    itemName,
    customerPoints,
  }) : [];

  const handlePrint = async () => {
    setPrinting(true);
    try {
      const pointsForPrint = await resolveCustomerPoints();
      await printBluetoothReceipt(
        "payment",
        {
          id: trx.id,
          isDuplicate: printCount > 0 || Number(trx.print_count) > 0,
          time: dateText,
          orderTime: dateText,
          paidAt: fmtDate(trx.paidAt || trx.date),
          paymentMethod: trx.method,
          payments: trx.payments,
          queueNumber: trx.queueNumber == null ? null : String(trx.queueNumber),
          waiter: trx.waiterName || trx.userName || trx.userId || "-",
          cashier: trx.userName || trx.userId || "-",
          customerName: trx.customerName,
          tableName: trx.tableName,
          items: (trx.items_json || []).map((item) => ({
            ...item,
            name: itemName(item),
          })),
          subtotal: trx.subtotal,
          total: trx.total,
          cashGiven: trx.cashGiven,
          totalPaid: trx.totalPaid,
          change: trx.change,
          promoCode: trx.promoCode,
          promoDiscount: trx.promoDiscount,
          pointsRedeemed: trx.pointsRedeemed,
          pointsDiscount: trx.pointsDiscount,
          customerId: trx.customerId,
          customerPoints: pointsForPrint,
          platform: trx.platform,
          profile: {
            nama_usaha: profile.app_name,
            alamat: profile.address,
            kota: profile.city,
            telepon: profile.phone,
            logo_url: profile.logo_url,
          },
        },
        { printerType: printerTypeForDocType("payment") },
      );
      const count = incrementPrintCount(printKey);
      flushSync(() => setPrintRevision(count));
    } catch (error) {
      toast.error(error?.message || "Struk gagal dicetak melalui Bluetooth.");
    } finally {
      setPrinting(false);
    }
  };

  // Cetak struk otomatis (bila diaktifkan di Profil Usaha). Memakai ulang
  // handlePrint yang sama dengan tombol manual, jadi alur cetak tidak berubah.
  useEffect(() => {
    if (!autoPrint || !trx?.id || printing) return;
    if (autoPrintedRef.current === trx.id) return;
    autoPrintedRef.current = trx.id;
    handlePrint();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [autoPrint, trx?.id]);

  return (
    <Dialog open={!!trx} onOpenChange={(o) => !o && onClose()}>
      <DialogContent data-testid="receipt-dialog" className="max-h-[90dvh] overflow-y-auto sm:max-w-sm">
        <DialogHeader><DialogTitle>{voided ? "Struk Void" : "Struk Pembayaran"}</DialogTitle></DialogHeader>
        {trx && (
          <>
            {voided && (
              <div data-testid="receipt-void-notice" className="rounded-lg border border-destructive/40 bg-destructive/10 px-3 py-2 text-center text-sm font-semibold text-destructive">
                VOID{voidReason ? ` — ${voidReason}` : ""}
              </div>
            )}
            <div className="print-area thermal-print-area space-y-3 text-sm">
              <ThermalBusinessHeader testid="receipt-header" />
              <pre data-testid="receipt-template" className="thermal-lines">{lines.join("\n")}</pre>
              <button
                data-testid="receipt-print-button"
                type="button"
                onClick={handlePrint}
                disabled={printing}
                className="no-print flex h-11 w-full items-center justify-center gap-2 rounded-xl border border-border font-medium hover:border-primary"
              >
                <Printer className="h-4 w-4" /> {printing ? "Mencetak..." : "Cetak Struk"}
              </button>
            </div>
            <ReceiptActivityHistory trx={trx} />
            {customerPointsError?.customerId === trx.customerId && (
              <p data-testid="receipt-points-error" className="no-print text-xs text-amber-700">
                Saldo poin terbaru tidak tersedia. Struk tetap dapat dicetak menggunakan saldo yang tersedia.
              </p>
            )}
          </>
        )}
      </DialogContent>
    </Dialog>
  );
};
