from pathlib import Path
from dotenv import load_dotenv

ROOT_DIR = Path(__file__).parent
load_dotenv(ROOT_DIR / ".env")
load_dotenv(ROOT_DIR.parent / ".env")

import os  # noqa: E402
from datetime import date, datetime, time, timezone, timedelta  # noqa: E402
from typing import Optional, List  # noqa: E402

import bcrypt  # noqa: E402
import jwt  # noqa: E402
from fastapi import Depends, HTTPException, Request  # noqa: E402
from motor.motor_asyncio import AsyncIOMotorClient  # noqa: E402,F401
from pgdb import PGDatabase  # noqa: E402
from pydantic import AliasChoices, BaseModel, ConfigDict, Field  # noqa: E402
from pymongo import ReturnDocument  # noqa: E402

DATABASE_URL = (
    os.getenv("SUPABASE_POOLER_URL")
    or os.getenv("SUPABASE_DB_URL")
    or os.getenv("DATABASE_URL")
)
if not DATABASE_URL:
    raise RuntimeError(
        "URL database belum disetel. Tambahkan SUPABASE_POOLER_URL atau "
        "SUPABASE_DB_URL ke backend/.env; DATABASE_URL tetap didukung."
    )

db = PGDatabase(DATABASE_URL)
client = db

JWT_ALGORITHM = "HS256"
TOKEN_HOURS = 12
ALL_ROLES = ("admin", "kasir", "waiter")

# Warkop Babba beroperasi di WITA (Asia/Makassar, UTC+8) tanpa DST, sehingga
# offset tetap lebih aman dipakai daripada zoneinfo (tidak butuh paket tzdata
# di Windows/Render). Semua tanggal kalender bisnis memakai zona ini.
WITA = timezone(timedelta(hours=8))
WITA_TZ_NAME = "Asia/Makassar"


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def now_local() -> datetime:
    """Waktu sekarang dalam zona Asia/Makassar (WITA)."""
    return datetime.now(WITA)


def today_local() -> date:
    """Tanggal kalender hari ini menurut WITA (bukan UTC)."""
    return now_local().date()


def local_date_str() -> str:
    """Tanggal hari ini (WITA) dalam format YYYYMMDD untuk penomoran nota."""
    return now_local().strftime("%Y%m%d")


def to_local_date(value) -> date:
    """Konversi ISO string / datetime ke tanggal kalender Asia/Makassar.

    Dipakai saat menurunkan ``entry_date`` jurnal dari timestamp transaksi yang
    tersimpan dalam UTC, agar transaksi dini hari (mis. 00:34 WITA) tidak jatuh
    ke tanggal kalender hari sebelumnya.
    """
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, date):
        return value
    else:
        try:
            dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError:
            raise HTTPException(400, f"Format tanggal tidak valid: {value}")
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(WITA).date()


def to_utc_iso(value: str) -> str:
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise HTTPException(400, f"Format tanggal tidak valid: {value}")
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat()


def now_local_iso() -> str:
    """Waktu sekarang sebagai ISO string ber-offset WITA (``+08:00``).

    Berbeda dari ``now_iso()`` yang mengirim UTC mentah, helper ini dipakai
    untuk kolom ``timestamptz`` pada tabel ``expenses`` agar stempel waktu
    dicatat eksplisit dalam zona Asia/Makassar (WITA, UTC+8).
    """
    return now_local().isoformat()


def to_local_iso(value) -> str:
    """Konversi ISO string / datetime ke ISO string WITA (``+08:00``).

    Dipakai saat mencatat ``expenses.date``: timestamp selalu dikirim dengan
    offset lokal Makassar, bukan UTC mentah maupun waktu naive.

    Input tanpa zona waktu (mis. ``2026-11-12T12:00:00``) dianggap sebagai jam
    dinding lokal WITA, karena pengeluaran dicatat oleh kasir di Makassar.
    Menafsirkannya sebagai UTC justru menggeser stempel waktu 8 jam. String
    yang sudah berzona (``Z`` / ``+00:00`` / ``+08:00``) dikonversi apa adanya
    sehingga instan absolutnya tidak berubah.
    """
    if isinstance(value, datetime):
        dt = value
    else:
        try:
            dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError:
            raise HTTPException(400, f"Format tanggal tidak valid: {value}")
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=WITA)
    return dt.astimezone(WITA).isoformat()


