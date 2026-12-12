from core import (  # noqa: I001
    ALL_ROLES, Customer, Expense, InventoryItem, OpenBill, Product, Purchase, Recipe, Table, Transaction, User,
    client, create_token, date_range_query, db, hash_pin, local_date_str, next_id, now_iso, now_local_iso, recalc_hpp, recalc_hpp_for_inventory,
    require_roles, to_local_date, to_local_iso, to_utc_iso, today_local, verify_pin, get_current_user,
    load_queue_reset_period, next_queue_number, normalize_queue_reset_period,
)
from seed import seed_all
from shifts import router as shifts_router, get_open_shift
from targets import router as targets_router, log_order_diff, resolve_waiter
from discounts import router as discounts_router, promo_discount, points_discount, resolve_checkout_amounts
from routers.coa import router as coa_router
from reports import router as reports_router
from chat import router as chat_router
from journal_report import router as journal_report_router
from closing_book import router as closing_book_router
from variants import (
    router as variants_router,
    load_variants,
    check_materials,
    consume_checkout_stock,
    restore_checkout_stock,
    log_inventory_movements,
    inventory_stock_snapshot,
    log_purchase_stock_movements,
    product_num,
    variant_stock_by_product,
    variant_hpp,
)
from finance import (
    account_type_from_category,
    ACCOUNT_BEBAN_SELISIH_STOK_ID,
    ACCOUNT_PERSEDIAAN_BAHAN_ID,
    checkout_cash_amounts,
    checkout_journal_account_codes,
    checkout_journal_lines,
    debt_payment_lines,
    exclude_void_transactions,
    expense_account_codes,
    expense_lines,
    get_account_balances,
    get_cash_bank_accounts,
    get_cash_bank_balances,
    get_dashboard_neraca_kas,
    get_chart_of_accounts,
    get_financial_position_summary,
    get_funding_account_balance,
    get_laporan_arus_kas,
    get_profit_and_loss_report,
    get_recent_finance_transactions,
    legacy_checkout_journal_entries,
    normalize_payment_method,
    normalize_checkout_payments,
    primary_checkout_method,
    post_cash_expense_journal,
    post_checkout_journal_entries,
    post_debt_payment_journal,
    post_hpp_checkout,
    post_finance_source,
    post_purchase_journal,
    purchase_journal_lines,
    resolve_expense_account_code,
    reverse_checkout_journal_entries,
    transaction_account_codes,
    transaction_lines,
)

import logging
import asyncpg
import sys
import traceback
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, List, Literal, Optional, Tuple
from uuid import UUID, uuid4

from fastapi import APIRouter, BackgroundTasks, Body, Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from starlette.middleware.cors import CORSMiddleware
import os

app = FastAPI(title="F&B POS API")
api = APIRouter(prefix="/api")
logger = logging.getLogger(__name__)

ADMIN = require_roles("admin")
STAFF = require_roles("admin", "kasir")
CUSTOMER_STAFF = require_roles("admin", "kasir", "waiter")
ANY = require_roles(*ALL_ROLES)


# ---------- Input schemas ----------
class LoginIn(BaseModel):
    userId: str = Field(min_length=1)
    pin: str = Field(pattern=r"^\d{4,6}$")


class NameLoginIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    pin: str = Field(pattern=r"^\d{4,6}$")


class UserIn(BaseModel):
    name: str = Field(min_length=1)
    role: Literal["admin", "kasir", "waiter"]
    pin: Optional[str] = Field(None, pattern=r"^\d{4,6}$")


ORDER_TYPES = Literal["Dine In", "Takeaway", "Walk In", "Ojek Online"]
DIRECT_PAY_TYPES = ("Walk In", "Ojek Online")

# Markup harga Ojol global (persen) untuk menu ber-varian. Persentase tunggal ini
# berlaku otomatis di kanal "Ojek Online" tanpa input per item dan TANPA kolom/tabel
# baru (tidak mengubah struktur database). Varian yang belum punya harga Ojol khusus
# memakai harga reguler varian dikali faktor markup ini (harga reguler * (1 + %/100)).
OJOL_MARKUP_PERCENT = 20


class ProductIn(BaseModel):
    name: str = Field(min_length=1)
    category: str = Field(min_length=1)
    price: float = Field(ge=0)
    price_ojol: float = Field(0, ge=0)
    type: Literal["dine_in", "takeaway", "both"] = "both"
    image: str = ""
    inventoryId: Optional[str] = None
    hpp: float = Field(0, ge=0)


class RecipeLine(BaseModel):
    inventoryId: str
    qty_needed: float = Field(gt=0)


class TableIn(BaseModel):
    name: str = Field(min_length=1)
    area: str = Field(min_length=1)
    kind: Literal["table", "fixture"] = "table"


class TableLayoutItem(BaseModel):
    id: str
    x: int = Field(ge=0, le=60)
    y: int = Field(ge=0, le=60)


class PinIn(BaseModel):
    pin: str = Field(pattern=r"^\d{4,6}$")


class JournalLineIn(BaseModel):
    accountName: str = Field(min_length=1, max_length=160)
    accountCode: Optional[str] = Field(None, min_length=1, max_length=32)
    accountType: Literal["asset", "liability", "equity", "revenue", "expense"]
    debit: Decimal = Field(default=Decimal("0"), ge=0, max_digits=16, decimal_places=2)
    credit: Decimal = Field(default=Decimal("0"), ge=0, max_digits=16, decimal_places=2)

    @model_validator(mode="after")
    def validate_line(self):
        if not self.accountName.strip():
            raise ValueError("Nama akun wajib diisi.")
        if (self.debit > 0) == (self.credit > 0):
            raise ValueError("Setiap baris jurnal harus memiliki debit atau kredit, bukan keduanya.")
        return self


class JournalIn(BaseModel):
    date: date
    description: str = Field(min_length=1, max_length=240)
    lines: List[JournalLineIn] = Field(min_length=2)

    @model_validator(mode="after")
    def validate_journal(self):
        if not self.description.strip():
            raise ValueError("Keterangan jurnal wajib diisi.")
        if sum((line.debit for line in self.lines), Decimal("0")) != sum(
            (line.credit for line in self.lines), Decimal("0")
        ):
            raise ValueError("Total debit harus sama dengan total kredit.")
        return self


class MergeIn(BaseModel):
    sourceBillId: str


class MoveIn(BaseModel):
    tableId: str


class VoidIn(BaseModel):
    adminPin: Optional[str] = None
    reason: str = ""


class VoidTransactionIn(BaseModel):
    adminPin: str
    reason: str


class TableStatusIn(BaseModel):
    status: Literal["available", "reserved"]


class CustomerIn(BaseModel):
    name: str = Field(min_length=1)
    wa: str = ""
    email: str = ""


class InventoryIn(BaseModel):
    name: str = Field(min_length=1)
    type: str = Field(min_length=1)
    stock: float = Field(0, ge=0)
    unit: str = Field(min_length=1)
    cost_per_unit: float = Field(ge=0)
    min_stock: float = Field(0, ge=0)


