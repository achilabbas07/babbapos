// Dialog QR meja — menampilkan / mengunduh / mencetak QR menuju halaman chat
// pelanggan (`/t/<token>`).
//
// CATATAN PENTING: gambar QR dibuat di SISI FRONTEND dari token meja yang
// PERMANEN (tidak dirotasi). Tidak ada QR yang dibuat/diubah di Supabase — DB
// hanya dipakai untuk menyimpan sesi & pesan chat.
import { useCallback, useEffect, useRef, useState } from "react";
import QRCode from "qrcode";
import { Copy, Download, Loader2, Printer, QrCode } from "lucide-react";
import { toast } from "sonner";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";
import { buildTableChatUrl } from "@/lib/tableChat";

const QR_SIZE = 512;

export const TableQrDialog = ({ table, onClose }) => {
  const [dataUrl, setDataUrl] = useState("");
  const [busy, setBusy] = useState(false);
  const url = table?.token ? buildTableChatUrl(table.token) : "";
  const frameRef = useRef(null);

  useEffect(() => {
    let active = true;
    if (!url) {
      setDataUrl("");
      return undefined;
    }
    setBusy(true);
    QRCode.toDataURL(url, {
      width: QR_SIZE,
      margin: 2,
      errorCorrectionLevel: "M",
      color: { dark: "#111111", light: "#ffffff" },
    })
      .then((value) => { if (active) setDataUrl(value); })
      .catch(() => { if (active) toast.error("Gagal membuat gambar QR."); })
      .finally(() => { if (active) setBusy(false); });
    return () => { active = false; };
  }, [url]);

  const fileName = `qr-meja-${(table?.name || table?.id || "meja").replace(/[^\w-]+/g, "-").toLowerCase()}.png`;

  const download = useCallback(() => {
    if (!dataUrl) return;
    const link = document.createElement("a");
    link.href = dataUrl;
    link.download = fileName;
    document.body.appendChild(link);
    link.click();
    link.remove();
  }, [dataUrl, fileName]);

  const copyLink = useCallback(async () => {
    if (!url) return;
    try {
      await navigator.clipboard.writeText(url);
      toast.success("Tautan chat meja disalin.");
    } catch {
      toast.error("Tidak bisa menyalin tautan. Salin manual dari kolom di bawah.");
    }
  }, [url]);

  const print = useCallback(() => {
    if (!dataUrl) return;
    // Cetak via iframe tersembunyi: tidak menyentuh logika struk/printer thermal
    // yang sudah ada (dialog ini hanya mencetak gambar QR dari browser).
    const frame = frameRef.current;
    if (!frame) return;
    const doc = frame.contentWindow?.document;
    if (!doc) return;
    doc.open();
    doc.write(`<!doctype html><html><head><title>${fileName}</title>
      <style>
        @page { margin: 12mm; }
        body { margin:0; font-family: system-ui, sans-serif; text-align:center; }
        h1 { font-size: 18px; margin: 0 0 4px; }
        p { font-size: 12px; color:#555; margin: 0 0 12px; }
        img { width: 70mm; height: 70mm; }
      </style></head><body>
      <h1>${table?.name || ""}</h1>
      <p>Pindai untuk bantuan cepat &amp; chat meja</p>
      <img src="${dataUrl}" alt="QR ${table?.name || ""}" />
      </body></html>`);
    doc.close();
    frame.contentWindow.focus();
    frame.contentWindow.print();
  }, [dataUrl, fileName, table?.name]);

  return (
    <Dialog open={!!table} onOpenChange={(open) => !open && onClose()}>
      <DialogContent data-testid="table-qr-dialog" className="sm:max-w-md">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <QrCode className="h-5 w-5 text-primary" />
            QR Chat Meja — {table?.name || ""}
          </DialogTitle>
        </DialogHeader>

        <div className="space-y-4">
          <div className="grid place-items-center rounded-2xl border border-border bg-white p-4">
            {busy && <Loader2 className="h-6 w-6 animate-spin text-muted-foreground" />}
            {!busy && dataUrl && (
              <img
                data-testid="table-qr-image"
                src={dataUrl}
                alt={`QR chat ${table?.name || "meja"}`}
                className="h-56 w-56"
              />
            )}
            {!busy && !dataUrl && (
              <p className="py-16 text-sm text-muted-foreground">QR belum tersedia.</p>
            )}
          </div>

          <p className="text-center text-xs text-muted-foreground">
            Tempel QR ini di meja. Pelanggan memindai lalu langsung bisa meminta bantuan.
            Token bersifat permanen — QR tidak perlu diganti.
          </p>

          <p
            data-testid="table-qr-url"
            className="break-all rounded-xl bg-secondary px-3 py-2 font-mono text-[11px] text-muted-foreground"
          >
            {url || "-"}
          </p>

          <div className="grid grid-cols-3 gap-2">
            <Button variant="outline" onClick={copyLink} disabled={!url}>
              <Copy className="h-4 w-4" />Salin
            </Button>
            <Button variant="outline" onClick={download} disabled={!dataUrl}>
              <Download className="h-4 w-4" />Unduh
            </Button>
            <Button onClick={print} disabled={!dataUrl}>
              <Printer className="h-4 w-4" />Cetak
            </Button>
          </div>
        </div>

        <iframe ref={frameRef} title="qr-print-frame" className="hidden" aria-hidden="true" />
      </DialogContent>
    </Dialog>
  );
};