def local_day_start_utc(value: str) -> str:
    """Awal hari kalender WITA (00:00) sebagai ISO UTC.

    Dipakai untuk memfilter kolom ``timestamptz`` (mis. ``purchases.date``,
    ``expenses.date``, ``shifts.openedAt``) memakai tanggal kalender bisnis
    Asia/Makassar, bukan UTC. Menerima ``YYYY-MM-DD`` atau ISO datetime.
    """
    if not value:
        raise HTTPException(400, "Tanggal tidak boleh kosong")
    try:
        if len(value) == 10:
            day = date.fromisoformat(value)
        else:
            day = to_local_date(value)
    except ValueError:
        raise HTTPException(400, f"Format tanggal tidak valid: {value}")
    return datetime.combine(day, time.min, tzinfo=WITA).astimezone(timezone.utc).isoformat()


def local_day_end_utc(value: str) -> str:
    """Awal hari berikutnya (WITA) sebagai ISO UTC — batas atas eksklusif."""
    if not value:
        raise HTTPException(400, "Tanggal tidak boleh kosong")
    try:
        if len(value) == 10:
            day = date.fromisoformat(value)
        else:
            day = to_local_date(value)
    except ValueError:
        raise HTTPException(400, f"Format tanggal tidak valid: {value}")
    return datetime.combine(day + timedelta(days=1), time.min, tzinfo=WITA).astimezone(timezone.utc).isoformat()


def date_range_query(start: Optional[str], end: Optional[str], field: str = "date") -> dict:
    """Bangun filter rentang tanggal (inklusif) untuk kolom ``timestamptz``.

    ``start``/``end`` adalah tanggal kalender WITA (``YYYY-MM-DD``). Bila
    keduanya kosong, hasilnya ``{}`` sehingga perilaku endpoint tidak berubah.
    """
    if not start and not end:
        return {}
    if start and end:
        try:
            start_day = date.fromisoformat(start[:10])
            end_day = date.fromisoformat(end[:10])
        except ValueError:
            raise HTTPException(400, "Format tanggal tidak valid")
        if start_day > end_day:
            raise HTTPException(400, "Tanggal mulai tidak boleh melebihi tanggal akhir")
    rng = {}
    if start:
        rng["$gte"] = local_day_start_utc(start)
    if end:
        rng["$lt"] = local_day_end_utc(end)
    return {field: rng}


def hash_pin(pin: str) -> str:
    return bcrypt.hashpw(pin.encode("utf-8"), bcrypt.gensalt(rounds=10)).decode("utf-8")


def is_hashed(pin: str) -> bool:
    return str(pin or "").startswith("$2")


def verify_pin(pin: str, hashed: str) -> bool:
    if not is_hashed(hashed):
        return False
    try:
        return bcrypt.checkpw(pin.encode("utf-8"), hashed.encode("utf-8"))
    except ValueError:
        return False


def create_token(user_id: str) -> str:
    payload = {"sub": user_id, "type": "access", "exp": datetime.now(timezone.utc) + timedelta(hours=TOKEN_HOURS)}
    return jwt.encode(payload, os.environ["JWT_SECRET"], algorithm=JWT_ALGORITHM)


async def next_id(prefix: str, width: int = 3) -> str:
    if prefix == "CUST":
        seq = await db.next_customer_seq()
    else:
        doc = await db.counters.find_one_and_update(
            {"_id": prefix}, {"$inc": {"seq": 1}}, upsert=True, return_document=ReturnDocument.AFTER
        )
        seq = doc["seq"]
    return f"{prefix}-{seq:0{width}d}"


async def next_counter(prefix: str) -> int:
    """Nilai counter berikutnya untuk sebuah kunci (tanpa format prefix)."""
    doc = await db.counters.find_one_and_update(
        {"_id": prefix}, {"$inc": {"seq": 1}}, upsert=True, return_document=ReturnDocument.AFTER
    )
    return int(doc["seq"])