class StockOpnameItemIn(BaseModel):
    item_id: str = Field(min_length=1, max_length=100)
    physical_qty: Decimal = Field(ge=0, max_digits=14, decimal_places=3)
    notes: str = Field(default="", max_length=500)

    @field_validator("item_id")
    @classmethod
    def strip_item_id(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("ID bahan wajib diisi.")
        return value

    @field_validator("notes")
    @classmethod
    def strip_notes(cls, value: str) -> str:
        return value.strip()


class OrderItemIn(BaseModel):
    id: Optional[str] = None
    is_printed: bool = False
    productId: str
    qty: int = Field(gt=0)
    notes: str = ""
    variantId: Optional[int] = None
    # Atribusi pelayan per baris item. Diisi saat item dibuat sehingga batch
    # order lama tetap tercatat atas nama pelayan aslinya meskipun pelayan bill
    # diganti ketika melakukan "tambah order" setelah over shift.
    waiterId: Optional[str] = None
    waiterName: str = ""


class OpenBillIn(BaseModel):
    queueNumber: Optional[int] = None
    type: ORDER_TYPES
    tableId: Optional[str] = None
    customerId: Optional[str] = None
    customerName: str = ""
    waiterName: str = ""
    items: List[OrderItemIn] = Field(min_length=1)
    adminPin: Optional[str] = None
    waiterId: Optional[str] = None


class PaymentIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    method: Literal["Cash", "QRIS", "Card", "Debit"]
    amount: float = Field(gt=0)

    @field_validator("method", mode="before")
    @classmethod
    def normalize_payment(cls, value):
        return normalize_payment_method(value)


class TransactionIn(OpenBillIn):
    method: Literal["Cash", "QRIS", "Card", "Debit"]
    cashGiven: float = Field(0, ge=0)
    payments: List[PaymentIn] = Field(default_factory=list)
    openBillId: Optional[str] = None
    partial: bool = False
    promoCode: Optional[str] = None
    redeemPoints: bool = False
    discountPin: Optional[str] = None
    # Kunci idempotensi opsional dari klien (mis. antrean offline). Bila diisi,
    # permintaan ulang dengan nilai sama tidak membuat transaksi baru.
    client_request_id: Optional[str] = None

    @field_validator("method", mode="before")
    @classmethod
    def normalize_payment_method(cls, value):
        return normalize_payment_method(value)


class PurchaseItemIn(BaseModel):
    inventoryId: str
    qty: float = Field(gt=0)
    cost_per_unit: float = Field(ge=0)


class PurchaseIn(BaseModel):
    date: Optional[str] = None
    supplier_id: int = Field(gt=0)
    items: List[PurchaseItemIn] = Field(min_length=1)
    metode_pembayaran: Literal["cash", "credit"] = "cash"
    sumber_dana_akun: Optional[str] = Field(None, min_length=1, max_length=32)
    discount_amount: float = Field(0, ge=0)

    @model_validator(mode="after")
    def require_funding_account_for_cash(self):
        if self.metode_pembayaran == "cash" and self.sumber_dana_akun is None:
            raise ValueError("Sumber dana wajib dipilih untuk pembelian tunai.")
        return self


class DebtPaymentIn(BaseModel):
    purchase_id: str = Field(min_length=1)
    amount: int = Field(gt=0)
    sumber_dana_akun: str = Field(min_length=1, max_length=32)


class SupplierPaymentIn(BaseModel):
    purchase_id: str = Field(min_length=1)
    sumber_dana_akun: str = Field(min_length=1, max_length=32)
    jumlah_bayar: float = Field(gt=0)


class SupplierIn(BaseModel):
    nama_supplier: str = Field(min_length=1, max_length=200)
    kontak_person: Optional[str] = Field(None, max_length=200)
    nomor_telp: Optional[str] = Field(None, max_length=50)
    alamat: Optional[str] = None

    @field_validator("nama_supplier", mode="before")
    @classmethod
    def strip_nama_supplier(cls, value):
        if isinstance(value, str):
            return value.strip()
        return value


class ExpenseIn(BaseModel):
    date: Optional[str] = None
    category_id: int
    description: str = ""
    amount: float = Field(gt=0)


# ---------- Helpers ----------
async def get_or_404(coll: str, doc_id: str, label: str) -> dict:
    doc = await db[coll].find_one({"_id": doc_id})
    if not doc:
        raise HTTPException(404, f"{label} {doc_id} tidak ditemukan")
    return doc


def unit_price(p: Product, order_type: str) -> float:
    return p.price_ojol if order_type == "Ojek Online" and p.price_ojol > 0 else p.price


def ojol_variant_unit_price(regular_price: float, price_ojol: float, markup_percent: float, extra: float = 0.0) -> float:
    """Harga Ojol satu porsi untuk menu ber-varian dari harga reguler + markup global.

        - Bila produk sudah punya ``price_ojol`` (> 0), harga Ojol khusus itu tetap
            diutamakan (ditambah surcharge varian ``extra``) tanpa markup tambahan.
    - Selain itu harga Ojol dihitung on-the-fly: ``regular_price * (1 + markup/100)``.

    ``regular_price`` sebaiknya sudah termasuk ``additional_price`` varian.
    """
    if price_ojol and price_ojol > 0:
                return float(price_ojol) + float(extra)
    return float(regular_price) * (1 + float(markup_percent or 0) / 100.0)


async def build_items(items: List[OrderItemIn], order_type: str, ojol_markup: Optional[float] = None):
    # Konfigurasi markup dibaca saat request dari pengaturan `app_profile`
    # (dapat diubah dari halaman Produk & Resep), dengan fallback env/konstanta.
    if ojol_markup is None:
        ojol_markup = await load_ojol_markup_percent()
    ids = list({i.productId for i in items})
    prods = {d["_id"]: Product.from_mongo(d) async for d in db.products.find({"_id": {"$in": ids}})}
    vids = list({i.variantId for i in items if i.variantId is not None})
    variants = await load_variants(vids)
    v_hpp = await variant_hpp(vids)
    out = []
    for i in items:
        p = prods.get(i.productId)
        if not p:
            raise HTTPException(404, f"Produk {i.productId} tidak ditemukan")
        v = variants.get(i.variantId) if i.variantId is not None else None
        if i.variantId is not None and (not v or product_num(v["product_id"]) != product_num(p.id)):
            raise HTTPException(400, f"Varian #{i.variantId} tidak cocok untuk {p.name}")
        extra = float(v.get("additional_price") or 0) if v else 0
        regular_price = p.price + extra
        if order_type == "Ojek Online" and i.variantId is not None:
            # Menu ber-varian: pakai markup Ojol global (harga Ojol khusus per
            # produk tetap diutamakan bila sudah diisi).
            price = ojol_variant_unit_price(regular_price, p.price_ojol, ojol_markup, extra)
        else:
            # Menu tanpa varian (atau bukan Ojol): perilaku lama dipertahankan.
            price = unit_price(p, order_type) + extra
        out.append({"id": i.id or str(uuid4()), "is_printed": i.is_printed,
                    "productId": p.id, "productName": p.name, "qty": i.qty, "price": price, "hpp": v_hpp.get(v["_id"], p.hpp) if v else p.hpp,
                    "notes": i.notes, "subtotal": price * i.qty, "variantId": i.variantId,
                    "variantName": v["variant_name"] if v else "", "variantPrice": extra,
                    "waiterId": i.waiterId, "waiterName": i.waiterName or ""})
    return out, sum(x["subtotal"] for x in out)


WaiterRef = Tuple[Optional[str], str]


def _stamp_item_waiter(items: List[OrderItemIn], waiter: WaiterRef) -> List[OrderItemIn]:
    """Tandai setiap baris item dengan pelayan batch-nya.

    Dipakai saat membuat/menambah order sehingga identitas pelayan tersimpan
    per item (bukan hanya per bill). Item yang SUDAH membawa pelayan sendiri
    (mis. hasil penggabungan bill atau sisa item yang belum dibayar) tidak
    ditimpa.
    """
    wid, wname = waiter
    out = []
    for i in items:
        if i.waiterId is None and not i.waiterName:
            if wid is not None or wname:
                i = i.model_copy(update={"waiterId": wid, "waiterName": wname})
        out.append(i)
    return out


def _item_owner(item: dict, fallback: WaiterRef) -> WaiterRef:
    return item.get("waiterId", fallback[0]), (item.get("waiterName") or fallback[1] or "")


def preserve_item_waiters(new_items: List[dict], old_items: List[dict], fallback: WaiterRef) -> None:
    """Pertahankan pelayan asli untuk item yang sudah tersimpan di bill.

    Item lama tidak boleh ikut berpindah tangan ketika kasir mengganti pelayan
    saat "tambah order" (mis. setelah over shift). Hanya baris yang benar-benar
    baru yang memakai pelayan pilihan terbaru.
    """
    old_by_id = {}
    legacy_by_key = defaultdict(list)
    for old in old_items or []:
        owner = _item_owner(old, fallback)
        if owner[0] is None and not owner[1]:
            # Item lama tanpa data pelayan (data legacy): biarkan item baru
            # memakai pelayan yang sedang dipilih, jangan diosongkan.
            continue
        if old.get("id"):
            old_by_id[old["id"]] = owner
        else:
            legacy_by_key[(old.get("productId"), old.get("variantId"))].append(owner)
    for item in new_items or []:
        owner = old_by_id.get(item.get("id"))
        if owner is None:
            queue = legacy_by_key.get((item.get("productId"), item.get("variantId")))
            if queue:
                owner = queue.pop(0)
        if owner is not None:
            item["waiterId"], item["waiterName"] = owner


def item_waiter_summary(items: List[dict], fallback: WaiterRef) -> str:
    """Gabungkan nama pelayan per item untuk tampilan ringkas (mis. kartu meja)."""
    names: List[str] = []
    for item in items or []:
        name = item.get("waiterName") or fallback[1] or ""
        if name and name not in names:
            names.append(name)
    return " / ".join(names) if names else (fallback[1] or "")


async def occupy_table(table_id: str, bill: OpenBill, connection=None):
    if connection is None:
        t = await get_or_404("tables", table_id, "Meja")
    else:
        row = await connection.fetchrow('select * from public."tables" where id = $1 for update', table_id)
        if not row:
            raise HTTPException(404, "Meja tidak ditemukan")
        t = db.tables.decode(row)
    if t.get("kind") == "fixture":
        raise HTTPException(400, f"{t['name']} bukan meja")
    od = t.get("orderData") or {}
    if t["status"] == "occupied" and od.get("openBillId") != bill.id:
        raise HTTPException(409, f"{t['name']} sedang terisi")
    order_data = {"openBillId": bill.id, "customerName": bill.customerName,
                  "waiterName": item_waiter_summary(bill.items_json, (bill.waiterId, bill.waiterName or "")),
                  "total": bill.total, "itemCount": sum(i["qty"] for i in bill.items_json),
                  "startTime": od.get("startTime") if od.get("openBillId") == bill.id else bill.timestamp}
    await db.tables.update_one({"_id": table_id}, {"$set": {
        "status": "occupied",
        "open_bill_id": bill.id,
        "orderData": order_data,
    }}, connection=connection)


async def free_table(table_id: Optional[str]):
    if table_id:
        await db.tables.update_one({"_id": table_id}, {"$set": {"status": "available", "open_bill_id": None, "orderData": None}})


async def mark_paid(table_id: str, trx: Transaction):
    # Simpan customerName agar kartu meja LUNAS tetap menampilkan nama pelanggan
    # (bukan selalu "UMUM"). Hanya metadata tampilan denah, tidak menyentuh
    # transaksi/pembayaran.
    order_data = {"lastTransactionId": trx.id, "total": trx.total, "paidAt": trx.date,
                  "customerName": trx.customerName}
    await db.tables.update_one({"_id": table_id}, {"$set": {"status": "paid", "open_bill_id": None, "orderData": order_data}})


async def check_pin(
    request: Request,
    pin: str,
    role: Optional[str] = None,
    user_id: Optional[str] = None,
    name: Optional[str] = None,
) -> dict:
    query = {"role": role} if role else {}
    if user_id:
        query["_id"] = user_id
    if name:
        query["name"] = name
    async for doc in db.users.find(query):
        if verify_pin(pin, doc["pin"]):
            return doc
    if name:
        detail = "Nama atau PIN salah"
    else:
        detail = "PIN admin salah" if role else "PIN salah"
    raise HTTPException(401, detail)


async def pin_in_use(pin: str, exclude: Optional[str] = None) -> bool:
    async for d in db.users.find({}):
        if d["_id"] != exclude and verify_pin(pin, d["pin"]):
            return True
    return False


# ---------- Auth ----------
@api.get("/")
async def root():
    return {"message": "F&B POS API"}


@api.get("/ping")
async def ping():
    """Health check ringan untuk Uptime Monitor (tanpa akses database)."""
    return {"status": "ok", "message": "Server is active"}


@api.get("/auth/users")
async def login_users():
    docs = await db.users.find({}, {"name": 1, "role": 1}).sort([("role", 1), ("name", 1)]).to_list(None)
    return [{"id": d["_id"], "name": d["name"], "role": d["role"]} for d in docs]


@api.post("/login")
async def login_by_name(body: NameLoginIn, request: Request):
    user = User.from_mongo(await check_pin(request, body.pin, name=body.name))
    return {
        "token": create_token(user.id),
        "user": {"id": user.id, "name": user.name, "role": user.role},
    }


@api.post("/auth/login")
async def login(body: LoginIn, request: Request):
    user = User.from_mongo(await check_pin(request, body.pin, user_id=body.userId))
    return {"token": create_token(user.id), "user": user}


@api.post("/auth/verify-admin")
async def verify_admin(body: PinIn, request: Request, _: User = Depends(ANY)):
    doc = await check_pin(request, body.pin, "admin")
    return {"ok": True, "adminName": doc["name"]}


@api.get("/auth/me")
async def me(user: User = Depends(get_current_user)):
    return user


# ---------- Users ----------
@api.get("/users")
async def list_users(_: User = Depends(ADMIN)):
    return [User.from_mongo(d) for d in await db.users.find().sort("_id").to_list(None)]


@api.get("/users/waiters")
async def list_waiters(_: User = Depends(ANY)):
    return [{"id": d["_id"], "name": d["name"]} async for d in db.users.find({"role": "waiter"}).sort("name", 1)]


@api.post("/users")
async def create_user(body: UserIn, _: User = Depends(ADMIN)):
    if not body.pin:
        raise HTTPException(400, "PIN wajib diisi (4-6 digit)")
    if await pin_in_use(body.pin):
        raise HTTPException(409, "PIN sudah digunakan pengguna lain")
    user = User(id=await next_id("USR"), name=body.name, role=body.role)
    await db.users.insert_one({**user.to_mongo(), "pin": hash_pin(body.pin)})
    return user


@api.put("/users/{uid}")
async def update_user(uid: str, body: UserIn, current: User = Depends(ADMIN)):
    await get_or_404("users", uid, "Pengguna")
    if uid == current.id and body.role != "admin":
        raise HTTPException(400, "Tidak bisa menurunkan peran akun sendiri")
    update = {"name": body.name, "role": body.role}
    if body.pin:
        if await pin_in_use(body.pin, exclude=uid):
            raise HTTPException(409, "PIN sudah digunakan pengguna lain")
        update["pin"] = hash_pin(body.pin)
    await db.users.update_one({"_id": uid}, {"$set": update})
    return User.from_mongo(await db.users.find_one({"_id": uid}))


@api.delete("/users/{uid}")
async def delete_user(uid: str, current: User = Depends(ADMIN)):
    if uid == current.id:
        raise HTTPException(400, "Tidak bisa menghapus akun sendiri")
    res = await db.users.delete_one({"_id": uid})
    if not res.deleted_count:
        raise HTTPException(404, "Pengguna tidak ditemukan")
    return {"ok": True}


# ---------- Products & Recipes ----------
async def validate_inventory_ref(inv_id: Optional[str]):
    if inv_id:
        await get_or_404("inventory", inv_id, "Bahan")


@api.get("/products")
async def list_products(_: User = Depends(ANY)):
    docs = await db.products.find().sort([("category", 1), ("name", 1)]).to_list(None)
    return [Product.from_mongo(d) for d in docs]


@api.get("/products/stock")
async def product_stock(_: User = Depends(ANY)):
    inv = {d["_id"]: float(d["stock"] or 0) async for d in db.inventory.find()}
    by_prod = defaultdict(list)
    async for r in db.recipes.find():
        by_prod[r["productId"]].append(r)
    # Produk yang punya varian dihitung dari `variant_ingredients` (sumber yang
    # sama dengan modal pilihan varian) supaya kedua badge tidak pernah berbeda.
    variant_stock = await variant_stock_by_product()
    out = {}
    async for p in db.products.find():
        if p["_id"] in variant_stock:
            out[p["_id"]] = variant_stock[p["_id"]]
            continue
        recipe = [r for r in by_prod.get(p["_id"], []) if float(r["qty_needed"] or 0) > 0]
        if recipe:
            out[p["_id"]] = min(inv.get(r["inventoryId"], 0) / float(r["qty_needed"]) for r in recipe)
        elif p.get("inventoryId"):
            out[p["_id"]] = inv.get(p["inventoryId"], 0)
    return out


@api.post("/products")
async def create_product(body: ProductIn, _: User = Depends(ADMIN)):
    await validate_inventory_ref(body.inventoryId)
    product = Product(id=await next_id("PRD"), **body.model_dump())
    await db.products.insert_one(product.to_mongo())
    await recalc_hpp(product.id)
    return Product.from_mongo(await db.products.find_one({"_id": product.id}))


@api.put("/products/{pid}")
async def update_product(pid: str, body: ProductIn, _: User = Depends(ADMIN)):
    await get_or_404("products", pid, "Produk")
    await validate_inventory_ref(body.inventoryId)
    await db.products.update_one({"_id": pid}, {"$set": body.model_dump()})
    await recalc_hpp(pid)
    return Product.from_mongo(await db.products.find_one({"_id": pid}))


@api.delete("/products/{pid}")
async def delete_product(pid: str, _: User = Depends(ADMIN)):
    res = await db.products.delete_one({"_id": pid})
    if not res.deleted_count:
        raise HTTPException(404, "Produk tidak ditemukan")
    await db.recipes.delete_many({"productId": pid})
    return {"ok": True}


@api.get("/recipes")
async def list_recipes(_: User = Depends(ANY)):
    return [Recipe.from_mongo(d) for d in await db.recipes.find().to_list(None)]


@api.get("/products/{pid}/recipes")
async def product_recipes(pid: str, _: User = Depends(ANY)):
    return [Recipe.from_mongo(d) for d in await db.recipes.find({"productId": pid}).to_list(None)]


@api.put("/products/{pid}/recipes")
async def set_recipes(pid: str, lines: List[RecipeLine], _: User = Depends(ADMIN)):
    await get_or_404("products", pid, "Produk")
    ids = [ln.inventoryId for ln in lines]
    if len(ids) != len(set(ids)):
        raise HTTPException(400, "Bahan yang sama tidak boleh muncul dua kali dalam resep")
    for inv_id in ids:
        await get_or_404("inventory", inv_id, "Bahan")
    await db.recipes.delete_many({"productId": pid})
    recipes = [Recipe(productId=pid, inventoryId=ln.inventoryId, qty_needed=ln.qty_needed) for ln in lines]
    if recipes:
        await db.recipes.insert_many([r.to_mongo() for r in recipes])
    await recalc_hpp(pid)
    return {"product": Product.from_mongo(await db.products.find_one({"_id": pid})), "recipes": recipes}


# ---------- Inventory ----------
@api.get("/inventory")
async def list_inventory(_: User = Depends(ADMIN)):
    return [InventoryItem.from_mongo(d) for d in await db.inventory.find().sort("_id").to_list(None)]


@api.post("/inventory")
async def create_inventory(body: InventoryIn, _: User = Depends(ADMIN)):
    item = InventoryItem(id=await next_id("INV"), **body.model_dump())
    await db.inventory.insert_one(item.to_mongo())
    return item


@api.put("/inventory/{iid}")
async def update_inventory(iid: str, body: InventoryIn, _: User = Depends(ADMIN)):
    old = await get_or_404("inventory", iid, "Bahan")
    await db.inventory.update_one({"_id": iid}, {"$set": body.model_dump()})
    if old["cost_per_unit"] != body.cost_per_unit:
        await recalc_hpp_for_inventory(iid)
    return InventoryItem.from_mongo(await db.inventory.find_one({"_id": iid}))


@api.delete("/inventory/{iid}")
async def delete_inventory(iid: str, _: User = Depends(ADMIN)):
    await get_or_404("inventory", iid, "Bahan")
    pids = set(await db.recipes.distinct("productId", {"inventoryId": iid}))
    pids |= set(await db.products.distinct("_id", {"inventoryId": iid}))
    if pids:
        names = [d["name"] async for d in db.products.find({"_id": {"$in": list(pids)}})]
        raise HTTPException(409, f"Bahan masih dipakai oleh produk: {', '.join(names)}")
    await db.inventory.delete_one({"_id": iid})
    return {"ok": True}


@api.get("/inventory/movements")
async def list_inventory_movements(inventory_id: Optional[str] = None, direction: Optional[str] = None,
                                   source_type: Optional[str] = None, start_date: Optional[str] = None,
                                   end_date: Optional[str] = None, limit: int = 100,
                                   _: User = Depends(ADMIN)):
    """Riwayat keluar-masuk stok bahan baku (`inventory_movements`).

    Filter opsional: `inventory_id`, `direction` ('in'/'out'), `source_type`
    ('checkout'/'void'/'stock_opname'/'purchase'), rentang tanggal `start_date`
    & `end_date` (format `YYYY-MM-DD`, kalender WITA), dan `limit` (1..500).
    Bila tabel belum dimigrasi, kembalikan daftar kosong (bukan error) agar
    halaman tetap berfungsi.
    """
    await db.connect()
    clauses = []
    args = []
    if inventory_id:
        args.append(inventory_id)
        clauses.append(f"m.inventory_id = ${len(args)}")
    if direction in ("in", "out"):
        args.append(direction)
        clauses.append(f"m.direction = ${len(args)}")
    if source_type:
        args.append(source_type)
        clauses.append(f"m.source_type = ${len(args)}")
    parsed_start = None
    parsed_end = None
    if start_date:
        try:
            parsed_start = date.fromisoformat(str(start_date).strip())
        except ValueError:
            raise HTTPException(400, "Format start_date tidak valid, gunakan YYYY-MM-DD")
    if end_date:
        try:
            parsed_end = date.fromisoformat(str(end_date).strip())
        except ValueError:
            raise HTTPException(400, "Format end_date tidak valid, gunakan YYYY-MM-DD")
    if parsed_start and parsed_end and parsed_start > parsed_end:
        raise HTTPException(400, "start_date tidak boleh lebih besar dari end_date")
    if parsed_start:
        args.append(parsed_start)
        clauses.append(f"(m.created_at at time zone 'Asia/Makassar')::date >= ${len(args)}::date")
    if parsed_end:
        args.append(parsed_end)
        clauses.append(f"(m.created_at at time zone 'Asia/Makassar')::date <= ${len(args)}::date")
    where = (" where " + " and ".join(clauses)) if clauses else ""
    args.append(max(1, min(int(limit or 100), 500)))
    try:
        rows = await db.pool.fetch(
            f"""
            select m.id, m.inventory_id, i.name as inventory_name, i.unit as inventory_unit,
                   m.direction, m.source_type, m.source_id, m.qty, m.stock_before, m.stock_after,
                   m.notes, m.created_by, u.name as created_by_name, m.created_at
            from public.inventory_movements m
            left join public.inventory i on i.id = m.inventory_id
            left join public.users u on u.id = m.created_by
            {where}
            order by m.created_at desc, m.id desc
            limit ${len(args)}
            """,
            *args,
        )
    except asyncpg.exceptions.UndefinedTableError:
        return []
    except asyncpg.exceptions.DataError:
        raise HTTPException(400, "Parameter tanggal tidak valid")
    return [
        {
            "id": row["id"],
            "inventory_id": row["inventory_id"],
            "inventory_name": row["inventory_name"] or row["inventory_id"],
            "unit": row["inventory_unit"] or "",
            "direction": row["direction"],
            "source_type": row["source_type"],
            "source_id": row["source_id"],
            "qty": float(row["qty"]),
            "stock_before": float(row["stock_before"]),
            "stock_after": float(row["stock_after"]),
            "notes": row["notes"] or "",
            "created_by": row["created_by"],
            "created_by_name": row["created_by_name"],
            "created_at": row["created_at"].isoformat() if row["created_at"] else None,
        }
        for row in rows
    ]


@api.post("/inventory/opname", status_code=201)
async def create_inventory_opname(
    body: List[StockOpnameItemIn] = Body(..., min_length=1, max_length=500),
    user: User = Depends(ADMIN),
):
    item_ids = [line.item_id for line in body]
    if len(item_ids) != len(set(item_ids)):
        raise HTTPException(422, "Bahan yang sama tidak boleh muncul dua kali dalam satu opname.")

    await db.connect()
    session_id = uuid4()
    created_at = datetime.now(timezone.utc)
    opname_rows = []
    stage = "membaca akun Chart of Accounts"
    try:
        async with db.pool.acquire() as connection:
            async with connection.transaction():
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
                      ) as account_category
                    from public.chart_of_accounts as account
                    where coalesce(
                      nullif(to_jsonb(account)->>'account_code', ''),
                      nullif(to_jsonb(account)->>'kode_akun', ''),
                      nullif(to_jsonb(account)->>'code', ''),
                      nullif(to_jsonb(account)->>'kode', '')
                    ) = any($1::text[])
                    """,
                    [ACCOUNT_BEBAN_SELISIH_STOK_ID, ACCOUNT_PERSEDIAAN_BAHAN_ID],
                )
                accounts_by_code = {row["account_code"]: row for row in accounts}
                expense_account = accounts_by_code.get(ACCOUNT_BEBAN_SELISIH_STOK_ID)
                inventory_account = accounts_by_code.get(ACCOUNT_PERSEDIAAN_BAHAN_ID)
                if (
                    len(accounts) != 2
                    or not expense_account
                    or not expense_account["account_name"]
                    or account_type_from_category(expense_account["account_category"]) != "expense"
                    or not inventory_account
                    or not inventory_account["account_name"]
                    or account_type_from_category(inventory_account["account_category"]) != "asset"
                ):
                    raise HTTPException(
                        422,
                        "Akun Beban Selisih Stok (5-51099) atau Persediaan Bahan Baku (1-10003) "
                        "belum tersedia dengan tipe akun yang sesuai di Chart of Accounts.",
                    )

                stage = "membaca dan mengunci stok bahan"
                inventory_rows = await connection.fetch(
                    """
                    select id, name, type, unit, stock, cost_per_unit
                    from public.inventory
                    where id = any($1::text[])
                    order by id
                    for update
                    """,
                    item_ids,
                )
                inventory_by_id = {row["id"]: row for row in inventory_rows}
                missing_ids = [item_id for item_id in item_ids if item_id not in inventory_by_id]
                if missing_ids:
                    raise HTTPException(404, f"Bahan tidak ditemukan: {', '.join(missing_ids)}.")

                for line in body:
                    item = inventory_by_id[line.item_id]
                    if (item["type"] or "").strip().casefold() != "bahan baku":
                        raise HTTPException(422, f"{item['name']} bukan bahan baku dan tidak dapat diopname.")

                    system_qty = Decimal(str(item["stock"]))
                    difference = line.physical_qty - system_qty
                    cost_per_unit = Decimal(str(item["cost_per_unit"]))
                    difference_value = (
                        abs(difference * cost_per_unit).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                        if difference != 0
                        else Decimal("0.00")
                    )
                    loss_value = difference_value if difference < 0 else Decimal("0.00")
                    gain_value = difference_value if difference > 0 else Decimal("0.00")
                    opname_rows.append({
                        "item_id": line.item_id,
                        "item_name": item["name"],
                        "unit": item["unit"],
                        "system_qty": system_qty,
                        "physical_qty": line.physical_qty,
                        "difference": difference,
                        "cost_per_unit": cost_per_unit,
                        "loss_value": loss_value,
                        "gain_value": gain_value,
                        "notes": line.notes,
                    })

                stage = "memperbarui stok bahan"
                await connection.executemany(
                    """
                    update public.inventory
                    set stock = $1
                    where id = $2
                    """,
                    [(row["physical_qty"], row["item_id"]) for row in opname_rows],
                )
                stage = "menyimpan riwayat stok opname"
                await connection.executemany(
                    """
                    insert into public.stock_adjustments
                      (session_id, item_id, item_name, item_unit, system_qty, physical_qty,
                       difference, cost_per_unit, loss_value, gain_value, notes, created_by, created_at)
                    values ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13)
                    """,
                    [
                        (
                            session_id,
                            row["item_id"],
                            row["item_name"],
                            row["unit"],
                            row["system_qty"],
                            row["physical_qty"],
                            row["difference"],
                            row["cost_per_unit"],
                            row["loss_value"],
                            row["gain_value"],
                            row["notes"],
                            user.id,
                            created_at,
                        )
                        for row in opname_rows
                    ],
                )

                stage = "mencatat riwayat pergerakan stok opname"
                await log_inventory_movements(
                    connection,
                    [
                        {
                            "inventory_id": row["item_id"],
                            "direction": "in" if row["physical_qty"] > row["system_qty"] else "out",
                            "source_type": "stock_opname",
                            "source_id": str(session_id),
                            "qty": abs(row["physical_qty"] - row["system_qty"]),
                            "stock_before": row["system_qty"],
                            "stock_after": row["physical_qty"],
                            "notes": row["notes"] or "Penyesuaian stok opname",
                        }
                        for row in opname_rows
                        if row["physical_qty"] != row["system_qty"]
                    ],
                    created_by=user.id,
                )

                loss_rows = [row for row in opname_rows if row["loss_value"] > 0]
                total_loss = sum((row["loss_value"] for row in loss_rows), Decimal("0.00"))
                gain_rows = [row for row in opname_rows if row["gain_value"] > 0]
                total_gain = sum((row["gain_value"] for row in gain_rows), Decimal("0.00"))
                net_variance = total_loss - total_gain
                if net_variance != 0:
                    stage = "membuat jurnal selisih stok"
                    description = "; ".join(
                        f"{row['item_name']}: {row['notes'] or 'Selisih stok opname'}"
                        for row in loss_rows + gain_rows
                    )
                    if net_variance > 0:
                        # Kerugian bersih: beban selisih stok bertambah, persediaan berkurang.
                        lines = [
                            (expense_account["account_name"], "expense", net_variance, Decimal("0.00")),
                            (inventory_account["account_name"], "asset", Decimal("0.00"), net_variance),
                        ]
                        codes = [ACCOUNT_BEBAN_SELISIH_STOK_ID, ACCOUNT_PERSEDIAAN_BAHAN_ID]
                    else:
                        # Surplus bersih: persediaan bertambah, beban selisih stok berkurang.
                        surplus = -net_variance
                        lines = [
                            (inventory_account["account_name"], "asset", surplus, Decimal("0.00")),
                            (expense_account["account_name"], "expense", Decimal("0.00"), surplus),
                        ]
                        codes = [ACCOUNT_PERSEDIAAN_BAHAN_ID, ACCOUNT_BEBAN_SELISIH_STOK_ID]
                    await post_finance_source(
                        connection,
                        "stock_opname",
                        str(session_id),
                        to_local_date(created_at),
                        description,
                        user.id,
                        lines,
                        account_codes=codes,
                    )
    except HTTPException:
        raise
    except Exception as error:
        error_id = uuid4()
        print(
            f"STOCK_OPNAME_FAILURE error_id={error_id} session_id={session_id} stage={stage} error={error!r}",
            file=sys.stderr,
            flush=True,
        )
        traceback.print_exc(file=sys.stderr)
        raise HTTPException(
            500,
            f"Stok opname gagal disimpan. Perubahan telah dibatalkan. ID insiden: {error_id}.",
        ) from error

    return {
        "session_id": str(session_id),
        "created_at": created_at.isoformat(),
        "created_by": user.id,
        "item_count": len(opname_rows),
        "loss_total": sum((row["loss_value"] for row in opname_rows), Decimal("0.00")),
        "gain_total": sum((row["gain_value"] for row in opname_rows), Decimal("0.00")),
        "items": opname_rows,
    }


@api.get("/inventory/opname")
async def list_inventory_opname(_: User = Depends(ADMIN)):
    await db.connect()
    rows = await db.pool.fetch(
        """
        select
          session_id,
          min(created_at) as created_at,
          (array_agg(created_by order by created_at desc))[1] as created_by,
          count(*) as item_count,
          coalesce(sum(loss_value), 0) as loss_total,
                    coalesce(sum(gain_value), 0) as gain_total,
          jsonb_agg(
            jsonb_build_object(
              'item_id', item_id,
              'item_name', item_name,
              'unit', item_unit,
              'system_qty', system_qty,
              'physical_qty', physical_qty,
              'difference', difference,
              'cost_per_unit', cost_per_unit,
              'loss_value', loss_value,
                            'gain_value', gain_value,
              'notes', notes
            ) order by item_name
          ) as items
        from public.stock_adjustments
        group by session_id
        order by min(created_at) desc
        limit 20
        """
    )
    return [
        {
            "session_id": str(row["session_id"]),
            "created_at": row["created_at"].isoformat(),
            "created_by": row["created_by"],
            "item_count": row["item_count"],
            "loss_total": row["loss_total"],
            "gain_total": row["gain_total"],
            "items": row["items"],
        }
        for row in rows
    ]


# ---------- Tables ----------
@api.get("/tables")
async def list_tables(_: User = Depends(ANY)):
    return [Table.from_mongo(d) for d in await db.tables.find().sort([("area", 1), ("_id", 1)]).to_list(None)]


@api.post("/tables")
async def create_table(body: TableIn, _: User = Depends(ADMIN)):
    table = Table(id=await next_id("TBL"), **body.model_dump())
    await db.tables.insert_one(table.to_mongo())
    return table


@api.put("/tables/layout")
async def save_table_layout(items: List[TableLayoutItem], _: User = Depends(ADMIN)):
    for it in items:
        await db.tables.update_one({"_id": it.id}, {"$set": {"x": it.x, "y": it.y}})
    return {"ok": True, "updated": len(items)}


@api.put("/tables/{tid}")
async def update_table(tid: str, body: TableIn, _: User = Depends(ADMIN)):
    await get_or_404("tables", tid, "Meja")
    await db.tables.update_one({"_id": tid}, {"$set": body.model_dump()})
    return Table.from_mongo(await db.tables.find_one({"_id": tid}))


@api.put("/tables/{tid}/status")
async def set_table_status(tid: str, body: TableStatusIn, _: User = Depends(ANY)):
    t = await get_or_404("tables", tid, "Meja")
    if t["status"] == "occupied":
        raise HTTPException(409, "Meja sedang terisi, selesaikan atau batalkan open bill terlebih dahulu")
    await db.tables.update_one({"_id": tid}, {"$set": {"status": body.status}})
    return Table.from_mongo(await db.tables.find_one({"_id": tid}))


@api.delete("/tables/{tid}")
async def delete_table(tid: str, _: User = Depends(ADMIN)):
    t = await get_or_404("tables", tid, "Meja")
    if t["status"] == "occupied":
        raise HTTPException(409, "Meja sedang terisi, tidak bisa dihapus")
    await db.tables.delete_one({"_id": tid})
    return {"ok": True}


# ---------- Customers ----------
@api.get("/customers")
async def list_customers(_: User = Depends(ANY)):
    return [Customer.from_mongo(d) for d in await db.customers.find().sort("name", 1).to_list(None)]


@api.get("/customers/top")
async def top_customers(_: User = Depends(ANY)):
    docs = await db.customers.find({"total_spent": {"$gt": 0}}).sort([("total_spent", -1), ("points", -1)]).to_list(10)
    return [Customer.from_mongo(d) for d in docs]


@api.get("/customers/{cid}")
async def get_customer(cid: str, _: User = Depends(ANY)):
    return Customer.from_mongo(await get_or_404("customers", cid, "Pelanggan"))


@api.post("/customers")
async def create_customer(body: CustomerIn, _: User = Depends(CUSTOMER_STAFF)):
    c = Customer(id=await next_id("CUST"), **body.model_dump())
    await db.customers.insert_one(c.to_mongo())
    return c


@api.put("/customers/{cid}")
async def update_customer(cid: str, body: CustomerIn, _: User = Depends(CUSTOMER_STAFF)):
    await get_or_404("customers", cid, "Pelanggan")
    await db.customers.update_one({"_id": cid}, {"$set": body.model_dump()})
    return Customer.from_mongo(await db.customers.find_one({"_id": cid}))


@api.delete("/customers/{cid}")
async def delete_customer(cid: str, _: User = Depends(ADMIN)):
    res = await db.customers.delete_one({"_id": cid})
    if not res.deleted_count:
        raise HTTPException(404, "Pelanggan tidak ditemukan")
    return {"ok": True}


@api.get("/customers/{cid}/purchases")
async def customer_purchases(cid: str, start: Optional[str] = None, end: Optional[str] = None,
                             _: User = Depends(ADMIN)):
    """Riwayat transaksi pelanggan (BACA-SAJA) untuk halaman Pelanggan.

    AKSES KHUSUS ADMIN: endpoint ini menampilkan riwayat transaksi pelanggan
    sehingga dibatasi ``Depends(ADMIN)`` -- kasir/waiter menerima HTTP 403.

    Mengembalikan tepat tujuh informasi tampilan: tanggal pembayaran (kalender
    WITA), waktu order (WITA), waktu bayar (WITA), nama/nomor meja, total item
    (jumlah ``qty`` pada ``items_json``), nominal ``total``, dan nama pelayan.
    Tidak mengubah skema, data, harga, stok, maupun jurnal -- hanya membaca
    ``transactions`` beserta referensi ``tables``/``users``.

    Catatan void: ``void_logs`` hanya menyimpan ``billId`` open bill sehingga
    TIDAK ada tautan langsung ke ``transactions``. Penandaan void di sini
    bersifat best-effort (kecocokan meja + nilai + tanggal WITA) dan transaksi
    tetap ditampilkan supaya riwayat pelanggan tidak pernah hilang.
    """
    await get_or_404("customers", cid, "Pelanggan")
    query = {"customerId": cid}
    query.update(date_range_query(start, end))
    docs = await db.transactions.find(query).sort("date", -1).to_list(1000)

    table_ids = list({d.get("tableId") for d in docs if d.get("tableId")})
    table_names = {}
    if table_ids:
        for t in await db.tables.find({"_id": {"$in": table_ids}}).to_list(None):
            table_names[t["_id"]] = t.get("name") or ""

    waiter_ids = list({d.get("waiterId") for d in docs if d.get("waiterId")})
    waiter_names = {}
    if waiter_ids:
        for u in await db.users.find({"_id": {"$in": waiter_ids}}).to_list(None):
            waiter_names[u["_id"]] = u.get("name") or ""

    void_keys = set()
    if docs:
        local_dates = sorted({to_local_date(d["date"]).isoformat() for d in docs if d.get("date")})
        if local_dates:
            void_query = date_range_query(start, end, field="timestamp") or date_range_query(
                local_dates[0], local_dates[-1], field="timestamp")
            for v in await db.void_logs.find(void_query).to_list(None):
                if v.get("timestamp"):
                    void_keys.add((
                        v.get("tableId"),
                        v.get("total"),
                        sum(int(i.get("qty") or 0) for i in (v.get("items_json") or [])),
                        to_local_date(v["timestamp"]).isoformat(),
                    ))

    rows = []
    for d in docs:
        table_name = table_names.get(d.get("tableId")) or (d.get("tableName") or "")
        waiter_name = waiter_names.get(d.get("waiterId")) or (d.get("waiterName") or "")
        if not waiter_name:
            # Fallback: pelayan per baris item (identitas tersimpan per item).
            waiter_name = next((i.get("waiterName") for i in (d.get("items_json") or []) if i.get("waiterName")), "")
        tanggal = to_local_date(d["date"]).isoformat() if d.get("date") else ""
        total_item = sum(int(i.get("qty") or 0) for i in (d.get("items_json") or []))
        rows.append({
            "id": d["_id"],
            "tanggal": tanggal,
            "waktuOrder": to_local_iso(d["orderTime"]) if d.get("orderTime") else (to_local_iso(d["date"]) if d.get("date") else ""),
            "waktuBayar": to_local_iso(d["date"]) if d.get("date") else "",
            "meja": table_name or "-",
            "totalItem": total_item,
            "jumlah": d.get("total") or 0,
            "pelayan": waiter_name or "-",
            "void": (d.get("tableId"), d.get("total"), total_item, tanggal) in void_keys,
        })
    return rows


# ---------- Open Bills ----------
async def compose_bill(body: OpenBillIn, user: User, bill_id: str, timestamp: str) -> OpenBill:
    if body.type in DIRECT_PAY_TYPES:
        raise HTTPException(400, f"Pesanan {body.type} harus langsung dibayar, tidak bisa disimpan sebagai open bill")
    wid, wname = await resolve_waiter(body.waiterId, body.waiterName, user)
    # Setiap baris item mewarisi pelayan batch-nya sendiri, sehingga riwayat
    # order lama tidak ikut tertimpa saat pelayan diganti pada tambah order.
    items, total = await build_items(_stamp_item_waiter(body.items, (wid, wname)), body.type)
    cust = await get_or_404("customers", body.customerId, "Pelanggan") if body.customerId else None
    return OpenBill(
        id=bill_id, timestamp=timestamp, type=body.type, total=total, items_json=items,
        queueNumber=str(body.queueNumber) if body.queueNumber is not None else None,
        customerName=body.customerName or (cust["name"] if cust else ""), customerId=body.customerId,
        tableId=body.tableId if body.type == "Dine In" else None, userId=user.id, userName=user.name,
        waiterName=wname, waiterId=wid,
    )


@api.get("/open-bills")
async def list_open_bills(_: User = Depends(ANY)):
    return [OpenBill.from_mongo(d) for d in await db.open_bills.find().sort("timestamp", -1).to_list(None)]


@api.get("/open-bills/{bid}")
async def get_open_bill(bid: str, _: User = Depends(ANY)):
    bill = OpenBill.from_mongo(await get_or_404("open_bills", bid, "Open bill"))
    if not bill.customerName and bill.customerId:
        customer = await db.customers.find_one({"_id": bill.customerId})
        if customer and customer.get("name"):
            bill = bill.model_copy(update={"customerName": customer["name"]})
    return bill


@api.post("/open-bills")
async def create_open_bill(body: OpenBillIn, user: User = Depends(ANY)):
    stage = "preparing bill"
    try:
        bill = await compose_bill(body, user, await next_id("BILL"), now_iso())
        stage = "checking variant ingredients"
        await check_materials(bill.items_json)
        await db.connect()
        async with db.pool.acquire() as connection:
            async with connection.transaction():
                stage = "inserting open bill"
                await db.open_bills.insert_one(bill.to_mongo(), connection=connection)
                if bill.tableId:
                    stage = "verifying inserted open bill"
                    inserted_bill_id = await connection.fetchval(
                        "SELECT id FROM public.open_bills WHERE id = $1",
                        bill.id,
                    )
                    if inserted_bill_id != bill.id:
                        raise RuntimeError(
                            f"Open bill {bill.id} tidak ditemukan setelah INSERT "
                            "pada transaksi checkout yang sama"
                        )
                    stage = "updating table relation"
                    await occupy_table(bill.tableId, bill, connection=connection)
                stage = "inserting waiter order log"
                await log_order_diff(
                    [],
                    (None, ""),
                    bill.items_json,
                    (bill.waiterId, bill.waiterName),
                    "bill_create",
                    bill.id,
                    connection=connection,
                )
        return bill
    except HTTPException as err:
        return JSONResponse(status_code=err.status_code, content={"detail": err.detail}, headers=err.headers)
    except Exception as err:
        logger.exception("Failed to create open bill during %s", stage)
        return JSONResponse(
            status_code=500,
            content={"error": str(err), "stage": stage},
        )


async def authorize_reduction(request: Request, user: User, bill: OpenBill, items: List[OrderItemIn], admin_pin: Optional[str]):
    if user.role == "admin":
        return
    new_qty = defaultdict(int)
    for i in items:
        new_qty[(i.productId, i.variantId)] += i.qty
    reduced = [o["productName"] for o in bill.items_json if new_qty.get((o["productId"], o.get("variantId")), 0) < o["qty"]]
    if not reduced:
        return
    if not admin_pin:
        raise HTTPException(403, f"Mengurangi/menghapus item tersimpan ({', '.join(reduced)}) butuh otorisasi PIN admin")
    await check_pin(request, admin_pin, "admin")


@api.put("/open-bills/{bid}")
async def update_open_bill(bid: str, body: OpenBillIn, request: Request, user: User = Depends(ANY)):
    old = OpenBill.from_mongo(await get_or_404("open_bills", bid, "Open bill"))
    await authorize_reduction(request, user, old, body.items, body.adminPin)
    bill = await compose_bill(body, user, bid, old.timestamp)
    if body.queueNumber is None:
        bill.queueNumber = old.queueNumber
    printed_by_id = {
        item.get("id"): item.get("is_printed", False)
        for item in old.items_json
        if item.get("id")
    }
    for item in bill.items_json:
        if printed_by_id.get(item["id"], False):
            item["is_printed"] = True
    # Item yang sudah tersimpan tetap milik pelayan aslinya. Hanya baris baru
    # (hasil tambah order) yang memakai pelayan yang dipilih sekarang.
    preserve_item_waiters(bill.items_json, old.items_json, (old.waiterId, old.waiterName or ""))
    await check_materials(bill.items_json)
    bill.userId, bill.userName = old.userId, old.userName
    if bill.tableId:
        await occupy_table(bill.tableId, bill)
    if old.tableId and old.tableId != bill.tableId:
        await free_table(old.tableId)
    await db.open_bills.replace_one({"_id": bid}, bill.to_mongo())
    actor_waiter = (user.id, user.name) if user.role == "waiter" else None
    await log_order_diff(
        old.items_json,
        (old.waiterId, old.waiterName),
        bill.items_json,
        (bill.waiterId, bill.waiterName),
        "bill_update",
        bid,
        actor_waiter=actor_waiter,
    )
    return bill


async def save_bill_items(bill: OpenBill, items: List[OrderItemIn]) -> OpenBill:
    stamped = _stamp_item_waiter(items, (bill.waiterId, bill.waiterName or ""))
    new_items, total = await build_items(stamped, bill.type)
    # Pertahankan pelayan asli untuk item yang memang sudah ada di bill.
    preserve_item_waiters(new_items, bill.items_json, (bill.waiterId, bill.waiterName or ""))
    updated = bill.model_copy(update={"items_json": new_items, "total": total})
    await db.open_bills.replace_one({"_id": bill.id}, updated.to_mongo())
    if updated.tableId:
        await occupy_table(updated.tableId, updated)
    return updated


def remaining_items(bill_items: List[dict], paid: List[dict]) -> List[OrderItemIn]:
    if bill_items and paid and all(item.get("id") for item in bill_items + paid):
        paid_by_id = defaultdict(int)
        for item in paid:
            paid_by_id[item["id"]] += item["qty"]
        remaining = []
        for item in bill_items:
            paid_qty = paid_by_id.pop(item["id"], 0)
            if paid_qty > item["qty"]:
                raise HTTPException(400, f"Jumlah {item['productName']} melebihi pesanan di bill")
            qty = item["qty"] - paid_qty
            if qty > 0:
                remaining.append(OrderItemIn(
                    id=item["id"],
                    is_printed=item.get("is_printed", False),
                    productId=item["productId"],
                    variantId=item.get("variantId"),
                    qty=qty,
                    notes=item.get("notes", ""),
                    waiterId=item.get("waiterId"),
                    waiterName=item.get("waiterName") or "",
                ))
        if paid_by_id:
            raise HTTPException(400, "Item yang dibayar tidak ditemukan di bill")
        return remaining

    left, notes, item_ids, printed, owners = defaultdict(int), {}, {}, {}, {}
    for i in bill_items:
        k = (i["productId"], i.get("variantId"))
        left[k] += i["qty"]
        notes[k] = notes.get(k) or i.get("notes", "")
        item_ids[k] = item_ids.get(k) or i.get("id")
        printed[k] = printed.get(k, False) or i.get("is_printed", False)
        if k not in owners:
            owners[k] = (i.get("waiterId"), i.get("waiterName") or "")
    for p in paid:
        k = (p["productId"], p.get("variantId"))
        if left.get(k, 0) < p["qty"]:
            raise HTTPException(400, f"Jumlah {p['productName']} melebihi pesanan di bill")
        left[k] -= p["qty"]
    return [
        OrderItemIn(
            id=item_ids.get(k), is_printed=printed.get(k, False),
            productId=k[0], variantId=k[1], qty=v, notes=notes.get(k, ""),
            waiterId=owners.get(k, (None, ""))[0], waiterName=owners.get(k, (None, ""))[1],
        )
        for k, v in left.items() if v > 0
    ]


@api.post("/open-bills/{bid}/void")
async def void_open_bill(bid: str, body: VoidIn, request: Request, user: User = Depends(ANY)):
    bill = await get_or_404("open_bills", bid, "Open bill")
    if user.role == "admin":
        approver = user.name
    else:
        if not body.adminPin:
            raise HTTPException(403, "Void membutuhkan otorisasi PIN admin")
        approver = (await check_pin(request, body.adminPin, "admin"))["name"]
    await db.void_logs.insert_one({
        "_id": await next_id("VOID"), "billId": bid, "timestamp": now_iso(), "tableId": bill.get("tableId"),
        "total": bill["total"], "items_json": bill["items_json"], "reason": body.reason,
        "requestedBy": user.name, "authorizedBy": approver,
    })
    await db.open_bills.delete_one({"_id": bid})
    await free_table(bill.get("tableId"))
    await log_order_diff(bill["items_json"], (bill.get("waiterId"), bill.get("waiterName", "")), [], (bill.get("waiterId"), ""), "void", bid)
    return {"ok": True, "authorizedBy": approver}


async def record_table_activity(event_type: str, user: User, bill_id: str, from_table_id: str,
                                to_table_id: str, source_bill_id: Optional[str] = None):
    try:
        await db.table_activity_logs.insert_one({
            "_id": str(uuid4()), "type": event_type, "timestamp": now_iso(),
            "userId": user.id, "userName": user.name, "billId": bill_id,
            "sourceBillId": source_bill_id, "fromTableId": from_table_id, "toTableId": to_table_id,
        })
    except Exception:
        logger.exception("Failed to record %s table activity", event_type)


@api.post("/open-bills/{bid}/merge")
async def merge_open_bills(bid: str, body: MergeIn, background_tasks: BackgroundTasks, user: User = Depends(ANY)):
    if body.sourceBillId == bid:
        raise HTTPException(400, "Tidak bisa menggabungkan bill dengan dirinya sendiri")
    target = OpenBill.from_mongo(await get_or_404("open_bills", bid, "Open bill"))
    source = OpenBill.from_mongo(await get_or_404("open_bills", body.sourceBillId, "Open bill"))
    fallback_target = (target.waiterId, target.waiterName or "")
    fallback_source = (source.waiterId, source.waiterName or "")
    qty, notes, owners = defaultdict(int), {}, {}
    combined = [(i, fallback_target) for i in target.items_json] + [
        (i, fallback_source) for i in source.items_json
    ]
    for i, fallback in combined:
        owner = _item_owner(i, fallback)
        k = (i["productId"], i.get("variantId"), owner[0], owner[1])
        qty[k] += i["qty"]
        notes[k] = notes.get(k) or i.get("notes", "")
        owners[k] = owner
    await db.open_bills.delete_one({"_id": source.id})
    await free_table(source.tableId)
    merged = await save_bill_items(target, [
        OrderItemIn(productId=k[0], variantId=k[1], qty=v, notes=notes[k],
                    waiterId=owners[k][0], waiterName=owners[k][1])
        for k, v in qty.items()
    ])
    background_tasks.add_task(
        record_table_activity, "MERGE_BILL", user, target.id, source.tableId, target.tableId, source.id,
    )
    return merged


@api.post("/open-bills/{bid}/move")
async def move_open_bill(bid: str, body: MoveIn, background_tasks: BackgroundTasks, user: User = Depends(ANY)):
    bill = OpenBill.from_mongo(await get_or_404("open_bills", bid, "Open bill"))
    if body.tableId == bill.tableId:
        raise HTTPException(400, "Meja tujuan sama dengan meja saat ini")
    moved = bill.model_copy(update={"tableId": body.tableId, "type": "Dine In"})
    await occupy_table(body.tableId, moved)
    await db.open_bills.update_one({"_id": bid}, {"$set": {"tableId": body.tableId, "type": "Dine In"}})
    await free_table(bill.tableId)
    background_tasks.add_task(
        record_table_activity, "MOVE_TABLE", user, bill.id, bill.tableId, body.tableId,
    )
    return moved


@api.get("/table-activity-logs")
async def list_table_activity_logs(tableId: str, _: User = Depends(ANY)):
    docs = await db.table_activity_logs.find({
        "$or": [{"fromTableId": tableId}, {"toTableId": tableId}],
    }).sort("timestamp", -1).to_list(100)
    table_ids = list({
        table_id
        for doc in docs
        for table_id in (doc.get("fromTableId"), doc.get("toTableId"))
        if table_id
    })
    table_names = {}
    if table_ids:
        for table in await db.tables.find({"_id": {"$in": table_ids}}).to_list(None):
            table_names[table["_id"]] = table.get("name") or table["_id"]
    return [{
        "id": doc["_id"],
        "type": doc["type"],
        "timestamp": doc["timestamp"],
        "userName": doc.get("userName") or "",
        "billId": doc.get("billId") or "",
        "sourceBillId": doc.get("sourceBillId"),
        "fromTableId": doc.get("fromTableId"),
        "fromTableName": table_names.get(doc.get("fromTableId"), doc.get("fromTableId") or ""),
        "toTableId": doc.get("toTableId"),
        "toTableName": table_names.get(doc.get("toTableId"), doc.get("toTableId") or ""),
    } for doc in docs]


# ---------- Transactions ----------
@api.get("/transactions")
async def list_transactions(start: Optional[str] = None, end: Optional[str] = None, customerId: Optional[str] = None,
                            _: User = Depends(ADMIN)):
    query = {}
    if start or end:
        query["date"] = {}
        if start:
            query["date"]["$gte"] = to_utc_iso(start)
        if end:
            query["date"]["$lt"] = to_utc_iso(end)
    if customerId:
        query["customerId"] = customerId
    docs = await db.transactions.find(query).sort("date", -1).to_list(1000)
    return [Transaction.from_mongo(d) for d in docs]


@api.get("/transactions/{tid}")
async def get_transaction(tid: str, _: User = Depends(STAFF)):
    return Transaction.from_mongo(await get_or_404("transactions", tid, "Transaksi"))


@api.post("/transactions/{tid}/void")
async def void_transaction(tid: str, body: VoidTransactionIn, request: Request, user: User = Depends(STAFF)):
    reason = (body.reason or "").strip()
    if not reason:
        raise HTTPException(400, "Alasan void wajib diisi")

    # Void transaksi selesai WAJIB diotorisasi PIN admin (perilaku sama seperti
    # `void_open_bill`): transaksi yang sudah dijurnal + stoknya terpakai tidak
    # boleh dibatalkan tanpa verifikasi.
    approver = (await check_pin(request, body.adminPin, "admin"))["name"]

    doc = await get_or_404("transactions", tid, "Transaksi")
    if doc.get("status") == "void":
        raise HTTPException(400, "Transaksi sudah di-void.")

    items = doc.get("items_json") or doc.get("items") or []
    total_hpp = sum(
        Decimal(str(item.get("hpp", 0) or 0)) * Decimal(str(item.get("qty", 0) or 0))
        for item in items
    )
    voided_at = now_iso()
    # Kolom void pada `transactions` (`status`/`voidedAt`/`voidedBy`/`voidReason`)
    # dan kolom `void_logs.transactionId` belum ada di skema saat ini. Kolom yang
    # BELUM dimigrasi dibuang secara dinamis dari payload (bukan di-catch setelah
    # eksekusi) agar UPDATE/INSERT tidak memecah transaksi database -> restorasi
    # stok + pembalik jurnal tetap atomik. Tambahkan kolom via migrasi bila ingin
    # void ini terekam penuh (lihat catatan repo: jangan pakai join fiktif).
    def _supported(coll_name: str, payload: dict) -> dict:
        cols = db.columns.get(coll_name, {})
        missing = [k for k in payload if k != "_id" and db[coll_name].col(k) not in cols]
        if missing:
            logger.warning(
                "Void transaksi %s: kolom %s belum ada di tabel %s dan diabaikan.",
                tid, ", ".join(missing), coll_name,
            )
        return {k: v for k, v in payload.items() if k == "_id" or db[coll_name].col(k) in cols}

    trx_update = _supported("transactions", {
        "status": "void",
        "voidedAt": voided_at,
        "voidedBy": approver,
        "voidReason": reason,
    })
    void_doc = _supported("void_logs", {
        "_id": await next_id("VOID"),
        # `billId` dipertahankan terisi (untuk pembaca lama) sekaligus memuat
        # `transactionId` sebagai tautan eksplisit ke transaksi yang di-void.
        "billId": tid,
        "transactionId": tid,
        "timestamp": voided_at,
        "tableId": doc.get("tableId"),
        "total": doc.get("total", 0),
        "items_json": items,
        "reason": reason,
        "requestedBy": user.name,
        "authorizedBy": approver,
    })

    try:
        await db.connect()
        async with db.pool.acquire() as conn:
            async with conn.transaction():
                if items:
                    await restore_checkout_stock(
                        conn, items, source_id=tid, created_by=user.id,
                    )
                await reverse_checkout_journal_entries(
                    conn, tid, total_hpp=total_hpp, created_by=user.id, reason=reason,
                )
                if trx_update:
                    await db.transactions.update_one({"_id": tid}, {"$set": trx_update}, connection=conn)
                await db.void_logs.insert_one(void_doc, connection=conn)
    except asyncpg.PostgresError as err:
        message = getattr(err, "message", None) or str(err)
        raise HTTPException(400, f"Void gagal: {message}") from err
    except ValueError as err:
        raise HTTPException(400, f"Void gagal: {err}") from err

    if items:
        await log_order_diff(items, (doc.get("waiterId"), doc.get("waiterName", "")), [], (doc.get("waiterId"), ""), "void", tid)
    return {"ok": True, "transactionId": tid, "authorizedBy": approver}


@api.post("/transactions")
async def create_transaction(body: TransactionIn, request: Request, user: User = Depends(STAFF)):
    # Idempotensi (Tahap 2 antrean offline): bila `client_request_id` yang sama
    # pernah diproses, kembalikan transaksi yang SUDAH tersimpan tanpa membuat
    # transaksi/stok/pembayaran/jurnal baru. Kolomnya unik sehingga permintaan
    # balapan (race) juga tidak bisa menduplikasi data.
    client_request_id = (body.client_request_id or "").strip() or None
    if client_request_id:
        try:
            existing = await db.transactions.find_one({"client_request_id": client_request_id})
        except asyncpg.exceptions.UndefinedColumnError:
            # Skema lama (migrasi `client_request_id` belum diterapkan). Kolom
            # idempotensi tidak boleh menggagalkan checkout, terlebih jalur
            # Open Bill yang mengirim kunci dari antrean offline. Abaikan
            # idempotensi lalu lanjutkan transaksi seperti biasa.
            logger.warning(
                "Kolom client_request_id belum ada di tabel transactions; "
                "melewati pemeriksaan idempotensi."
            )
            client_request_id = None
        else:
            if existing:
                return Transaction.from_mongo(existing)
    bill = OpenBill.from_mongo(await get_or_404("open_bills", body.openBillId, "Open bill")) if body.openBillId else None
    if body.partial and not bill:
        raise HTTPException(400, "Pisah bill membutuhkan open bill")
    if bill and not body.partial:
        await authorize_reduction(request, user, bill, body.items, body.adminPin)
    table_id = (body.tableId or (bill.tableId if bill else None)) if body.type == "Dine In" else None
    customer_id = body.customerId or (bill.customerId if bill else None)
    table = await get_or_404("tables", table_id, "Meja") if table_id else None
    stale_table_occupancy = False
    if table and table["status"] == "occupied" and (table.get("orderData") or {}).get("openBillId") != (bill.id if bill else None):
        if not bill or bill.tableId != table_id:
            raise HTTPException(409, f"{table['name']} sedang terisi oleh open bill lain")
        other_bill = await db.open_bills.find_one({"tableId": table_id, "_id": {"$ne": bill.id}})
        if other_bill:
            raise HTTPException(409, f"{table['name']} sedang terisi oleh open bill lain")
        stale_table_occupancy = True
    customer = await get_or_404("customers", customer_id, "Pelanggan") if customer_id else None
    shift = await get_open_shift(user.id)
    if user.role == "kasir" and not shift:
        raise HTTPException(400, "Buka shift kasir terlebih dahulu")
    if user.role == "admin" and not shift:
        raise HTTPException(
            400,
            {
                "code": "SHIFT_NOT_OPEN",
                "message": (
                    "Admin harus membuka shift dan mengisi kas awal "
                    "sebelum bertransaksi."
                ),
            },
        )
    if body.waiterId:
        # Khusus pembayaran open bill, pelayan yang tersimpan di bill bisa saja
        # sudah dinonaktifkan/diubah perannya. Identitas pelayan bersifat
        # tampilan/atribusi, jadi checkout tidak boleh gagal (404) karena itu:
        # jatuh kembali ke nama yang tersimpan di bill.
        try:
            wid, wname = await resolve_waiter(body.waiterId, "", user)
        except HTTPException:
            if not bill:
                raise
            wid, wname = body.waiterId, body.waiterName or bill.waiterName
    elif bill:
        wid, wname = bill.waiterId, body.waiterName or bill.waiterName
    else:
        wid, wname = None, body.waiterName

    items, subtotal = await build_items(_stamp_item_waiter(body.items, (wid, wname)), body.type)
    if bill:
        # Item yang sudah ada di bill tetap atas nama pelayan aslinya.
        preserve_item_waiters(items, bill.items_json, (bill.waiterId, bill.waiterName or ""))
    remaining = remaining_items(bill.items_json, items) if body.partial else []
    promo = {"code": None, "discount": 0}
    pts = {"pointsRequired": 0, "discount": 0}
    if body.promoCode or body.redeemPoints:
        if not body.discountPin:
            raise HTTPException(403, "Diskon & hadiah membutuhkan otorisasi PIN admin")
        await check_pin(request, body.discountPin, "admin")
        if body.promoCode:
            promo = await promo_discount(body.promoCode, subtotal)
        if body.redeemPoints:
            pts = await points_discount(customer_id)
    try:
        amounts = resolve_checkout_amounts(subtotal, promo.get("discount"), pts.get("discount"))
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    promo_amount = amounts["promoDiscount"]
    points_amount = amounts["pointsDiscount"]
    total = amounts["total"]
    try:
        checkout_payments = normalize_checkout_payments(
            total,
            [payment.model_dump() for payment in body.payments] if body.payments else None,
            body.method,
        )
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    method = primary_checkout_method(checkout_payments, body.method)
    cash, change = checkout_cash_amounts(checkout_payments, total, body.cashGiven)
    if method == "Cash" and cash < total:
        raise HTTPException(400, "Uang tunai kurang dari total")

    queue_number = body.queueNumber
    if queue_number is None and bill:
        queue_number = bill.queueNumber
    transaction_time = now_iso()
    trx = Transaction(
        id=await next_id(f"TRX-{local_date_str()}", 4), date=transaction_time,
        orderTime=bill.timestamp if bill else transaction_time, type=body.type,
        method=method, tableId=table_id, customerId=customer_id, total=total, items_json=items,
        userId=user.id, userName=user.name, cashGiven=cash, change=change, shiftId=shift["_id"] if shift else None,
        waiterName=wname, waiterId=wid, subtotal=subtotal, discount=subtotal - total, promoCode=promo["code"],
        promoDiscount=promo_amount, pointsRedeemed=pts["pointsRequired"], pointsDiscount=points_amount,
        tableName=table["name"] if table else "",
        customerName=customer["name"] if customer else (body.customerName or (bill.customerName if bill else "")),
        queueNumber=str(queue_number) if queue_number is not None else None,
        payments=checkout_payments,
        client_request_id=client_request_id,
    )
    discount_total = promo_amount + points_amount
    checkout_lines = checkout_journal_lines(total, method, items, checkout_payments, discount_total)
    checkout_codes = checkout_journal_account_codes(total, method, items, checkout_payments, discount_total)
    try:
        await db.connect()
        async with db.pool.acquire() as conn:
            async with conn.transaction():
                await db.transactions.insert_one(trx.to_mongo(), connection=conn)
                # Gerbang dipisah seperti di `finance.py`: transaksi diskon penuh
                # (total == 0, mis. promo komplimen `COMP`) tetap menjurnal
                # DEBIT `4-40100` + KREDIT `4-40000` tanpa baris kas/bank.
                if trx.total > 0 or discount_total > 0:
                    await post_checkout_journal_entries(
                        conn,
                        {
                            "transaction_id": trx.id,
                            "payment_method": trx.method,
                            "total": trx.total,
                            "journal_entries": legacy_checkout_journal_entries(checkout_lines, checkout_codes),
                        },
                    )
                await post_finance_source(
                    conn,
                    "transaction",
                    trx.id,
                    to_local_date(trx.date),
                    f"Penjualan {trx.id}",
                    user.id,
                    checkout_lines,
                    checkout_codes,
                )
                await consume_checkout_stock(
                    conn, items, source_id=trx.id, created_by=user.id,
                )
                total_hpp = sum(
                    Decimal(str(item.get("hpp", 0) or 0))
                    * Decimal(str(item.get("qty", 0) or 0))
                    for item in items
                )
                if total_hpp > 0:
                    await post_hpp_checkout(
                        conn,
                        {"transaction_id": trx.id, "total_hpp": total_hpp},
                    )
    except asyncpg.PostgresError as err:
        message = getattr(err, "message", None) or str(err)
        raise HTTPException(400, f"Checkout gagal: {message}") from err
    except ValueError as err:
        raise HTTPException(400, f"Checkout gagal: {err}") from err
    # Penulisan pasca-commit. Blok ini HANYA dijalankan oleh alur open bill
    # (`save_bill_items`/`mark_paid`) dan berada di luar `except` transaksi
    # database, sehingga kegagalannya (mis. `pgdb.update_one` melempar
    # ValueError "Kolom ... tidak ada di tabel ...") sebelumnya lolos sebagai
    # HTTP 500 mentah. Transaksi sudah tersimpan pada titik ini, jadi balas
    # error terklasifikasi + catat jejaknya agar tidak ambigu di klien.
    try:
        if not body.partial:
            old_items, old_w = (bill.items_json, (bill.waiterId, bill.waiterName)) if bill else ([], (None, ""))
            await log_order_diff(old_items, old_w, items, (wid, wname), "payment" if bill else "direct", trx.id)
        if remaining:
            if stale_table_occupancy:
                await free_table(table_id)
            await save_bill_items(bill, remaining)
        else:
            if bill:
                await db.open_bills.delete_one({"_id": bill.id})
            for tid in {bill.tableId if bill else None, table_id} - {None}:
                await mark_paid(tid, trx)
    except HTTPException:
        raise
    except Exception as err:
        logger.exception("Checkout gagal saat menyelesaikan open bill %s", bill.id if bill else "-")
        raise HTTPException(400, f"Checkout gagal: {err}") from err
    return trx


# ---------- Purchases ----------
@api.get("/purchases")
async def list_purchases(start: Optional[str] = None, end: Optional[str] = None,
                         _: User = Depends(ADMIN)):
    query = date_range_query(start, end)
    return [Purchase.from_mongo(d) for d in await db.purchases.find(query).sort("date", -1).to_list(1000)]


@api.post("/purchases")
async def create_purchase(body: PurchaseIn, user: User = Depends(ADMIN)):
    await db.connect()
    supplier = await db.pool.fetchrow(
        "select id, nama_supplier from public.master_suppliers where id = $1",
        body.supplier_id,
    )
    if supplier is None:
        raise HTTPException(404, "Supplier tidak ditemukan.")
    ids = list({i.inventoryId for i in body.items})
    inv = {d["_id"]: d async for d in db.inventory.find({"_id": {"$in": ids}})}
    missing = [i for i in ids if i not in inv]
    if missing:
        raise HTTPException(404, f"Bahan tidak ditemukan: {', '.join(missing)}")
    items = [{"inventoryId": i.inventoryId, "name": inv[i.inventoryId]["name"], "unit": inv[i.inventoryId]["unit"],
              "qty": i.qty, "cost_per_unit": i.cost_per_unit, "subtotal": i.qty * i.cost_per_unit} for i in body.items]
    gross_total = int(round(sum(i["subtotal"] for i in items)))
    discount_amount = int(round(body.discount_amount or 0))
    if discount_amount < 0 or discount_amount > gross_total:
        raise HTTPException(400, "Potongan pembelian tidak boleh melebihi total pembelian.")
    if discount_amount >= gross_total:
        discount_amount = max(gross_total - 1, 0)
    total_cost = gross_total - discount_amount
    purchase = Purchase(id=await next_id(f"PO-{local_date_str()}"),
                        date=to_utc_iso(body.date) if body.date else now_iso(),
                        supplier=supplier["nama_supplier"], supplier_id=supplier["id"],
                        items_json=items, total_cost=total_cost,
                        metode_pembayaran=body.metode_pembayaran,
                        status_pembayaran="belum_lunas" if body.metode_pembayaran == "credit" else "lunas",
                        sisa_utang=total_cost if body.metode_pembayaran == "credit" else 0,
                        userId=user.id, userName=user.name)
    try:
        async with db.pool.acquire() as conn:
            async with conn.transaction():
                if body.metode_pembayaran == "cash":
                    await require_cash_bank_funding_account(conn, body.sumber_dana_akun)
                # Snapshot stok sebelum insert: trigger `purchases_add_stock`
                # menambah stok AFTER INSERT, jadi selisih dihitung dari ini.
                stock_before_purchase = await inventory_stock_snapshot(conn, ids)
                await db.purchases.insert_one(purchase.to_mongo(), connection=conn)
                await log_purchase_stock_movements(
                    conn,
                    purchase.id,
                    ids,
                    stock_before_purchase,
                    created_by=user.id,
                )
                await post_finance_source(
                    conn,
                    "purchase",
                    purchase.id,
                    to_local_date(purchase.date),
                    f"Pembelian persediaan {purchase.id} - {purchase.supplier} (supplier_id={purchase.supplier_id})",
                    user.id,
                    purchase_journal_lines(
                        purchase.total_cost,
                        body.metode_pembayaran,
                        body.sumber_dana_akun,
                    ),
                    account_codes=[
                        ACCOUNT_PERSEDIAAN_BAHAN_ID,
                        "2-20001" if body.metode_pembayaran == "credit" else body.sumber_dana_akun,
                    ],
                )
                await post_purchase_journal(
                    conn,
                    purchase.total_cost,
                    body.metode_pembayaran,
                    body.sumber_dana_akun,
                    f"Pembelian persediaan {purchase.id} - {purchase.supplier} (supplier_id={purchase.supplier_id})",
                )
    except asyncpg.PostgresError:
        logger.exception(
            "Gagal menyimpan pembelian %s dengan metode %s",
            purchase.id,
            body.metode_pembayaran,
        )
        raise
    for inv_id in ids:
        await recalc_hpp_for_inventory(inv_id)
    return purchase


@app.get("/api/v1/finance/suppliers")
async def finance_suppliers(_: User = Depends(ADMIN)):
    await db.connect()
    rows = await db.pool.fetch(
        """
        select id, nama_supplier, kontak_person, nomor_telp, alamat
        from public.master_suppliers
        order by nama_supplier
        """
    )
    return [dict(row) for row in rows]


@app.post("/api/v1/finance/suppliers", status_code=201)
async def create_supplier(body: SupplierIn, _: User = Depends(ADMIN)):
    await db.connect()
    duplicate = await db.pool.fetchval(
        """
        select 1
        from public.master_suppliers
        where lower(btrim(nama_supplier)) = lower(btrim($1))
        limit 1
        """,
        body.nama_supplier,
    )
    if duplicate is not None:
        raise HTTPException(409, "Supplier dengan nama tersebut sudah terdaftar.")
    try:
        row = await db.pool.fetchrow(
            """
            insert into public.master_suppliers
              (nama_supplier, kontak_person, nomor_telp, alamat)
            values ($1, $2, $3, $4)
            returning id, nama_supplier, kontak_person, nomor_telp, alamat
            """,
            body.nama_supplier,
            body.kontak_person,
            body.nomor_telp,
            body.alamat,
        )
    except asyncpg.UniqueViolationError as err:
        raise HTTPException(
            409, "Supplier dengan nama tersebut sudah terdaftar."
        ) from err
    return dict(row)


@app.post("/api/v1/finance/debts/pay")
async def pay_purchase_debt(body: DebtPaymentIn, user: User = Depends(ADMIN)):
    await db.connect()
    payment_id = str(uuid4())
    paid_at = today_local()
    description = f"Pelunasan utang pembelian {body.purchase_id}"

    async with db.pool.acquire() as conn:
        async with conn.transaction():
            await require_cash_bank_funding_account(conn, body.sumber_dana_akun)
            purchase = await conn.fetchrow(
                """
                select id, sisa_utang, status_pembayaran
                from public.purchases
                where id = $1
                for update
                """,
                body.purchase_id,
            )
            if purchase is None:
                raise HTTPException(404, "Nota pembelian tidak ditemukan.")
            outstanding = int(purchase["sisa_utang"] or 0)
            if outstanding <= 0 or purchase["status_pembayaran"] == "lunas":
                raise HTTPException(409, "Nota pembelian sudah lunas.")
            if body.amount > outstanding:
                raise HTTPException(422, "Jumlah pembayaran melebihi sisa utang.")

            # Informasi saldo saja (tidak memblokir). Lihat catatan pada
            # pay_supplier: `jurnal_transaksi` bukan ledger resmi.
            cash_balance = await get_funding_account_balance(
                conn, body.sumber_dana_akun
            )
            saldo_setelah = cash_balance - Decimal(str(body.amount))

            remaining = outstanding - body.amount
            status = "lunas" if remaining <= 0 else "belum_lunas"
            await conn.execute(
                """
                update public.purchases
                set sisa_utang = $2, status_pembayaran = $3
                where id = $1
                """,
                body.purchase_id,
                remaining,
                status,
            )
            await post_finance_source(
                conn,
                "purchase_debt_payment",
                payment_id,
                paid_at,
                description,
                user.id,
                debt_payment_lines(body.amount, body.sumber_dana_akun),
                account_codes=["2-20001", body.sumber_dana_akun],
            )
            await post_debt_payment_journal(
                conn,
                body.amount,
                body.sumber_dana_akun,
                description,
            )

    return {
        "payment_id": payment_id,
        "purchase_id": body.purchase_id,
        "amount_paid": body.amount,
        "sisa_utang": remaining,
        "status_pembayaran": status,
        "saldo_sumber_dana": float(cash_balance),
        "saldo_setelah_pembayaran": float(saldo_setelah),
        "saldo_minus": saldo_setelah < 0,
    }


@app.post("/api/v1/finance/pay-supplier")
async def pay_supplier(body: SupplierPaymentIn, user: User = Depends(ADMIN)):
    amount = Decimal(str(body.jumlah_bayar))
    if amount != amount.to_integral_value():
        raise HTTPException(422, "Jumlah pembayaran harus berupa Rupiah bulat.")
    amount_int = int(amount)
    await db.connect()

    payment_id = uuid4()
    paid_at = today_local()
    description = f"Pembayaran utang supplier {body.purchase_id}"

    async with db.pool.acquire() as conn:
        async with conn.transaction():
            await require_cash_bank_funding_account(conn, body.sumber_dana_akun)
            purchase = await conn.fetchrow(
                """
                select id, sisa_utang, status_pembayaran
                from public.purchases
                where id = $1
                for update
                """,
                body.purchase_id,
            )
            if purchase is None:
                raise HTTPException(404, "Nota pembelian tidak ditemukan.")

            outstanding = Decimal(str(purchase["sisa_utang"] or 0))
            if outstanding <= 0 or purchase["status_pembayaran"] == "lunas":
                raise HTTPException(409, "Nota pembelian sudah lunas.")
            if amount > outstanding:
                raise HTTPException(400, "Jumlah pembayaran melebihi sisa utang aktual.")

            # Saldo sumber dana hanya dilaporkan sebagai informasi, TIDAK
            # memblokir pembayaran. Validasi lama membaca `jurnal_transaksi`
            # (tabel legacy yang hanya menerima sisi kas keluar) sehingga
            # saldo akun kas selalu negatif dan pembayaran sah ikut ditolak
            # dengan pesan saldo tidak mencukupi. Ledger resmi adalah
            # `general_ledger`; kas fisik bisa saja tersedia walau saldo
            # ledger belum tercatat, jadi pembayaran tetap diizinkan.
            cash_balance = await get_funding_account_balance(
                conn, body.sumber_dana_akun
            )
            saldo_setelah = cash_balance - amount

            updated_purchase = await conn.fetchrow(
                """
                update public.purchases
                set
                  sisa_utang = sisa_utang - $2::numeric,
                  status_pembayaran = case
                    when (sisa_utang - $2::numeric) <= 0 then 'lunas'
                    else 'belum_lunas'
                  end
                where id = $1
                returning sisa_utang, status_pembayaran
                """,
                body.purchase_id,
                amount,
            )
            remaining = int(updated_purchase["sisa_utang"])
            status = updated_purchase["status_pembayaran"]
            await conn.execute(
                """
                insert into public.supplier_payments
                  (id, purchase_id, sumber_dana_akun, jumlah_bayar)
                values ($1, $2, $3, $4)
                """,
                payment_id,
                body.purchase_id,
                body.sumber_dana_akun,
                amount_int,
            )
            await post_finance_source(
                conn,
                "purchase_debt_payment",
                str(payment_id),
                paid_at,
                description,
                user.id,
                debt_payment_lines(amount, body.sumber_dana_akun),
                account_codes=["2-20001", body.sumber_dana_akun],
            )
            await post_debt_payment_journal(
                conn,
                amount,
                body.sumber_dana_akun,
                description,
            )

    return {
        "payment_id": str(payment_id),
        "purchase_id": body.purchase_id,
        "jumlah_bayar": amount_int,
        "sisa_utang": int(remaining),
        "status_pembayaran": status,
        "saldo_sumber_dana": float(cash_balance),
        "saldo_setelah_pembayaran": float(saldo_setelah),
        "saldo_minus": saldo_setelah < 0,
    }


# ---------- Expenses ----------
def ojol_markup_percent() -> float:
    """Normalisasi persentase markup Ojol global (env ``OJOL_MARKUP_PERCENT``).

    Nilai default ``OJOL_MARKUP_PERCENT``, dijepit ke rentang 0..1000 agar salah
    ketik di environment tidak merusak harga. Dipakai sebagai fallback ketika
    kolom pengaturan di database belum diisi.
    """
    try:
        value = float(os.environ.get("OJOL_MARKUP_PERCENT", OJOL_MARKUP_PERCENT))
    except (TypeError, ValueError):
        value = float(OJOL_MARKUP_PERCENT)
    return max(0.0, min(value, 1000.0))


def normalize_ojol_markup(value, fallback: Optional[float] = None) -> float:
    """Jepit nilai markup Ojol ke rentang aman 0..1000 (fallback ke env)."""
    base = ojol_markup_percent() if fallback is None else fallback
    try:
        num = float(value)
    except (TypeError, ValueError):
        return max(0.0, min(float(base), 1000.0))
    return max(0.0, min(num, 1000.0))


async def load_ojol_markup_percent(connection=None) -> float:
    """Baca persentase markup Ojol global dari tabel pengaturan `app_profile`.

    Hanya kolom pada tabel pengaturan (bukan tabel transaksional inti POS).
    Fallback ke env/konstanta bila kolom belum tersedia atau query gagal.
    """
    try:
        if connection is not None:
            row = await connection.fetchrow('select ojol_markup_percent from public.app_profile where id = 1')
            raw = row["ojol_markup_percent"] if row else None
        else:
            doc = await db.app_profile.find_one({"_id": 1})
            raw = doc.get("ojol_markup_percent") if doc else None
        if raw is None:
            return ojol_markup_percent()
        return normalize_ojol_markup(raw)
    except Exception:
        logger.warning("Gagal membaca ojol_markup_percent, memakai fallback env", exc_info=True)
        return ojol_markup_percent()


@api.get("/settings/ojol-markup")
async def get_ojol_markup(_: User = Depends(ANY)):
    """Baca konfigurasi markup Ojol global (tabel pengaturan `app_profile`)."""
    return {"markup_percent": await load_ojol_markup_percent()}


class OjolMarkupIn(BaseModel):
    markup_percent: float = Field(ge=0, le=1000)


@api.put("/settings/ojol-markup")
async def update_ojol_markup(body: OjolMarkupIn, _: User = Depends(ADMIN)):
    """Simpan persentase markup Ojol global ke kolom pengaturan `app_profile`."""
    value = normalize_ojol_markup(body.markup_percent)
    await db.app_profile.update_one({"_id": 1}, {"$set": {"ojol_markup_percent": value}}, upsert=True)
    return {"markup_percent": value}


class AppProfileIn(BaseModel):
    app_name: str = Field(min_length=1, max_length=120)
    logo_url: str = Field("", max_length=1000)
    address: str = Field("", max_length=500)
    phone: str = Field("", max_length=50)
    additional_info: str = Field("", max_length=1000)
    printerDapur: str = Field("", max_length=120)
    printerKasir: str = Field("", max_length=120)
    cetakOtomatis: bool = False
    queueResetPeriod: Literal["daily", "weekly", "monthly", "yearly"] = "daily"


class AppProfilePrintersIn(BaseModel):
    printerDapur: Optional[str] = Field(None, max_length=120)
    printerKasir: Optional[str] = Field(None, max_length=120)


PROFILE_TEXT_FIELDS = ("app_name", "logo_url", "address", "phone", "additional_info", "printerDapur", "printerKasir")


@api.get("/app-profile")
async def get_app_profile(_: User = Depends(ANY)):
    try:
        d = await db.app_profile.find_one({"_id": 1}) or {}
        return {
            **{k: d.get(k) or "" for k in PROFILE_TEXT_FIELDS},
            "cetakOtomatis": bool(d.get("cetakOtomatis", False)),
            "queueResetPeriod": normalize_queue_reset_period(d.get("queueResetPeriod")),
        }
    except Exception as err:
        logger.exception("Failed to load app profile")
        return JSONResponse(status_code=500, content={"error": str(err)})


@api.get("/app-profile/branding")
async def get_app_branding():
    try:
        d = await db.app_profile.find_one({"_id": 1}) or {}
        return {"app_name": d.get("app_name") or "", "logo_url": d.get("logo_url") or ""}
    except Exception as err:
        logger.exception("Failed to load app branding")
        return JSONResponse(status_code=500, content={"error": str(err)})


@api.put("/app-profile")
async def update_app_profile(body: AppProfileIn, _: User = Depends(ADMIN)):
    try:
        data = {k: getattr(body, k).strip() for k in PROFILE_TEXT_FIELDS}
        data["cetakOtomatis"] = body.cetakOtomatis
        data["queueResetPeriod"] = normalize_queue_reset_period(body.queueResetPeriod)
        await db.app_profile.update_one({"_id": 1}, {"$set": data}, upsert=True)
        return data
    except Exception as err:
        logger.exception("Failed to save app profile")
        return JSONResponse(status_code=500, content={"error": str(err)})


@api.post("/queue-number")
async def create_queue_number(_: User = Depends(ANY)):
    """Nomor urut pesanan berikutnya sesuai periode reset yang aktif.

    Counter disimpan terpisah per periode (`QUEUE-<kunci periode>`), sehingga
    penomoran otomatis kembali ke 1 saat hari/pekan/bulan/tahun berganti tanpa
    menghapus data nomor mana pun.
    """
    try:
        period = await load_queue_reset_period()
        return {"queueNumber": await next_queue_number(period), "period": period}
    except Exception as err:
        logger.exception("Failed to allocate queue number")
        return JSONResponse(status_code=500, content={"error": str(err)})


@api.put("/app-profile/printers")
async def update_app_profile_printers(body: AppProfilePrintersIn, _: User = Depends(ANY)):
    try:
        data = body.model_dump(exclude_unset=True)
        if not data or any(value is None or not value.strip() for value in data.values()):
            raise HTTPException(422, "Pilih setidaknya satu nama printer yang valid")
        data = {key: value.strip() for key, value in data.items()}
        await db.app_profile.update_one({"_id": 1}, {"$set": data}, upsert=True)
        return data
    except HTTPException:
        raise
    except Exception as err:
        logger.exception("Failed to save printer settings")
        return JSONResponse(status_code=500, content={"error": str(err)})


@api.get("/expenses")
async def list_expenses(start: Optional[str] = None, end: Optional[str] = None,
                        _: User = Depends(ADMIN)):
    query = date_range_query(start, end)
    return [Expense.from_mongo(d) for d in await db.expenses.find(query).sort("date", -1).to_list(1000)]


@api.get("/expense-categories")
async def list_expense_categories(_: User = Depends(STAFF)):
    return [{"id": d["_id"], "name": d["name"]} for d in await db.expense_categories.find().sort("_id", 1).to_list(None)]


@api.post("/expenses")
async def create_expense(body: ExpenseIn, user: User = Depends(ADMIN)):
    cat = await db.expense_categories.find_one({"_id": body.category_id})
    if not cat:
        raise HTTPException(400, "Kategori pengeluaran tidak ditemukan")
    # Stempel waktu `expenses.date` WAJIB memakai zona lokal WITA (Asia/Makassar)
    # agar tanggal kalender yang tersimpan tidak bergeser 8 jam dari UTC.
    exp = Expense(id=await next_id("EXP"), date=to_local_iso(body.date) if body.date else now_local_iso(), category=cat["name"],
                  category_id=cat["_id"], description=body.description, amount=body.amount, userId=user.id, userName=user.name)
    await db.connect()
    async with db.pool.acquire() as conn:
        async with conn.transaction():
            await db.expenses.insert_one(exp.to_mongo(), connection=conn)
            expense_account_code = await resolve_expense_account_code(
                conn, exp.category, exp.category_id
            )
            await post_finance_source(
                conn,
                "expense",
                exp.id,
                to_local_date(exp.date),
                exp.description.strip() or f"Pengeluaran {exp.category}",
                user.id,
                expense_lines(exp.category, exp.amount),
                expense_account_codes(exp.amount, expense_account_code),
            )
            expense_description = " - ".join(
                part for part in (exp.category.strip(), exp.description.strip()) if part
            )
            await post_cash_expense_journal(
                conn, exp.amount, expense_description, expense_account_code
            )
    return exp


@api.delete("/expenses/{eid}")
async def delete_expense(eid: str, _: User = Depends(ADMIN)):
    await db.connect()
    async with db.pool.acquire() as conn:
        async with conn.transaction():
            deleted = await conn.fetchval(
                "delete from public.expenses where id = $1 returning id",
                eid,
            )
            if deleted is None:
                raise HTTPException(404, "Pengeluaran tidak ditemukan")
            await conn.execute(
                "delete from public.general_ledger where source_type = 'expense' and source_id = $1",
                eid,
            )
    return {"ok": True}


# ---------- Financial accounting ----------
def finance_period_bounds(
    start: Optional[date],
    end: Optional[date],
    month: Optional[int],
    year: Optional[int],
):
    if (start is None) != (end is None):
        raise HTTPException(422, "Tanggal mulai dan tanggal selesai harus diisi bersama.")
    if (month is None) != (year is None):
        raise HTTPException(422, "Bulan dan tahun harus diisi bersama.")
    if start is not None and month is not None:
        raise HTTPException(422, "Gunakan rentang tanggal atau periode bulan, bukan keduanya.")
    if start is not None:
        if end is None or end < start:
            raise HTTPException(422, "Tanggal selesai tidak boleh sebelum tanggal mulai.")
        return start, end + timedelta(days=1)
    if month is not None:
        if year is None or not 1 <= month <= 12 or not 1 <= year <= 9999:
            raise HTTPException(422, "Bulan atau tahun tidak valid.")
        try:
            period_start = date(year, month, 1)
            period_end = date(year + (1 if month == 12 else 0), month % 12 + 1, 1)
        except ValueError as error:
            raise HTTPException(422, "Bulan atau tahun tidak valid.") from error
        return period_start, period_end
    return None, None


async def require_cash_bank_funding_account(connection, account_code: str) -> dict[str, Any]:
    accounts = await get_cash_bank_accounts(connection, account_code)
    if len(accounts) != 1:
        raise HTTPException(422, "Sumber dana harus berupa akun kas atau bank yang valid.")
    return accounts[0]


@api.post("/finance/journals")
async def create_finance_journal(body: JournalIn, user: User = Depends(ADMIN)):
    await db.connect()
    account_names = list({line.accountName.strip() for line in body.lines})
    account_codes = list({line.accountCode.strip() for line in body.lines if line.accountCode})
    try:
        accounts = await db.pool.fetch(
            """
            select
              coalesce(
                nullif(btrim(to_jsonb(account)->>'id'), ''),
                nullif(btrim(to_jsonb(account)->>'account_id'), '')
              ) as id,
              coalesce(
                nullif(btrim(to_jsonb(account)->>'account_name'), ''),
                nullif(btrim(to_jsonb(account)->>'nama_akun'), ''),
                nullif(btrim(to_jsonb(account)->>'name'), '')
              ) as account_name,
              coalesce(
                nullif(btrim(to_jsonb(account)->>'account_code'), ''),
                nullif(btrim(to_jsonb(account)->>'kode_akun'), ''),
                nullif(btrim(to_jsonb(account)->>'code'), ''),
                nullif(btrim(to_jsonb(account)->>'kode'), '')
              ) as account_code,
              coalesce(
                nullif(btrim(to_jsonb(account)->>'account_category'), ''),
                nullif(btrim(to_jsonb(account)->>'kategori_akun'), ''),
                nullif(btrim(to_jsonb(account)->>'category'), '')
              ) as account_category
            from public.chart_of_accounts as account
            where coalesce(
                nullif(btrim(to_jsonb(account)->>'account_name'), ''),
                nullif(btrim(to_jsonb(account)->>'nama_akun'), ''),
                nullif(btrim(to_jsonb(account)->>'name'), '')
              ) = any($1::text[])
               or coalesce(
                nullif(btrim(to_jsonb(account)->>'account_code'), ''),
                nullif(btrim(to_jsonb(account)->>'kode_akun'), ''),
                nullif(btrim(to_jsonb(account)->>'code'), ''),
                nullif(btrim(to_jsonb(account)->>'kode'), '')
              ) = any($2::text[])
            """,
            account_names,
            account_codes,
        )
    except asyncpg.PostgresError as error:
        logger.exception("Gagal membaca Chart of Accounts untuk jurnal manual")
        if error.sqlstate in {"42703", "42P01", "42804", "42883"}:
            raise HTTPException(422, "Skema Chart of Accounts tidak sesuai untuk membuat jurnal.") from error
        raise HTTPException(500, "Gagal memuat Chart of Accounts untuk membuat jurnal.") from error
    accounts_by_code = {}
    accounts_by_name = {}
    for row in accounts:
        code = str(row["account_code"] or "").strip()
        name = str(row["account_name"] or "").strip()
        if not code or not name or code in accounts_by_code:
            raise HTTPException(422, "Chart of accounts memiliki kode/nama kosong atau kode akun duplikat.")
        accounts_by_code[code] = row
        accounts_by_name.setdefault(name, []).append(row)

    resolved_lines = []
    for line in body.lines:
        if line.accountCode:
            account = accounts_by_code.get(line.accountCode.strip())
        else:
            matches = accounts_by_name.get(line.accountName.strip(), [])
            account = matches[0] if len(matches) == 1 else None
        expected_type = (
            account_type_from_category(account["account_category"], account["account_code"])
            if account is not None
            else None
        )
        if expected_type is None:
            raise HTTPException(
                422,
                f"Akun '{line.accountName}' tidak ditemukan, ambigu, atau kategorinya belum didukung.",
            )
        if line.accountType != expected_type:
            raise HTTPException(422, f"Kelompok akun '{line.accountName}' tidak sesuai dengan chart of accounts.")
        resolved_account = dict(account)
        raw_account_id = account.get("id")
        if raw_account_id is not None:
            try:
                resolved_account["id"] = UUID(str(raw_account_id))
            except (TypeError, ValueError) as error:
                raise HTTPException(
                    422,
                    f"Akun '{line.accountName}' memiliki ID Chart of Accounts yang tidak valid.",
                ) from error
        else:
            resolved_account["id"] = None
        resolved_lines.append((line, resolved_account))

    entry_id = uuid4()
    values = [
        (
            entry_id,
            body.date,
            body.description.strip(),
            account["account_name"],
            line.accountType,
            account["account_code"],
            account["id"],
            line.debit,
            line.credit,
            user.id,
            str(entry_id),
        )
        for line, account in resolved_lines
    ]
    try:
        async with db.pool.acquire() as connection:
            async with connection.transaction():
                await connection.executemany(
                    """
                    insert into public.general_ledger
                      (entry_id, transaction_date, entry_date, description, account_name, account_type,
                       account_code, account_id, debit, credit, debit_amount, credit_amount,
                       created_by, source_type, source_id, reference_number)
                    values ($1, $2, $2, $3, $4, $5, $6, $7, $8, $9, $8, $9, $10, NULL, $11, NULL)
                    """,
                    values,
                )
    except asyncpg.PostgresError as error:
        logger.exception(
            "Gagal menulis jurnal manual general_ledger "
            "source_type=NULL source_id=%s entry_id=%s",
            entry_id, entry_id,
        )
        if error.sqlstate in {"P0001", "23514", "42703", "42P01", "42804", "42883"}:
            raise HTTPException(
                422,
                "Jurnal ditolak oleh validasi integritas buku besar atau skema database. Periksa keseimbangan dan Chart of Accounts.",
            ) from error
        if error.sqlstate == "23505":
            raise HTTPException(409, "Jurnal dengan sumber yang sama sudah tersimpan.") from error
        raise HTTPException(500, "Gagal menyimpan jurnal karena masalah pada database.") from error
    except Exception:
        logger.exception(
            "Gagal menulis jurnal manual general_ledger "
            "source_type=NULL source_id=%s entry_id=%s",
            entry_id, entry_id,
        )
        raise
    return {"entryId": str(entry_id), "rowsInserted": len(values)}


@api.get("/finance/accounts")
async def finance_accounts(_: User = Depends(ADMIN)):
    await db.connect()
    rows = await db.pool.fetch(
        """
        select account_name, account_code, account_category
        from public.chart_of_accounts
        where nullif(btrim(account_name), '') is not null
        order by account_name, account_code
        """
    )
    return [
        {
            **dict(row),
            "account_type": account_type_from_category(row["account_category"], row["account_code"]),
        }
        for row in rows
    ]


@api.get("/finance/funding-accounts")
async def finance_funding_accounts(_: User = Depends(ADMIN)):
    await db.connect()
    return await get_cash_bank_accounts(db.pool)


@api.get("/finance/account-balances")
async def finance_account_balances(_: User = Depends(ADMIN)):
    await db.connect()
    return await get_account_balances(db.pool)


@api.get("/finance/chart-of-accounts")
async def finance_chart_of_accounts(
    start_date: Optional[date] = None,
    end_date: Optional[date] = None,
    _: User = Depends(ADMIN),
):
    if (start_date is None) != (end_date is None):
        raise HTTPException(422, "Tanggal mulai dan tanggal selesai harus diisi bersama.")
    if start_date and end_date and end_date < start_date:
        raise HTTPException(422, "Tanggal selesai tidak boleh sebelum tanggal mulai.")
    await db.connect()
    return await get_chart_of_accounts(db.pool, start_date, end_date)


@api.get("/finance/cash-flow")
async def finance_cash_flow(_: User = Depends(ADMIN)):
    await db.connect()
    return await get_cash_bank_balances(db.pool)


@app.get("/api/v1/finance/dashboard-summary")
async def finance_dashboard_summary(response: Response, _: User = Depends(ADMIN)):
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
    try:
        await db.connect()
        data = await get_dashboard_neraca_kas(db.pool)
    except Exception as error:
        logger.exception("Failed to load finance dashboard summary")
        raise HTTPException(500, "Gagal memuat ringkasan dashboard keuangan.") from error
    return {"status": "success", "data": data}


@app.get("/api/v1/finance/position-summary")
async def finance_position_summary(
    response: Response,
    as_of_date: Optional[date] = None,
    end_date: Optional[date] = None,
    _: User = Depends(ADMIN),
):
    """Posisi keuangan (neraca) kumulatif sampai ``as_of_date``.

    Saldo ditarik dari awal usaha (seluruh general_ledger) hingga tanggal acuan,
    bukan mutasi per rentang tanggal. Laba berjalan kumulatif sudah dimasukkan
    ke ekuitas sehingga Aset = Liabilitas + Ekuitas. ``end_date`` tetap diterima
    sebagai alias agar pemanggil lama tidak patah.
    """
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
    try:
        await db.connect()
        data = await get_financial_position_summary(db.pool, as_of_date, end_date)
    except Exception as error:
        logger.exception("Failed to load finance position summary")
        raise HTTPException(500, "Gagal memuat ringkasan posisi keuangan.") from error
    return {"status": "success", "data": data}


@app.get("/api/v1/finance/recent-transactions")
async def finance_recent_transactions(
    start_date: Optional[date] = None,
    end_date: Optional[date] = None,
    _: User = Depends(ADMIN),
):
    if (start_date is None) != (end_date is None):
        raise HTTPException(422, "Tanggal mulai dan tanggal selesai harus diisi bersama.")
    if start_date and end_date and end_date < start_date:
        raise HTTPException(422, "Tanggal selesai tidak boleh sebelum tanggal mulai.")
    try:
        await db.connect()
        data = await get_recent_finance_transactions(db.pool, start_date, end_date)
    except Exception as error:
        logger.exception("Failed to load recent finance transactions")
        raise HTTPException(500, "Gagal memuat transaksi keuangan terbaru.") from error
    return {"status": "success", "data": data}


@api.get("/finance/cash-flow-statement")
async def finance_cash_flow_statement(
    start: date,
    end: date,
    _: User = Depends(ADMIN),
):
    if end < start:
        raise HTTPException(422, "Tanggal selesai tidak boleh sebelum tanggal mulai.")
    await db.connect()
    return await get_laporan_arus_kas(db.pool, start, end)


@api.get("/finance/balance-sheet")
async def finance_balance_sheet(
    start: Optional[date] = None,
    end: Optional[date] = None,
    month: Optional[int] = None,
    year: Optional[int] = None,
    _: User = Depends(ADMIN),
):
    period_start, period_end = finance_period_bounds(start, end, month, year)
    await db.connect()
    rows = await db.pool.fetch(
        """
        with classified_ledger as (
          select
            ledger.account_code,
            ledger.account_name,
                        coalesce(nullif(ledger.debit_amount, 0), ledger.debit, 0) as debit,
                        coalesce(nullif(ledger.credit_amount, 0), ledger.credit, 0) as credit,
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
            end as account_type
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
                    where ($1::date is null or ledger.transaction_date >= $1)
                        and ($2::date is null or ledger.transaction_date < $2)
        ),
        account_balances as (
          select
            account_code,
            account_name,
            account_type,
            sum(case when account_type = 'asset' then debit - credit else credit - debit end) as balance
          from classified_ledger
          where account_type in ('asset', 'liability', 'equity')
          group by account_code, account_name, account_type
          having sum(case when account_type = 'asset' then debit - credit else credit - debit end) <> 0
        ),
        profit_loss as (
          select coalesce(sum(
            case when account_type = 'revenue' then credit - debit else debit - credit end
          ), 0) as net_profit
          from classified_ledger
          where account_type in ('revenue', 'expense')
        )
        select account_code, account_name, account_type, balance
        from account_balances
        union all
        select null, 'Laba tahun berjalan', 'equity', net_profit
        from profit_loss
        where net_profit <> 0
        order by account_type, account_name
        """,
        period_start,
        period_end,
    )
    return [dict(row) for row in rows]


@api.get("/finance/profit-loss")
async def finance_profit_loss(
    start: Optional[date] = None,
    end: Optional[date] = None,
    month: Optional[int] = None,
    year: Optional[int] = None,
    _: User = Depends(ADMIN),
):
    period_start, period_end = finance_period_bounds(start, end, month, year)
    if period_start is None or period_end is None:
        today = today_local()
        period_start, period_end = finance_period_bounds(None, None, today.month, today.year)
    await db.connect()
    return await get_profit_and_loss_report(db.pool, period_start, period_end)


# ---------- Reports ----------
@api.get("/reports/summary")
async def report_summary(start: str, end: str, tz_offset: int = -480, _: User = Depends(ADMIN)):
    # tz_offset mengikuti konvensi JavaScript getTimezoneOffset() (menit, WITA = -480).
    # Default -480 agar bucket harian memakai tanggal kalender Asia/Makassar.
    rng = {"$gte": to_utc_iso(start), "$lt": to_utc_iso(end)}
    txs = await db.transactions.find({"date": rng}).to_list(None)
    # Transaksi yang di-void dikeluarkan dari agregasi pendapatan/HPP/metode/
    # harian: penjualan + HPP-nya sudah dibalik oleh entri jurnal pembalik
    # (finance.reverse_checkout_journal_entries) sehingga tidak boleh ikut
    # terhitung (akan dobel). Sebelum migrasi kolom `status`, tidak ada yang
    # terfilter sehingga perilaku lama tetap sama.
    txs = exclude_void_transactions(txs)
    exps = await db.expenses.find({"date": rng}).to_list(None)
    purchases = await db.purchases.find({"date": rng}).to_list(None)

    by_method, by_type, exp_cat = defaultdict(float), defaultdict(float), defaultdict(float)
    products = {}
    daily = defaultdict(lambda: {"revenue": 0.0, "cogs": 0.0, "count": 0})
    revenue = cogs = 0.0
    for t in txs:
        t_cogs = sum(i["hpp"] * i["qty"] for i in t["items_json"])
        revenue += t["total"]
        cogs += t_cogs
        legs = t.get("payments") or [{"method": t["method"], "amount": t["total"]}]
        for leg in legs:
            by_method[leg["method"]] += leg["amount"]
        by_type[t["type"]] += t["total"]
        day = (datetime.fromisoformat(t["date"]) - timedelta(minutes=tz_offset)).strftime("%Y-%m-%d")
        daily[day]["revenue"] += t["total"]
        daily[day]["cogs"] += t_cogs
        daily[day]["count"] += 1
        for i in t["items_json"]:
            variant_id = i.get("variantId")
            variant_name = i.get("variantName") or ""
            product_key = (i["productId"], variant_id if variant_id is not None else variant_name)
            p = products.setdefault(product_key, {
                "productId": i["productId"], "variantId": variant_id, "name": i["productName"],
                "variantName": variant_name, "qty": 0, "revenue": 0.0, "profit": 0.0,
            })
            p["qty"] += i["qty"]
            p["revenue"] += i["price"] * i["qty"]
            p["profit"] += (i["price"] - i["hpp"]) * i["qty"]
    for e in exps:
        exp_cat[e["category"]] += e["amount"]
    expense_total = sum(exp_cat.values())
    return {
        "revenue": revenue, "cogs": cogs, "gross_profit": revenue - cogs, "expenses": expense_total,
        "net_profit": revenue - cogs - expense_total, "purchases": sum(p["total_cost"] for p in purchases),
        "transaction_count": len(txs), "avg_ticket": revenue / len(txs) if txs else 0,
        "by_method": [{"method": k, "total": v} for k, v in sorted(by_method.items(), key=lambda x: -x[1])],
        "by_type": [{"type": k, "total": v} for k, v in by_type.items()],
        "top_products": sorted(products.values(), key=lambda x: -x["qty"])[:8],
        "daily": [{"date": k, **v, "profit": v["revenue"] - v["cogs"]} for k, v in sorted(daily.items())],
        "expenses_by_category": [{"category": k, "total": v} for k, v in sorted(exp_cat.items(), key=lambda x: -x[1])],
    }


# ---------- Schema ----------
COLLECTIONS = ["products", "tables", "transactions", "customers", "inventory", "recipes", "purchases", "expenses", "users", "open_bills", "void_logs", "table_activity_logs", "shifts", "cash_movements", "sales_targets", "waiter_shifts", "order_logs"]


@api.get("/schema")
async def schema_counts(_: User = Depends(ADMIN)):
    return {"counts": {c: await db[c].count_documents({}) for c in COLLECTIONS}}


app.include_router(api)
app.include_router(shifts_router)
app.include_router(targets_router)
app.include_router(discounts_router)
app.include_router(variants_router)
app.include_router(coa_router)
app.include_router(reports_router)
app.include_router(chat_router)
app.include_router(journal_report_router)
app.include_router(closing_book_router)

configured_origins = [
    origin.strip().rstrip("/")
    for origin in os.environ.get("CORS_ORIGINS", "").split(",")
    if origin.strip()
]
for origin in (
    "https://babbapos.vercel.app",
    "http://localhost:3000",
    "http://127.0.0.1:3000",
    # Capacitor Android WebView origins (androidScheme default "https", custom/legacy schemes).
    "https://localhost",
    "http://localhost",
    "capacitor://localhost",
):
    if origin not in configured_origins:
        configured_origins.append(origin)

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s")


@app.on_event("startup")
async def startup():
    await seed_all()


@app.on_event("shutdown")
async def shutdown_db_client():
    await client.close()


app = CORSMiddleware(
    app=app,
    allow_credentials=True,
    allow_origins=configured_origins,
    allow_methods=["*"],
    allow_headers=["*"],
)