# Pengaturan periode reset nomor urut pesanan (kolom `queueResetPeriod` pada
# tabel pengaturan `app_profile`). Nilai disimpan sebagai teks agar dapat
# ditambah tanpa migrasi tipe, dan divalidasi ulang di `normalize_*`.
QUEUE_RESET_PERIODS = ("daily", "weekly", "monthly", "yearly")
DEFAULT_QUEUE_RESET_PERIOD = "daily"


def normalize_queue_reset_period(value) -> str:
    """Normalisasi pilihan periode reset nomor urut (default ``daily``)."""
    text = str(value or "").strip().lower()
    return text if text in QUEUE_RESET_PERIODS else DEFAULT_QUEUE_RESET_PERIOD


def queue_reset_period_key(period, now: Optional[datetime] = None) -> str:
    """Kunci periode (kalender WITA) yang membuat nomor urut ulang di batasnya."""
    moment = now or now_local()
    normalized = normalize_queue_reset_period(period)
    if normalized == "weekly":
        iso = moment.isocalendar()
        return f"{iso[0]:04d}W{iso[1]:02d}"
    if normalized == "monthly":
        return moment.strftime("%Y%m")
    if normalized == "yearly":
        return moment.strftime("%Y")
    return moment.strftime("%Y%m%d")


async def next_queue_number(period) -> int:
    """Nomor urut pesanan berikutnya; counter terpisah per periode reset."""
    return await next_counter(f"QUEUE-{queue_reset_period_key(period)}")


async def load_queue_reset_period() -> str:
    """Baca periode reset nomor urut aktif dari tabel pengaturan `app_profile`."""
    try:
        doc = await db.app_profile.find_one({"_id": 1}) or {}
    except Exception:
        return DEFAULT_QUEUE_RESET_PERIOD
    return normalize_queue_reset_period(doc.get("queueResetPeriod"))


class BaseDocument(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)
    id: str = Field(validation_alias=AliasChoices("_id", "id"))

    @classmethod
    def from_mongo(cls, doc: dict):
        return cls.model_validate(doc)

    def to_mongo(self) -> dict:
        data = self.model_dump()
        data["_id"] = data.pop("id")
        return data


class User(BaseDocument):
    name: str
    role: str


class Product(BaseDocument):
    name: str
    category: str
    price: float
    price_ojol: float = 0
    type: str = "both"
    image: str = ""
    inventoryId: Optional[str] = None
    hpp: float = 0


class Table(BaseDocument):
    name: str
    area: str
    status: str = "available"
    orderData: Optional[dict] = None
    open_bill_id: Optional[str] = None
    kind: str = "table"
    x: Optional[int] = None
    y: Optional[int] = None


class Customer(BaseDocument):
    name: str
    wa: str = ""
    email: str = ""
    points: int = 0
    visits: int = 0
    total_spent: float = 0


class InventoryItem(BaseDocument):
    name: str
    type: str
    stock: float = 0
    unit: str
    cost_per_unit: float = 0
    min_stock: float = 0


class Recipe(BaseModel):
    model_config = ConfigDict(extra="ignore")
    productId: str
    inventoryId: str
    qty_needed: float

    @classmethod
    def from_mongo(cls, doc: dict):
        return cls.model_validate(doc)

    def to_mongo(self) -> dict:
        return {"_id": f"{self.productId}:{self.inventoryId}", **self.model_dump()}


class Transaction(BaseDocument):
    date: str
    orderTime: Optional[str] = None
    type: str
    method: str
    tableId: Optional[str] = None
    customerId: Optional[str] = None
    total: float
    items_json: List[dict]
    userId: Optional[str] = None
    cashGiven: float
    waiterName: str = ""
    change: float = 0
    tableName: str = ""
    customerName: str = ""
    userName: str = ""
    shiftId: Optional[str] = None
    waiterId: Optional[str] = None
    subtotal: float = 0
    discount: float = 0
    promoCode: Optional[str] = None
    promoDiscount: float = 0
    pointsRedeemed: int = 0
    pointsDiscount: float = 0
    queueNumber: Optional[str] = None
    payments: List[dict] = Field(default_factory=list)
    # Kunci idempotensi klien (mis. dari antrean offline). Boleh kosong agar
    # transaksi lama / klien lama tetap kompatibel. Kolomnya unik di DB.
    client_request_id: Optional[str] = None
    # Status transaksi. Hanya terisi oleh alur void (`status = "void"`); pada
    # transaksi normal nilainya dikosongkan dari payload tulis sehingga default
    # kolom DB ('paid') yang berlaku (kolom `status` baru ada setelah migrasi
    # `supabase/migrate_transaction_void_columns.sql`).
    status: Optional[str] = None

    def to_mongo(self) -> dict:
        data = super().to_mongo()
        if data["queueNumber"] is not None:
            data["queueNumber"] = str(data["queueNumber"])
        # Jangan sertakan kolom idempotensi saat kosong supaya alur transaksi
        # normal tidak bergantung pada kolom baru ini (kompatibilitas mundur).
        if not data.get("client_request_id"):
            data.pop("client_request_id", None)
        # Kolom `status` juga hanya ditulis oleh alur void; bila kosong, buang
        # dari payload agar checkout normal memakai default DB dan tidak gagal
        # di skema yang belum dimigrasi (kolom belum ada -> ValueError pgdb).
        if data.get("status") is None:
            data.pop("status", None)
        return data


class Purchase(BaseDocument):
    date: str
    supplier: str
    supplier_id: Optional[int] = None
    items_json: List[dict]
    total_cost: float
    metode_pembayaran: str = "cash"
    status_pembayaran: str = "lunas"
    sisa_utang: int = 0
    userId: Optional[str] = None
    userName: str = ""


class Expense(BaseDocument):
    date: str
    category: str
    category_id: Optional[int] = None
    description: str = ""
    amount: float
    userId: Optional[str] = None
    userName: str = ""


class OpenBill(BaseDocument):
    timestamp: str
    type: str
    customerName: str = ""
    total: float
    items_json: List[dict]
    userId: Optional[str] = None
    waiterName: str = ""
    tableId: Optional[str] = None
    customerId: Optional[str] = None
    userName: str = ""
    waiterId: Optional[str] = None
    queueNumber: Optional[str] = None

    def to_mongo(self) -> dict:
        data = super().to_mongo()
        if data["queueNumber"] is not None:
            data["queueNumber"] = str(data["queueNumber"])
        return data


async def get_current_user(request: Request) -> User:
    auth = request.headers.get("Authorization", "")
    if not auth.startswith("Bearer "):
        raise HTTPException(401, "Belum login")
    try:
        payload = jwt.decode(auth[7:], os.environ["JWT_SECRET"], algorithms=[JWT_ALGORITHM])
    except jwt.ExpiredSignatureError:
        raise HTTPException(401, "Sesi berakhir, silakan login ulang")
    except jwt.InvalidTokenError:
        raise HTTPException(401, "Token tidak valid")
    if payload.get("type") != "access":
        raise HTTPException(401, "Token tidak valid")
    doc = await db.users.find_one({"_id": payload["sub"]})
    if not doc:
        raise HTTPException(401, "Pengguna tidak ditemukan")
    return User.from_mongo(doc)


def require_roles(*roles):
    async def dependency(user: User = Depends(get_current_user)) -> User:
        if user.role not in roles:
            raise HTTPException(403, "Akses ditolak untuk peran ini")
        return user

    return dependency


async def recalc_hpp(product_id: str):
    product = await db.products.find_one({"_id": product_id})
    if not product:
        return
    recipes = await db.recipes.find({"productId": product_id}).to_list(None)
    if recipes:
        ids = [r["inventoryId"] for r in recipes]
        inv = {d["_id"]: d async for d in db.inventory.find({"_id": {"$in": ids}})}
        hpp = sum(r["qty_needed"] * inv[r["inventoryId"]]["cost_per_unit"] for r in recipes if r["inventoryId"] in inv)
    elif product.get("inventoryId"):
        inv = await db.inventory.find_one({"_id": product["inventoryId"]})
        if not inv:
            return
        hpp = inv["cost_per_unit"]
    else:
        return
    await db.products.update_one({"_id": product_id}, {"$set": {"hpp": round(hpp, 2)}})


async def recalc_hpp_for_inventory(inventory_id: str):
    pids = set(await db.recipes.distinct("productId", {"inventoryId": inventory_id}))
    pids |= set(await db.products.distinct("_id", {"inventoryId": inventory_id}))
    for pid in pids:
        await recalc_hpp(pid)
