"""Bizományosi kávé-raktár: termékek + partnerenkénti külső raktárkészlet.

A partner a "külső raktár": ide töltünk fel terméket (pl. kávét) kg-ban. A
termék gramm/adag beállításából a rendszer kiszámolja, hány adag készíthető.
Az elszámolás (settlements.py-ben) a fizikai leltár alapján számolja a fogyást
és adag × ár/adag alapon számláz.
"""

from __future__ import annotations

import logging
import math
import uuid
from datetime import UTC, date, datetime, time, timedelta

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import (
    DateTime,
    delete as sa_delete,
    func as sa_func,
    select,
    type_coerce,
    update as sa_update,
)
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user, is_manager, record_audit, require_perm, require_role
from app.db import get_db
from app.services.wfm import license as license_service
from app.models import (
    Asset,
    AssetMovement,
    Partner,
    PartnerPrice,
    PartnerStock,
    Product,
    ProductPriceLog,
    Settlement,
    SettlementLine,
    SettlementMachine,
    StockMovement,
    User,
)

logger = logging.getLogger(__name__)

products_router = APIRouter()  # /api/products
stock_router = APIRouter()  # /api/partners (kiegészíti az inventory partner-útvonalait)
settlements_router = APIRouter()  # /api/settlements

PAYMENT_METHODS = ("cash", "card", "transfer", "cod")


# ─── Termékek ────────────────────────────────────────────────────────────────


class ProductBody(BaseModel):
    name: str = Field(min_length=1, max_length=256)
    # Cikkszám — minden termék-keresőben szűrhető rá.
    code: str | None = Field(default=None, max_length=32)
    # Csoport (pl. Kávék, Kávégépek, Alkatrészek, Kellékek) — szabad szöveg.
    category: str | None = Field(default=None, max_length=64)
    unit: str = Field(default="kg", max_length=16)
    grams_per_portion: int = Field(default=7, ge=1, le=100000)
    price_per_portion: float = Field(default=0.0, ge=0)
    vat_percent: int = Field(default=27, ge=0, le=100)
    # Bizományos (kávé): fogyás alapján számoljuk el; minden más termék
    # átadáskor/kiszállításkor azonnal fizetendő ELADÁS.
    is_consignment: bool = False
    low_stock_threshold: float | None = Field(default=None, ge=0)
    purchase_price: float | None = Field(default=None, ge=0)  # Ft/kg (nettó)
    shelf_life_days: int | None = Field(default=None, ge=1, le=3650)  # 177. kör: eltarthatóság (nap)
    is_active: bool = True
    notes: str | None = None


class ProductOut(BaseModel):
    id: str
    name: str
    code: str | None = None
    category: str | None
    unit: str
    grams_per_portion: int
    price_per_portion: float
    vat_percent: int
    is_consignment: bool
    low_stock_threshold: float | None
    purchase_price: float | None
    shelf_life_days: int | None = None
    is_active: bool
    notes: str | None


def _product_out(p: Product) -> ProductOut:
    return ProductOut(
        id=str(p.id),
        name=p.name,
        code=p.code,
        category=p.category,
        unit=p.unit,
        grams_per_portion=p.grams_per_portion,
        price_per_portion=p.price_per_portion,
        vat_percent=p.vat_percent,
        is_consignment=p.is_consignment,
        low_stock_threshold=p.low_stock_threshold,
        purchase_price=p.purchase_price,
        shelf_life_days=p.shelf_life_days,
        is_active=p.is_active,
        notes=p.notes,
    )


async def _get_product_or_404(db: AsyncSession, product_id: str) -> Product:
    try:
        pid = uuid.UUID(product_id)
    except ValueError:
        raise HTTPException(status_code=404, detail={"code": "product.not_found"})
    p = (await db.execute(select(Product).where(Product.id == pid))).scalar_one_or_none()
    if p is None:
        raise HTTPException(status_code=404, detail={"code": "product.not_found"})
    return p


class LowStockOut(BaseModel):
    partner_id: str
    partner_name: str
    product_id: str
    product_name: str
    unit: str
    quantity: float
    threshold: float


@products_router.get("/low-stock", response_model=list[LowStockOut])
async def low_stock(
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_perm("settlements")),
):
    """Küszöb alatti partner-készletek: hol fogy ki hamarosan a termék.
    A legkisebb (küszöbhöz mért) készletek elöl."""
    # Küszöb: partnerenkénti felülírás (partner_stock.min_quantity), ha nincs,
    # a termék globális low_stock_threshold-ja.
    threshold = sa_func.coalesce(PartnerStock.min_quantity, Product.low_stock_threshold)
    rows = (
        await db.execute(
            select(PartnerStock, Product, Partner.name)
            .join(Product, Product.id == PartnerStock.product_id)
            .join(Partner, Partner.id == PartnerStock.partner_id)
            .where(
                threshold.is_not(None),
                Product.is_active.is_(True),
                Partner.is_active.is_(True),
                PartnerStock.quantity <= threshold,
            )
        )
    ).all()
    out = [
        LowStockOut(
            partner_id=str(stock.partner_id),
            partner_name=partner_name,
            product_id=str(product.id),
            product_name=product.name,
            unit=product.unit,
            quantity=stock.quantity,
            threshold=(
                stock.min_quantity
                if stock.min_quantity is not None
                else (product.low_stock_threshold or 0.0)
            ),
        )
        for stock, product, partner_name in rows
    ]
    out.sort(key=lambda r: r.quantity - r.threshold)
    return out


@products_router.get("", response_model=list[ProductOut])
async def list_products(
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_perm("products")),
):
    rows = (await db.execute(select(Product).order_by(Product.name))).scalars().all()
    return [_product_out(p) for p in rows]


def _log_price(db: AsyncSession, p: Product, source: str = "manual") -> None:
    """Árváltozás naplózása — a történet évek alatt statisztikává érik."""
    db.add(ProductPriceLog(
        product_id=p.id,
        price_per_portion=p.price_per_portion,
        purchase_price=p.purchase_price,
        source=source,
    ))


@products_router.post("", response_model=ProductOut, status_code=201)
async def create_product(
    body: ProductBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_perm("products")),
):
    p = Product(**body.model_dump())
    db.add(p)
    await db.flush()
    _log_price(db, p)
    await record_audit(
        db, actor=actor, action="product.create", entity_type="product",
        entity_id=str(p.id), request=request,
    )
    await db.commit()
    return _product_out(p)


@products_router.patch("/{product_id}", response_model=ProductOut)
async def update_product(
    product_id: str,
    body: ProductBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_perm("products")),
):
    p = await _get_product_or_404(db, product_id)
    price_changed = (
        p.price_per_portion != body.price_per_portion
        or p.purchase_price != body.purchase_price
    )
    for key, value in body.model_dump().items():
        setattr(p, key, value)
    if price_changed:
        _log_price(db, p)
    await record_audit(
        db, actor=actor, action="product.update", entity_type="product",
        entity_id=str(p.id), request=request,
    )
    await db.commit()
    return _product_out(p)


@products_router.post("/backfill-codes")
async def backfill_product_codes(
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_perm("products")),
):
    """Cikkszám-betöltés az importált jegyzetekből: az „Xpresso kód” néven a
    notes-ba került 3 jegyű számot a code mezőbe emeli (csak üres code-nál)."""
    import re

    rows = (
        await db.execute(select(Product).where(Product.code.is_(None)))
    ).scalars().all()
    updated = 0
    for p in rows:
        notes = (p.notes or "").strip()
        if not notes:
            continue
        m = re.search(r"(?i)xpresso[^0-9]{0,20}(\d{3})", notes)
        if m is None and re.fullmatch(r"\d{3}", notes):
            code = notes
        elif m is not None:
            code = m.group(1)
        else:
            continue
        p.code = code
        updated += 1
    await record_audit(
        db, actor=actor, action="product.backfill_codes", entity_type="product",
        detail={"updated": updated}, request=request,
    )
    await db.commit()
    return {"updated": updated, "checked": len(rows)}


class BulkDeleteBody(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=1000)


@products_router.get("/{product_id}/price-history")
async def product_price_history(
    product_id: str,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_perm("products")),
):
    """A termék korábbi eladási/beszerzési árai, legújabb elöl."""
    p = await _get_product_or_404(db, product_id)
    rows = (
        await db.execute(
            select(ProductPriceLog)
            .where(ProductPriceLog.product_id == p.id)
            .order_by(ProductPriceLog.changed_at.desc())
            .limit(50)
        )
    ).scalars().all()
    return [
        {
            "changed_at": r.changed_at.isoformat(),
            "price_per_portion": r.price_per_portion,
            "purchase_price": r.purchase_price,
            "source": r.source,
        }
        for r in rows
    ]


def _parse_ft(raw: str) -> float | None:
    s = raw.replace(" ", "").replace(" ", "")
    if "," in s and "." in s:
        s = s.replace(".", "").replace(",", ".")
    elif "," in s:
        s = s.replace(",", ".")
    try:
        value = float(s)
    except ValueError:
        return None
    return value if value > 0 else None


@products_router.post("/backfill-import-prices")
async def backfill_import_prices(
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_perm("products")),
):
    """A régi rendszerből importált árak betöltése a Megjegyzés szövegéből:
    a "Régi eladási ár" az ár/adag mezőbe kerül (csak ha az most 0), a
    "Beszerzési ár" a beszerzési mezőbe (csak ha üres). Meglévő értéket
    SOSEM ír felül."""
    import re as _re

    sell_re = _re.compile(r"R[ée]gi elad[áa]si [áa]r[^:]*:\s*([\d\s.,]+)\s*Ft", _re.I)
    buy_re = _re.compile(r"Beszerz[ée]si [áa]r[^:]*:\s*([\d\s.,]+)\s*Ft", _re.I)
    rows = (await db.execute(select(Product))).scalars().all()
    updated_price = 0
    updated_purchase = 0
    for p in rows:
        if not p.notes:
            continue
        changed = False
        m = sell_re.search(p.notes)
        if m and (p.price_per_portion or 0) == 0:
            value = _parse_ft(m.group(1))
            if value is not None:
                p.price_per_portion = value
                updated_price += 1
                changed = True
        m = buy_re.search(p.notes)
        if m and p.purchase_price is None:
            value = _parse_ft(m.group(1))
            if value is not None:
                p.purchase_price = value
                updated_purchase += 1
                changed = True
        if changed:
            _log_price(db, p, source="import")
    await record_audit(
        db, actor=actor, action="product.backfill_prices", entity_type="product",
        detail={"price": updated_price, "purchase": updated_purchase},
        request=request,
    )
    await db.commit()
    return {"updated_price": updated_price, "updated_purchase": updated_purchase}


@products_router.post("/bulk-delete")
async def bulk_delete_products(
    body: BulkDeleteBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_perm("delete")),
):
    """Termékek (tömeges) törlése. A kint lévő partner-készlet nyilvántartása
    és a mozgástörténet is törlődik a termékkel együtt (a törlés-megerősítő
    figyelmeztet erre); az elszámolás-tételek pillanatkép-nevet őriznek, így a
    korábbi elszámolások olvashatók maradnak."""
    from app.models import SettlementLine

    deleted = 0
    for raw in body.ids:
        try:
            pid = uuid.UUID(raw)
        except ValueError:
            continue
        product = (
            await db.execute(select(Product).where(Product.id == pid))
        ).scalar_one_or_none()
        if product is None:
            continue
        # függő rekordok explicit takarítása (SQLite-on nincs FK-cascade garancia)
        await db.execute(sa_delete(PartnerStock).where(PartnerStock.product_id == pid))
        await db.execute(sa_delete(StockMovement).where(StockMovement.product_id == pid))
        await db.execute(sa_delete(PartnerPrice).where(PartnerPrice.product_id == pid))
        await db.execute(
            sa_update(SettlementLine).where(SettlementLine.product_id == pid).values(product_id=None)
        )
        await db.delete(product)
        deleted += 1
    await record_audit(
        db, actor=actor, action="product.bulk_delete", entity_type="product",
        detail={"deleted": deleted}, request=request,
    )
    await db.commit()
    return {"deleted": deleted, "blocked": []}


# ─── Partner-készlet (külső raktár) ──────────────────────────────────────────


def portions_from(quantity_kg: float, grams_per_portion: int) -> float:
    """kg → adag (pontos). A gramm/adag alapján; 0 osztás ellen védve."""
    if grams_per_portion <= 0:
        return 0.0
    return quantity_kg * 1000.0 / grams_per_portion


class StockOut(BaseModel):
    partner_id: str
    product_id: str
    product_name: str
    unit: str
    quantity: float  # aktuális könyv szerinti készlet (kg)
    grams_per_portion: int
    price_per_portion: float  # érvényes ár (partner-felülírás, ha van)
    base_price_per_portion: float  # a termék alapára
    has_price_override: bool = False
    portions_available: int  # hány adag készíthető (lefelé kerekítve)
    min_quantity: float | None = None  # partnerenkénti riasztási küszöb (kg)
    is_consignment: bool = True  # False: nem kávé — darabra megy, nem adagra


class ReplenishBody(BaseModel):
    product_id: str
    quantity: float = Field(gt=0)  # feltöltendő mennyiség (kg)
    unit_cost: float | None = Field(default=None, ge=0)  # beszerzési ár (Ft/kg, nettó)
    note: str | None = Field(default=None, max_length=512)
    # Melyik saját raktárból (telephely/autó) megy ki az áru — ha meg van
    # adva, a raktárkészlet csökken (elégtelen készletnél 422).
    source_warehouse_id: str | None = None


async def _get_partner_or_404(db: AsyncSession, partner_id: str) -> Partner:
    try:
        pid = uuid.UUID(partner_id)
    except ValueError:
        raise HTTPException(status_code=404, detail={"code": "partner.not_found"})
    p = (await db.execute(select(Partner).where(Partner.id == pid))).scalar_one_or_none()
    if p is None:
        raise HTTPException(status_code=404, detail={"code": "partner.not_found"})
    return p


async def _partner_price_map(db: AsyncSession, partner_id: uuid.UUID) -> dict[uuid.UUID, float]:
    """{product_id: felülírt ár} a partnerhez."""
    return {
        pid: price
        for pid, price in (
            await db.execute(
                select(PartnerPrice.product_id, PartnerPrice.price_per_portion).where(
                    PartnerPrice.partner_id == partner_id
                )
            )
        ).all()
    }


def _effective_price(product: Product, overrides: dict[uuid.UUID, float]) -> float:
    return overrides.get(product.id, product.price_per_portion)


def _stock_out(
    stock: PartnerStock, product: Product, overrides: dict[uuid.UUID, float] | None = None
) -> StockOut:
    overrides = overrides or {}
    return StockOut(
        partner_id=str(stock.partner_id),
        product_id=str(product.id),
        product_name=product.name,
        unit=product.unit,
        quantity=stock.quantity,
        grams_per_portion=product.grams_per_portion,
        price_per_portion=_effective_price(product, overrides),
        base_price_per_portion=product.price_per_portion,
        has_price_override=product.id in overrides,
        portions_available=int(math.floor(portions_from(stock.quantity, product.grams_per_portion))),
        min_quantity=stock.min_quantity,
        is_consignment=product.is_consignment,
    )


@stock_router.get("/{partner_id}/stock", response_model=list[StockOut])
async def list_partner_stock(
    partner_id: str,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_perm("settlements")),
):
    partner = await _get_partner_or_404(db, partner_id)
    rows = (
        await db.execute(
            select(PartnerStock, Product)
            .join(Product, Product.id == PartnerStock.product_id)
            .where(PartnerStock.partner_id == uuid.UUID(partner_id))
            .order_by(Product.name)
        )
    ).all()
    overrides = await _partner_price_map(db, partner.id)
    return [_stock_out(stock, product, overrides) for stock, product in rows]


@stock_router.post("/{partner_id}/stock/replenish", response_model=StockOut)
async def replenish_partner_stock(
    partner_id: str,
    body: ReplenishBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_perm("settlements")),
):
    """Termék feltöltése a partner külső raktárába (kg-ban). Ha forrás-raktár
    van megadva, az áru onnan kerül kiadásra (raktárkészlet-csökkenéssel)."""
    partner = await _get_partner_or_404(db, partner_id)
    product = await _get_product_or_404(db, body.product_id)

    if body.source_warehouse_id:
        from app.api.warehouse import _get_warehouse_or_404, warehouse_issue

        src = await _get_warehouse_or_404(db, body.source_warehouse_id)
        await warehouse_issue(
            db, warehouse_id=src.id, product=product, quantity=body.quantity,
            partner_id=partner.id, actor_id=actor.id,
        )

    stock = (
        await db.execute(
            select(PartnerStock).where(
                PartnerStock.partner_id == partner.id,
                PartnerStock.product_id == product.id,
            )
        )
    ).scalar_one_or_none()
    if stock is None:
        stock = PartnerStock(partner_id=partner.id, product_id=product.id, quantity=0.0)
        db.add(stock)
    stock.quantity += body.quantity

    db.add(
        StockMovement(
            partner_id=partner.id, product_id=product.id, action="replenish",
            quantity_delta=body.quantity, unit_cost=body.unit_cost,
            note=body.note, actor_user_id=actor.id,
        )
    )
    if body.unit_cost is not None:
        product.purchase_price = body.unit_cost  # utolsó beszerzési ár
    await record_audit(
        db, actor=actor, action="stock.replenish", entity_type="partner_stock",
        entity_id=str(partner.id),
        detail={"product": product.name, "qty": body.quantity, "unit_cost": body.unit_cost},
        request=request,
    )
    await db.commit()
    return _stock_out(stock, product, await _partner_price_map(db, partner.id))


@stock_router.delete("/{partner_id}/stock/{product_id}")
async def delete_partner_stock(
    partner_id: str,
    product_id: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_perm("settlements")),
):
    """Készlet-sor törlése a partner külső raktárából (pl. tévesen felvett
    termék). A könyv szerinti mennyiség kivezetésre kerül (remove mozgás).
    A SZERZŐDÖTT kávé (kihelyezett gép alapterméke) NEM törölhető (6b8271f4) —
    az elszámolás erre épül."""
    partner = await _get_partner_or_404(db, partner_id)
    product = await _get_product_or_404(db, product_id)
    protected = (
        await db.execute(
            select(Asset.id).where(
                Asset.partner_id == partner.id,
                Asset.status == "deployed",
                Asset.default_product_id == product.id,
            ).limit(1)
        )
    ).scalars().first()
    if protected is not None:
        raise HTTPException(status_code=422, detail={"code": "stock.contracted_protected"})
    stock = (
        await db.execute(
            select(PartnerStock).where(
                PartnerStock.partner_id == partner.id,
                PartnerStock.product_id == product.id,
            )
        )
    ).scalar_one_or_none()
    if stock is None:
        raise HTTPException(status_code=404, detail={"code": "stock.not_found"})
    qty = stock.quantity
    if qty:
        db.add(StockMovement(
            partner_id=partner.id, product_id=product.id, action="remove",
            quantity_delta=-qty, note="Készlet-sor törölve",
            actor_user_id=actor.id,
        ))
    await db.delete(stock)
    await record_audit(
        db, actor=actor, action="stock.delete", entity_type="partner_stock",
        entity_id=str(partner.id),
        detail={"product": product.name, "qty": qty}, request=request,
    )
    await db.commit()
    return {"ok": True}


class StockReturnItem(BaseModel):
    product_id: str
    quantity: float = Field(gt=0, le=100_000)


class StockReturnBody(BaseModel):
    target_warehouse_id: str  # a képviselő autója / raktár
    items: list[StockReturnItem] | None = None
    all: bool = False  # True: a partner TELJES készletének visszavétele
    note: str | None = Field(default=None, max_length=512)


@stock_router.post("/{partner_id}/stock/return")
async def return_partner_stock(
    partner_id: str,
    body: StockReturnBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_perm("settlements")),
):
    """Ki nem fizetett termékek visszavétele a partnertől a képviselő
    raktárába (autójába) — szerződés-lezáráskor a teljes készlet (all=true),
    egyébként (pl. kávéváltás) kiválasztott termékek/mennyiségek.

    A partner-készlet csökken (return mozgás), a cél-raktár készlete nő
    (receive mozgás, ellenoldal: a partner) — a lánc követhető marad."""
    from app.api.warehouse import _get_warehouse_or_404, warehouse_receive_return

    partner = await _get_partner_or_404(db, partner_id)
    warehouse = await _get_warehouse_or_404(db, body.target_warehouse_id)

    stock_rows = (
        await db.execute(
            select(PartnerStock, Product)
            .join(Product, Product.id == PartnerStock.product_id)
            .where(PartnerStock.partner_id == partner.id)
        )
    ).all()
    by_pid = {product.id: (stock, product) for stock, product in stock_rows}

    worklist: list[tuple[PartnerStock, Product, float]] = []
    if body.all:
        for stock, product in stock_rows:
            if stock.quantity > 1e-9:
                worklist.append((stock, product, stock.quantity))
    else:
        if not body.items:
            raise HTTPException(status_code=422, detail={"code": "stock.return_empty"})
        for item in body.items:
            try:
                pid = uuid.UUID(item.product_id)
            except ValueError:
                raise HTTPException(status_code=404, detail={"code": "product.not_found"})
            if pid not in by_pid:
                raise HTTPException(status_code=404, detail={"code": "stock.not_found"})
            stock, product = by_pid[pid]
            if item.quantity > stock.quantity + 1e-9:
                raise HTTPException(
                    status_code=422,
                    detail={"code": "stock.return_too_much",
                            "product": product.name, "available": stock.quantity},
                )
            worklist.append((stock, product, min(item.quantity, stock.quantity)))

    if not worklist:
        raise HTTPException(status_code=422, detail={"code": "stock.return_empty"})

    returned = []
    for stock, product, qty in worklist:
        stock.quantity -= qty
        db.add(StockMovement(
            partner_id=partner.id, product_id=product.id, action="return",
            quantity_delta=-qty,
            note=body.note or f"Visszavét → {warehouse.name}",
            actor_user_id=actor.id,
        ))
        await warehouse_receive_return(
            db, warehouse_id=warehouse.id, product=product, quantity=qty,
            partner_id=partner.id, actor_id=actor.id,
        )
        returned.append({"product_name": product.name, "quantity": round(qty, 2),
                         "unit": product.unit})

    await record_audit(
        db, actor=actor, action="stock.return", entity_type="partner_stock",
        entity_id=str(partner.id),
        detail={"warehouse": warehouse.name, "all": body.all,
                "items": [{"p": r["product_name"], "q": r["quantity"]} for r in returned]},
        request=request,
    )
    await db.commit()
    return {"ok": True, "returned": returned, "warehouse_name": warehouse.name}


class StockMinBody(BaseModel):
    product_id: str
    min_quantity: float | None = Field(default=None, ge=0)  # None = globális küszöb


@stock_router.patch("/{partner_id}/stock/min", response_model=StockOut)
async def set_stock_min(
    partner_id: str,
    body: StockMinBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_perm("settlements")),
):
    """Partnerenkénti minimum készlet (riasztási küszöb) beállítása egy
    termékre — None visszaáll a termék globális küszöbére."""
    partner = await _get_partner_or_404(db, partner_id)
    product = await _get_product_or_404(db, body.product_id)
    stock = (
        await db.execute(
            select(PartnerStock).where(
                PartnerStock.partner_id == partner.id,
                PartnerStock.product_id == product.id,
            )
        )
    ).scalar_one_or_none()
    if stock is None:
        stock = PartnerStock(partner_id=partner.id, product_id=product.id, quantity=0.0)
        db.add(stock)
    stock.min_quantity = body.min_quantity
    await record_audit(
        db, actor=actor, action="stock.min_set", entity_type="partner_stock",
        entity_id=str(partner.id),
        detail={"product": product.name, "min_quantity": body.min_quantity},
        request=request,
    )
    await db.commit()
    return _stock_out(stock, product, await _partner_price_map(db, partner.id))


# ─── Elszámolási kontextus (gép-soros elszámoláshoz) ─────────────────────────


class SettlementCtxMachine(BaseModel):
    asset_id: str
    barcode: str
    name: str
    counter_count: int
    counters: list[int] | None  # több számlálós gép aktuális állásai
    counter_names: list[str | None] | None  # szabadszavas számláló-nevek
    counter_prices: list[float | None] | None  # szerződéses adagár számlálónként
    # A partner által bejelentett (még fel nem dolgozott) állások — az űrlap
    # ezekkel tölti elő az új számláló-mezőket.
    reported_counters: list[int] | None = None
    reported_at: datetime | None = None
    reported_by: str | None = None
    prev_counter: int  # az utolsó elszámoláskori állás (vagy a gép aktuális)
    last_settled_at: datetime | None
    default_product_id: str | None
    product_name: str | None
    # Gépcserével leszerelt gép függő elszámolása: a záró állások fixek
    # (a cserét rögzítő adta meg), az űrlap előtölti és zárolja őket.
    swapped: bool = False
    swap_final_counters: list[int] | None = None
    swap_final_counter: int | None = None
    swap_at: str | None = None
    swap_counter_pending: bool = False  # 168. kör: a záró állást a szerviz még nem rögzítette


class DebtItemOut(BaseModel):
    """Egy kifizetetlen elszámolás — a tartozás tételes bontásához."""

    settlement_id: str
    created_at: datetime
    total_gross: float
    paid_amount: float
    remaining: float
    due_date: date | None
    invoiced: bool


class SettlementContextOut(BaseModel):
    machines: list[SettlementCtxMachine]
    debt: float  # nyitott egyenleg (Σ bruttó − fizetett)
    debt_items: list[DebtItemOut] = []  # melyik elszámolásokból, dátumokkal
    active_contracts: int
    last_visit: datetime | None
    single_product_id: str | None  # ha a partnernek pontosan 1 készlet-terméke van
    # Nyitott szállítólevelek — a következő elszámoláson automatikusan
    # kiszámlázódnak. A tételes lista az "Egyéb termékek" blokkban jelenik meg
    # (a nem kávé termékeket nem leltározzuk, csak az átadottak számítanak).
    open_deliveries: int = 0
    open_deliveries_net: float = 0.0
    open_delivery_items: list[dict] = []
    # Szerződéses alapértelmezések: az elszámoló-űrlap előtölti, ott csak
    # felülírni lehet.
    default_payment_method: str | None = None
    payment_terms_days: int | None = None
    settlement_weeks: int | None = None
    # A szerződésben rögzített alapértelmezett kávé — az átadott-kávé sor
    # ezt ajánlja fel, de a képviselő helyben mást is adhat.
    contract_product_id: str | None = None
    contract_product_name: str | None = None
    # A ma érvényes szerződésen bekapcsolt automata számlázás — az űrlap
    # jelzi, hogy mentés után a számla magától kiállítódik.
    auto_billing: bool = False
    invoice_norma: int | None = None  # szerződéses „lefőzhető adag a számlán” opció (b08956c7)
    # 199. kör: minimum-előnézet (adag/kg, időszak napjai, esedékes mennyiség, különbözet ára)
    minimum_preview: dict | None = None


@stock_router.get("/{partner_id}/settlement-context", response_model=SettlementContextOut)
async def settlement_context(
    partner_id: str,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_perm("settlements")),
):
    """A gép-soros elszámoló nézet adatai: kihelyezett gépek előző számlálóval
    és termék-hozzárendeléssel, nyitott tartozás, aktív szerződések száma."""
    partner = await _get_partner_or_404(db, partner_id)

    # A tükör-mezők frissítése az aktuálisan érvényes szerződésből (jövőbeli
    # szerződés élesedik, lejárt kikapcsol).
    from app.services.wfm.contracts import apply_active_contract

    await apply_active_contract(db, partner)
    await db.commit()

    assets = (
        await db.execute(
            select(Asset)
            .where(Asset.partner_id == partner.id, Asset.status == "deployed")
            .order_by(Asset.barcode)
        )
    ).scalars().all()
    product_names = {
        p.id: p.name
        for p in (await db.execute(select(Product.id, Product.name).select_from(Product))).all()
    }

    # Feldolgozatlan számláló-bejelentések gépenként (a legutóbbi számít)
    from app.models import CounterReport

    reports: dict = {}
    if assets:
        rep_rows = (
            await db.execute(
                select(CounterReport)
                .where(
                    CounterReport.asset_id.in_([a.id for a in assets]),
                    CounterReport.processed_at.is_(None),
                )
                .order_by(CounterReport.created_at)
            )
        ).scalars().all()
        for r in rep_rows:
            reports[r.asset_id] = r  # a legutóbbi marad

    async def _effective_default_product(a: Asset) -> uuid.UUID | None:
        """A gép kávéja: a beállított alaptermék, annak hiányában az UTOLSÓ
        gép-soros elszámolás terméke (05881f0f: import után sok gépen üres a
        mező — ne kelljen kézzel kiválasztani, amit eddig is számláztunk)."""
        if a.default_product_id:
            return a.default_product_id
        return (
            await db.execute(
                select(SettlementMachine.product_id)
                .where(
                    SettlementMachine.asset_id == a.id,
                    SettlementMachine.product_id.is_not(None),
                )
                .order_by(SettlementMachine.created_at.desc())
                .limit(1)
            )
        ).scalars().first()

    machines = []
    for a in assets:
        prev, last_at = await _machine_prev_counter(db, a)
        rep = reports.get(a.id)
        eff_product = await _effective_default_product(a)
        machines.append(SettlementCtxMachine(
            asset_id=str(a.id),
            barcode=a.barcode,
            name=a.name,
            counter_count=a.counter_count,
            counters=a.counters,
            counter_names=a.counter_names,
            counter_prices=a.counter_prices,
            prev_counter=prev,
            last_settled_at=last_at,
            default_product_id=str(eff_product) if eff_product else None,
            product_name=product_names.get(eff_product),
            reported_counters=(rep.counters if rep else None),
            reported_at=(rep.created_at if rep else None),
            reported_by=(rep.reporter_name if rep else None),
        ))

    # Gépcserével leszerelt gépek FÜGGŐ elszámolása: a cseréig lefőzött
    # adagokat ez az elszámolás számlázza a cserekor rögzített záró állásokból.
    swapped_assets = (
        await db.execute(select(Asset).where(Asset.swap_pending.is_not(None)))
    ).scalars().all()
    for a in swapped_assets:
        sp = a.swap_pending or {}
        if sp.get("partner_id") != str(partner.id):
            continue
        prev, last_at = await _machine_prev_counter(db, a)
        machines.append(SettlementCtxMachine(
            asset_id=str(a.id),
            barcode=a.barcode,
            name=a.name,
            counter_count=a.counter_count,
            counters=a.counters,
            counter_names=a.counter_names,
            counter_prices=a.counter_prices,
            prev_counter=prev,
            last_settled_at=last_at,
            default_product_id=str(a.default_product_id) if a.default_product_id else None,
            product_name=product_names.get(a.default_product_id) if product_names else None,
            swapped=True,
            swap_final_counters=sp.get("counters"),
            swap_final_counter=sp.get("counter"),
            swap_at=sp.get("at"),
            swap_counter_pending=bool(sp.get("counter_pending")),
        ))

    # A gép termék-tartaléka csak KÁVÉ (bizományos) lehet — a darabra menő
    # egyéb termék (pl. tejszín) árát sosem húzhatja be a gép-sor.
    stock_pids = (
        await db.execute(
            select(PartnerStock.product_id)
            .join(Product, Product.id == PartnerStock.product_id)
            .where(PartnerStock.partner_id == partner.id,
                   Product.is_consignment.is_(True))
        )
    ).scalars().all()
    single_pid = str(stock_pids[0]) if len(stock_pids) == 1 else None

    contracts = sum(
        1 for a in assets
        if a.rent_fee or a.contract_min_portions
    )
    if (partner.contract_min_portions or partner.contract_min_kg
            or partner.contract_rent_if_below_min):
        contracts += 1

    last_visit = (
        await db.execute(
            select(sa_func.max(Settlement.created_at)).where(
                Settlement.partner_id == partner.id
            )
        )
    ).scalar_one_or_none()

    from app.models import DeliveryNote, DeliveryNoteLine

    open_notes = (
        await db.execute(
            select(DeliveryNote.id).where(
                DeliveryNote.partner_id == partner.id, DeliveryNote.status == "open"
            )
        )
    ).scalars().all()
    open_net = 0.0
    open_items: list[dict] = []
    if open_notes:
        open_net = (
            await db.execute(
                select(
                    sa_func.coalesce(
                        sa_func.sum(DeliveryNoteLine.quantity * DeliveryNoteLine.unit_price),
                        0.0,
                    )
                ).where(DeliveryNoteLine.delivery_note_id.in_(open_notes))
            )
        ).scalar_one()
        # Tételes lista: az előző elszámolás óta szállítólevélen átadott áru —
        # az elszámolás automatikusan kiszámlázza, a felület csak megmutatja.
        item_rows = (
            await db.execute(
                select(DeliveryNoteLine, DeliveryNote.serial)
                .join(DeliveryNote, DeliveryNote.id == DeliveryNoteLine.delivery_note_id)
                .where(DeliveryNoteLine.delivery_note_id.in_(open_notes))
                .order_by(DeliveryNote.created_at)
            )
        ).all()
        open_items = [
            {
                "product_name": ln.product_name,
                "quantity": ln.quantity,
                "unit_price": ln.unit_price,
                "amount_net": _money(ln.quantity * ln.unit_price),
                "amount_gross": _money(
                    ln.quantity * ln.unit_price * (1 + (ln.vat_percent or 0) / 100)
                ),
                "serial": serial,
            }
            for ln, serial in item_rows
        ]

    # Tartozás tételesen: mely elszámolásokból áll, dátummal és határidővel —
    # a képviselő a helyszínen látja, mit kell behajtania.
    unpaid = (
        await db.execute(
            select(Settlement)
            .where(Settlement.partner_id == partner.id)
            .order_by(Settlement.created_at.desc())
        )
    ).scalars().all()
    debt_items = []
    for s in unpaid:
        paid = s.paid_amount if s.paid_amount is not None else s.total_gross
        remaining = _money(s.total_gross - paid)
        if remaining > 0.5:
            debt_items.append(DebtItemOut(
                settlement_id=str(s.id), created_at=s.created_at,
                total_gross=s.total_gross, paid_amount=_money(paid),
                remaining=remaining, due_date=s.due_date, invoiced=s.invoiced,
            ))

    # A ma érvényes szerződés alapértelmezett kávéja (ha be van állítva)
    from app.models import PartnerContract

    today_ = date.today()
    active_contract = (
        await db.execute(
            select(PartnerContract)
            .where(
                PartnerContract.partner_id == partner.id,
                PartnerContract.valid_from <= today_,
            )
            .order_by(PartnerContract.valid_from.desc())
        )
    ).scalars().first()
    contract_pid = None
    contract_pname = None
    ctx_auto_billing = bool(
        active_contract is not None
        and (active_contract.valid_to is None or active_contract.valid_to >= today_)
        and active_contract.auto_billing
    )
    if (
        active_contract is not None
        and (active_contract.valid_to is None or active_contract.valid_to >= today_)
        and active_contract.default_product_id is not None
    ):
        contract_pid = str(active_contract.default_product_id)
        contract_pname = (
            await db.execute(
                select(Product.name).where(Product.id == active_contract.default_product_id)
            )
        ).scalar_one_or_none()

    return SettlementContextOut(
        machines=machines,
        debt=await _partner_debt(db, partner.id),
        debt_items=debt_items,
        active_contracts=contracts,
        last_visit=last_visit,
        single_product_id=single_pid,
        open_deliveries=len(open_notes),
        open_deliveries_net=_money(open_net),
        open_delivery_items=open_items,
        default_payment_method=partner.contract_payment_method,
        payment_terms_days=(
            partner.contract_payment_terms_days
            if partner.contract_payment_terms_days is not None
            else partner.payment_terms_days
        ),
        settlement_weeks=partner.contract_settlement_weeks,
        contract_product_id=contract_pid,
        contract_product_name=contract_pname,
        auto_billing=ctx_auto_billing,
        invoice_norma=(active_contract.invoice_norma if active_contract is not None else None),
        minimum_preview=await minimum_preview(db, partner),
    )


# ─── Partner-specifikus árak ─────────────────────────────────────────────────


class PartnerPriceOut(BaseModel):
    product_id: str
    product_name: str
    base_price_per_portion: float
    price_per_portion: float | None  # None = nincs felülírás (alapár érvényes)


class PartnerPriceBody(BaseModel):
    price_per_portion: float = Field(ge=0)


@stock_router.get("/{partner_id}/prices", response_model=list[PartnerPriceOut])
async def list_partner_prices(
    partner_id: str,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_perm("products")),
):
    """Minden aktív termék a partner-felülírással (ha van)."""
    partner = await _get_partner_or_404(db, partner_id)
    overrides = await _partner_price_map(db, partner.id)
    products = (
        await db.execute(select(Product).where(Product.is_active.is_(True)).order_by(Product.name))
    ).scalars().all()
    return [
        PartnerPriceOut(
            product_id=str(p.id),
            product_name=p.name,
            base_price_per_portion=p.price_per_portion,
            price_per_portion=overrides.get(p.id),
        )
        for p in products
    ]


@stock_router.put("/{partner_id}/prices/{product_id}", response_model=PartnerPriceOut)
async def set_partner_price(
    partner_id: str,
    product_id: str,
    body: PartnerPriceBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_perm("products")),
):
    partner = await _get_partner_or_404(db, partner_id)
    product = await _get_product_or_404(db, product_id)
    row = (
        await db.execute(
            select(PartnerPrice).where(
                PartnerPrice.partner_id == partner.id, PartnerPrice.product_id == product.id
            )
        )
    ).scalar_one_or_none()
    if row is None:
        row = PartnerPrice(
            partner_id=partner.id, product_id=product.id,
            price_per_portion=body.price_per_portion,
        )
        db.add(row)
    else:
        row.price_per_portion = body.price_per_portion
    await record_audit(
        db, actor=actor, action="partner_price.set", entity_type="partner_price",
        entity_id=str(partner.id),
        detail={"product": product.name, "price": body.price_per_portion}, request=request,
    )
    await db.commit()
    return PartnerPriceOut(
        product_id=str(product.id),
        product_name=product.name,
        base_price_per_portion=product.price_per_portion,
        price_per_portion=row.price_per_portion,
    )


@stock_router.delete("/{partner_id}/prices/{product_id}", response_model=PartnerPriceOut)
async def clear_partner_price(
    partner_id: str,
    product_id: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_perm("products")),
):
    """A felülírás törlése — visszaáll a termék alapára."""
    partner = await _get_partner_or_404(db, partner_id)
    product = await _get_product_or_404(db, product_id)
    await db.execute(
        sa_delete(PartnerPrice).where(
            PartnerPrice.partner_id == partner.id, PartnerPrice.product_id == product.id
        )
    )
    await record_audit(
        db, actor=actor, action="partner_price.clear", entity_type="partner_price",
        entity_id=str(partner.id), detail={"product": product.name}, request=request,
    )
    await db.commit()
    return PartnerPriceOut(
        product_id=str(product.id),
        product_name=product.name,
        base_price_per_portion=product.price_per_portion,
        price_per_portion=None,
    )


# ─── Elszámolás (settlement) ─────────────────────────────────────────────────


class SettlementLineIn(BaseModel):
    product_id: str
    physical_qty: float = Field(ge=0)  # fizikai leltár (kg)
    # A gép számlálója szerinti adagszám az időszakban (opcionális). Ha meg
    # van adva, a számlázás EZ alapján megy; a kg-leltár keresztellenőrzés:
    # a számláló szerint vártnál kisebb fizikai készlet hiánya kg-áron kerül
    # felszámításra.
    counter_portions: float | None = Field(default=None, ge=0)
    # Kézi egységár-felülírás ERRE az elszámolásra (Ft/adag, nettó) — az
    # átírás audit-naplóba kerül (settlement.override).
    price_per_portion: float | None = Field(default=None, ge=0)
    # Készlethiány kg-árának felülírása (Ft/kg, nettó) — None: beszerzési ár,
    # annak híján az adagár kg-egyenértéke.
    kg_price: float | None = Field(default=None, ge=0)
    # ÖSSZEVONT kávékészlet: a partnernél többféle kávé van, de EGY közös
    # készletként kezeljük — az előző készlet az összes bizományos termék
    # összege, és mentés után a teljes készlet a sor termékére olvad össze.
    pooled: bool = False


class SettlementMachineIn(BaseModel):
    """Gép-soros elszámolás: egy gép új számláló-állása + levonások."""

    asset_id: str
    new_counter: int = Field(default=0, ge=0)
    new_counters: list[int] | None = None  # több számlálós gép: állásonként
    service_portions: int = Field(default=0, ge=0)  # szerviz közben főzött, nem számlázandó
    discount_pct: float = Field(default=0.0, ge=0, le=100)
    # Termék-felülírás erre az elszámolásra — ha a gépen nincs beállítva
    # „ebből főz", az itt választott termék kerül a gépre is (megjegyezzük).
    product_id: str | None = None
    # Kézi egységár-felülírás (Ft/adag, nettó) — audit-naplózva.
    price_per_portion: float | None = Field(default=None, ge=0)


class HandoverIn(BaseModel):
    """Elszámoláskor átadott áru (a leltár UTÁN növeli a készletet)."""

    product_id: str
    quantity: float = Field(gt=0)  # kg / db
    unit_cost: float | None = Field(default=None, ge=0)  # beszerzési ár (Ft/kg)
    # Eladási egységár nem-bizományos terméknél (felülírás; None = partner-ár
    # vagy alapár). Az átírás auditálódik.
    price: float | None = Field(default=None, ge=0)


async def _auto_send_invoice(db: AsyncSession, s: Settlement, partner: Partner | None, document_id: str) -> None:
    """MINDEN számlát a Billingó küld ki (3fe1fdcb): a kiállítás után azonnal,
    az elszámolás címzettjeire / a partner e-mailjére. Best-effort."""
    from app.services.wfm.invoicing import send_invoice_email

    to = s.invoice_emails or (partner.contact_email if partner else None)
    emails = [e for e in _split_emails(to) if "@" in e]
    if not emails or not document_id:
        return
    try:
        await send_invoice_email(db, document_id, emails, s.invoicing_company)
        s.receipt_sent_at = s.receipt_sent_at or datetime.now(UTC)
    except Exception:
        logging.getLogger(__name__).warning("settlement invoice auto-send failed", exc_info=True)


@settlements_router.get("/{settlement_id}/invoice-link")
async def settlement_invoice_link(
    settlement_id: str,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_perm("settlements")),
):
    """Az elszámolás Billingó-számlájának kattintható linkje (3fe1fdcb)."""
    s = await _get_settlement_or_404(db, settlement_id)
    if not s.billingo_document_id:
        raise HTTPException(status_code=404, detail={"code": "settlement.not_invoiced"})
    from app.services.wfm.invoicing import get_invoice_public_url

    try:
        url = await get_invoice_public_url(db, s.billingo_document_id, s.invoicing_company)
    except ValueError:
        raise HTTPException(status_code=422, detail={"code": "settings.billingo_not_configured"})
    except Exception as exc:
        from app.services.wfm.billingo_service import BillingoApiError

        msg = exc.message() if isinstance(exc, BillingoApiError) else str(exc)[:200]
        raise HTTPException(status_code=502, detail={"code": "billingo.request_failed", "message": msg})
    if not url:
        raise HTTPException(status_code=404, detail={"code": "settlement.not_invoiced"})
    return {"document_id": s.billingo_document_id, "url": url}


def _split_emails(raw: str | None) -> list[str]:
    return [x.strip() for x in (raw or "").replace(";", ",").split(",") if x.strip()]


def _clean_emails(raw: str | None) -> str | None:
    """Vesszővel elválasztott e-mail lista normalizálva; érvénytelen cím → 422."""
    import re as _re

    items = _split_emails(raw)
    for e in items:
        if not _re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", e):
            raise HTTPException(status_code=422, detail={"code": "settlement.bad_invoice_email", "email": e[:64]})
    return ", ".join(items)[:512] or None


class SettlementCreate(BaseModel):
    partner_id: str
    payment_method: str  # cash | card | transfer
    no_vat: bool = False  # ÁFA és Billingó-számla nélkül (a megadott ár fizetendő)
    lines: list[SettlementLineIn] = Field(default_factory=list)
    machines: list[SettlementMachineIn] = Field(default_factory=list)
    handovers: list[HandoverIn] = Field(default_factory=list)
    # A helyszínen ténylegesen fizetett bruttó összeg — None: nem rögzítjük
    # (a saját bruttó rendezettnek számít, tartozás nem képződik).
    paid_amount: float | None = Field(default=None, ge=0)
    note: str | None = Field(default=None, max_length=1000)
    # Eseti fizetési határidő (nap) — átutalásnál írja felül a szerződés /
    # partner / 8 nap erősorrendet.
    due_days: int | None = Field(default=None, ge=1, le=120)
    # Késedelmi felár kikapcsolása ERRE az elszámolásra (30+ napja lejárt
    # tartozásnál alapból +10% minden tételre) — naplózva + TG-értesítés.
    late_fee_waived: bool = False
    # A számla címzettjei ERRE az elszámolásra (vesszővel) — üresen a partner e-mailje (b08956c7)
    invoice_emails: str | None = Field(default=None, max_length=512)


class SettlementLineOut(BaseModel):
    product_id: str | None
    product_name: str
    previous_qty: float
    physical_qty: float
    consumed_qty: float
    portions: float
    price_per_portion: float
    vat_percent: int
    amount_net: float
    amount_gross: float


class SettlementMachineOut(BaseModel):
    asset_id: str | None
    barcode: str
    asset_name: str
    product_name: str | None
    prev_counter: int
    new_counter: int
    service_portions: int
    discount_pct: float
    portions_billed: float
    price_per_portion: float
    amount_net: float
    # Számlálónkénti bontás (több számlálós gép): [{prev, new, portions,
    # price, amount}, …] — "mintha külön gépek lennének".
    counters_detail: list[dict] | None = None


class SettlementOut(BaseModel):
    id: str
    partner_id: str
    partner_name: str | None
    settled_by_name: str
    invoicing_company: str | None = None  # xp | pc
    payment_method: str
    no_vat: bool = False
    total_net: float
    total_gross: float
    invoiced: bool
    billingo_document_id: str | None
    billingo_status: str | None
    billingo_document_number: str | None = None
    rounding_adjust: float | None = None
    # 171. kör: sztornó (a számlázóban készült sztornó bizonylat + indok)
    storno_document_number: str | None = None
    storno_original_number: str | None = None
    storno_reason: str | None = None
    storno_at: datetime | None = None
    storno_by_name: str | None = None
    has_signature: bool = False
    receipt_sent_at: datetime | None = None
    invoice_emails: str | None = None  # számla-címzettek erre az elszámolásra (b08956c7)
    payment_status: str = "none"
    due_date: date | None = None
    paid_at: datetime | None = None
    debt_before: float | None = None  # nyitott egyenleg az elszámolás előtt
    paid_amount: float | None = None  # a helyszínen fizetett bruttó összeg
    late_fee_pct: float | None = None  # alkalmazott késedelmi felár (%)
    previous_at: datetime | None = None  # a partner ELŐZŐ elszámolása (időszak-kezdet)
    note: str | None
    created_at: datetime
    # 120. kör: a rendszer újraindítása (CASH_EPOCH) ELŐTTI, migrált elszámolás —
    # a partner bizonylat-listája alapból nem mutatja, és A4-et nem generál róla
    legacy: bool = False
    cashbook_status: str | None = None  # sent | paid_sent | error
    cashbook_sent_at: datetime | None = None
    lines: list[SettlementLineOut] | None = None
    machines: list[SettlementMachineOut] | None = None


def _money(value: float) -> float:
    return round(value, 2)


def round_gross(value: float, payment_method: str) -> float:
    """A bruttó végösszeg kerekítése a magyar szabály szerint: készpénz és
    utánvét 5 Ft-ra, minden más egész forintra (fél felfelé)."""
    from decimal import ROUND_HALF_UP, Decimal

    d = Decimal(str(value))
    if payment_method in ("cash", "cod"):
        return float((d / 5).quantize(Decimal("1"), rounding=ROUND_HALF_UP) * 5)
    return float(d.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _line_out(line: SettlementLine) -> SettlementLineOut:
    gross = _money(line.amount_net * (1 + line.vat_percent / 100))
    return SettlementLineOut(
        product_id=str(line.product_id) if line.product_id else None,
        product_name=line.product_name,
        previous_qty=line.previous_qty,
        physical_qty=line.physical_qty,
        consumed_qty=line.consumed_qty,
        portions=line.portions,
        price_per_portion=line.price_per_portion,
        vat_percent=line.vat_percent,
        amount_net=line.amount_net,
        amount_gross=gross,
    )


def _is_legacy(s: Settlement) -> bool:
    from app.api.stats import CASH_EPOCH

    return bool(s.created_at and s.created_at.date() < CASH_EPOCH)


def _settlement_out(s: Settlement, partner_name: str | None = None) -> SettlementOut:
    return SettlementOut(
        id=str(s.id),
        partner_id=str(s.partner_id),
        partner_name=partner_name,
        settled_by_name=s.settled_by_name,
        invoicing_company=s.invoicing_company,
        payment_method=s.payment_method,
        no_vat=s.no_vat,
        invoice_emails=s.invoice_emails,
        total_net=s.total_net,
        total_gross=s.total_gross,
        invoiced=s.invoiced,
        billingo_document_id=s.billingo_document_id,
        billingo_status=s.billingo_status,
        billingo_document_number=s.billingo_document_number,
        storno_document_number=s.storno_document_number,
        storno_original_number=s.storno_original_number,
        storno_reason=s.storno_reason,
        storno_at=s.storno_at,
        storno_by_name=s.storno_by_name,
        rounding_adjust=s.rounding_adjust,
        has_signature=bool(s.partner_signature),
        receipt_sent_at=s.receipt_sent_at,
        payment_status=s.payment_status,
        due_date=s.due_date,
        paid_at=s.paid_at,
        debt_before=s.debt_before,
        late_fee_pct=s.late_fee_pct,
        paid_amount=s.paid_amount,
        note=s.note,
        created_at=s.created_at,
        legacy=_is_legacy(s),
        cashbook_status=s.cashbook_status,
        cashbook_sent_at=s.cashbook_sent_at,
    )


def _machine_out(m: SettlementMachine) -> SettlementMachineOut:
    return SettlementMachineOut(
        asset_id=str(m.asset_id) if m.asset_id else None,
        barcode=m.barcode,
        asset_name=m.asset_name,
        product_name=m.product_name,
        prev_counter=m.prev_counter,
        new_counter=m.new_counter,
        service_portions=m.service_portions,
        discount_pct=m.discount_pct,
        portions_billed=m.portions_billed,
        price_per_portion=m.price_per_portion,
        amount_net=m.amount_net,
        counters_detail=m.counters_detail,
    )


async def _partner_debt(
    db: AsyncSession, partner_id: uuid.UUID, exclude_id: uuid.UUID | None = None
) -> float:
    """A partner nyitott egyenlege: Σ(bruttó − fizetett). A paid_amount=None
    sorok (régi elszámolások) rendezettnek számítanak."""
    expr = sa_func.sum(
        Settlement.total_gross - sa_func.coalesce(Settlement.paid_amount, Settlement.total_gross)
    )
    q = select(expr).where(Settlement.partner_id == partner_id)
    if exclude_id is not None:
        q = q.where(Settlement.id != exclude_id)
    return _money((await db.execute(q)).scalar_one() or 0.0)


async def _machine_prev_counter(
    db: AsyncSession, asset: Asset
) -> tuple[int, datetime | None]:
    """A gép előző elszámolási számlálója: az utolsó gép-soros elszámolásból;
    ha még nem volt, a gép aktuális számlálója az alapvonal."""
    row = (
        await db.execute(
            select(SettlementMachine.new_counter, SettlementMachine.created_at)
            .where(SettlementMachine.asset_id == asset.id)
            .order_by(SettlementMachine.created_at.desc())
            .limit(1)
        )
    ).first()
    # Számláló-nullázás után a nullázott állás az alapvonal — a nullázás
    # ELŐTTI elszámolás nem számít előzménynek (74e44b49).
    reset_at = asset.counters_reset_at
    if row is not None and (reset_at is None or row[1] >= reset_at):
        return int(row[0]), row[1]
    return int(asset.counter or 0), None


async def _fallback_portion_price(db: AsyncSession, settlement: Settlement, assets: list) -> float | None:
    """A minimum-különbözet ára, ha a szerződésen nincs külön ár: az elszámolás
    gép-/termék-sorainak legmagasabb adagára, annak híján a gépeken rögzített
    szerződéses adagár (199. kör)."""
    rows = (
        await db.execute(
            select(SettlementLine.price_per_portion).where(
                SettlementLine.settlement_id == settlement.id, SettlementLine.portions > 1, SettlementLine.price_per_portion > 0,
            )
        )
    ).scalars().all()
    prices = [float(p) for p in rows if p]
    for a in assets:
        cps = a.counter_prices if isinstance(a.counter_prices, list) else []
        prices.extend(float(p) for p in cps if p)
    return max(prices) if prices else None


async def minimum_preview(db: AsyncSession, partner: Partner) -> dict | None:
    """Az elszámoló-űrlap előnézete (199. kör): mennyi a minimum erre az időszakra,
    milyen áron megy a különbözet — hogy mentés előtt látsszon, nem csak a bizonylaton."""
    from app.services.wfm.contracts import active_contracts as _active_cs

    if partner.contract_no_min_until is not None and date.today() <= partner.contract_no_min_until:
        return None
    assets = (await db.execute(select(Asset).where(Asset.partner_id == partner.id, Asset.status == "deployed"))).scalars().all()
    cs = await _active_cs(db, partner.id)
    if cs and all(bool(c.no_minimum) for c in cs):
        return None
    if not cs and partner.contract_no_minimum:
        return None
    min_portions = sum(a.contract_min_portions or 0 for a in assets)
    below = [a.contract_below_min_price for a in assets if a.contract_below_min_price]
    if partner.contract_min_portions is not None:
        min_portions = partner.contract_min_portions
    if partner.contract_below_min_price is not None:
        below = [partner.contract_below_min_price]
    if cs and any((c.min_portions or 0) > 0 for c in cs if not c.no_minimum):
        min_portions = sum((c.min_portions or 0) for c in cs if not c.no_minimum)
        below = [c.below_min_price for c in cs if c.below_min_price and not c.no_minimum]
    kg_mode = bool(partner.contract_min_kg)
    if not kg_mode and min_portions <= 0:
        return None
    prev = (
        await db.execute(select(sa_func.max(Settlement.created_at)).where(Settlement.partner_id == partner.id))
    ).scalar_one_or_none()
    if prev is not None and prev.tzinfo is None:
        prev = prev.replace(tzinfo=UTC)
    days = 30 if prev is None else (datetime.now(UTC) - prev).days
    days = min(max(days, 1), 90)
    if kg_mode:
        return {"mode": "kg", "min_kg": partner.contract_min_kg, "days": days, "due_kg": round((partner.contract_min_kg or 0) * days / 30.0, 1),
                "below_price_kg": partner.contract_below_min_price_kg, "conditional_rent": bool(partner.contract_rent_if_below_min)}
    fallback_cps = [float(p) for a in assets for p in (a.counter_prices if isinstance(a.counter_prices, list) else []) if p]
    return {
        "mode": "portions", "min_portions": min_portions, "days": days, "due_portions": round(min_portions * days / 30.0),
        "below_price": max(below) if below else (max(fallback_cps) if fallback_cps else None),
        "price_is_fallback": not below, "conditional_rent": bool(partner.contract_rent_if_below_min), "contracts": len(cs),
    }


async def apply_contract_lines(
    db: AsyncSession,
    partner: Partner,
    settlement: Settlement,
    total_portions: float,
    total_consumed_kg: float = 0.0,
) -> tuple[float, float]:
    """Szerződéses sorok az elszámoláshoz.

    Minimum-forrás (erősorrend):
      1. partner kg-alapú minimuma (contract_min_kg + contract_below_min_price_kg),
      2. partner adag-alapú minimuma (contract_min_portions + contract_below_min_price),
      3. a kihelyezett gépeken beállított adag-minimumok összege.
    Türelmi időszak (contract_no_min_until, pl. új partner első 3 hónapja):
    a minimum-elvárás szünetel.

    Bérleti díj: alapesetben mindig jár (időarányosan, a gépek rent_fee-je).
    Ha a partneren contract_rent_if_below_min igaz: a bérleti díj CSAK akkor
    kerül felszámításra, ha a minimum nem teljesült — és ilyenkor különbözetet
    nem számlázunk (a bérleti díj maga a szankció); minimum felett semmi.

    Az időszak az előző elszámolás óta eltelt napok száma (első elszámolásnál
    30 nap, 1–90 nap közé szorítva). Visszaadja a hozzáadott (nettó, bruttó)
    összeget."""
    assets = (
        await db.execute(
            select(Asset).where(
                Asset.partner_id == partner.id,
                Asset.status == "deployed",
            )
        )
    ).scalars().all()
    rent_total = sum(a.rent_fee or 0 for a in assets)
    # 124. kör: ha a szerződésen van fix bérleti díj, az számít (gépcsere nem változtatja)
    from app.services.wfm.contracts import active_contract as _active_c

    _c = await _active_c(db, partner.id)
    if _c is not None and (_c.rent_fee or 0) > 0:
        rent_total = float(_c.rent_fee)

    # Adag-alapú minimum: gépek összege, partner-felülírással
    min_portions = sum(a.contract_min_portions or 0 for a in assets)
    below_prices = [a.contract_below_min_price for a in assets if a.contract_below_min_price]
    if partner.contract_min_portions is not None:
        min_portions = partner.contract_min_portions
    if partner.contract_below_min_price is not None:
        below_prices = [partner.contract_below_min_price]

    # 199. kör (hibajegy 68f7d6b3): TÖBB párhuzamos szerződésnél az adag-minimumok
    # összege számít (a partner-tükör csak a legkésőbb kezdődő szerződést hozta,
    # így a másik szerződés 200 adagos minimuma elveszett)
    from app.services.wfm.contracts import active_contracts as _active_cs

    _cs = await _active_cs(db, partner.id)
    _all_no_min = bool(_cs) and all(bool(c.no_minimum) for c in _cs)
    if _cs and any((c.min_portions or 0) > 0 for c in _cs if not c.no_minimum):
        min_portions = sum((c.min_portions or 0) for c in _cs if not c.no_minimum)
        below_prices = [c.below_min_price for c in _cs if c.below_min_price and not c.no_minimum]
    # Kg-alapú minimum (csak partner-szinten) — ha él, az adag-alapút kiváltja
    kg_mode = bool(partner.contract_min_kg)

    # Türelmi időszak / "nincs minimum" szerződés: minden minimum-elvárás
    # szünetel — a partner pontosan a lefőzöttet fizeti.
    grace = (
        partner.contract_no_min_until is not None
        and date.today() <= partner.contract_no_min_until
    ) or (_all_no_min if _cs else bool(partner.contract_no_minimum))
    if grace:
        min_portions = 0
        kg_mode = False

    conditional_rent = bool(partner.contract_rent_if_below_min)
    # 199. kör: ha a szerződésen nincs külön „minimum alatti” adagár, a különbözet a
    # szerződéses (ill. az elszámolásban ténylegesen alkalmazott) adagáron megy — eddig
    # ár híján a minimum egyáltalán nem számolódott
    if not kg_mode and min_portions > 0 and not below_prices:
        _fb = await _fallback_portion_price(db, settlement, assets)
        if _fb:
            below_prices = [_fb]
    has_min = kg_mode or (min_portions > 0 and bool(below_prices))
    if rent_total <= 0 and not has_min:
        return 0.0, 0.0

    prev = (
        await db.execute(
            select(sa_func.max(Settlement.created_at)).where(
                Settlement.partner_id == partner.id, Settlement.id != settlement.id
            )
        )
    ).scalar_one_or_none()
    if prev is not None and prev.tzinfo is None:
        prev = prev.replace(tzinfo=UTC)
    days = 30 if prev is None else (datetime.now(UTC) - prev).days
    days = min(max(days, 1), 90)

    # Minimum-teljesülés kiszámítása (a bérleti díj feltételéhez is kell)
    shortfall_portions = 0.0
    shortfall_kg = 0.0
    min_due_portions = min_due_kg = 0.0
    if kg_mode:
        min_due_kg = (partner.contract_min_kg or 0) * days / 30.0
        shortfall_kg = max(min_due_kg - total_consumed_kg, 0.0)
    elif min_portions > 0:
        min_due_portions = min_portions * days / 30.0
        shortfall_portions = max(min_due_portions - total_portions, 0.0)
    below_minimum = shortfall_kg >= 0.1 or shortfall_portions >= 1

    added_net = added_gross = 0.0
    vat_pct = 0 if settlement.no_vat else 27
    vat_mult = 1.0 if settlement.no_vat else 1.27

    # Bérleti díj: feltételes módban csak minimum alatt, egyébként mindig
    charge_rent = rent_total > 0 and (
        (below_minimum and has_min) if conditional_rent else True
    )
    if charge_rent:
        rent_net = _money(rent_total * days / 30)
        label = f"Bérleti díj ({days} nap, {sum(1 for a in assets if a.rent_fee)} gép)"
        if conditional_rent:
            label += " — minimum alatt"
        db.add(SettlementLine(
            settlement_id=settlement.id,
            product_name=label,
            previous_qty=0.0, physical_qty=0.0, consumed_qty=0.0,
            portions=1.0, price_per_portion=rent_net, vat_percent=vat_pct,
            amount_net=rent_net,
        ))
        added_net += rent_net
        added_gross += _money(rent_net * vat_mult)

    # Különbözet-számlázás: csak ha NEM a feltételes bérleti díj a szankció
    if not conditional_rent and below_minimum:
        if kg_mode and partner.contract_below_min_price_kg:
            price_kg = partner.contract_below_min_price_kg
            amount = _money(shortfall_kg * price_kg)
            db.add(SettlementLine(
                settlement_id=settlement.id,
                product_name=(
                    f"Minimum átvétel különbözet ({shortfall_kg:.1f} kg — "
                    f"{days} napra {min_due_kg:.1f} kg a minimum)"
                ),
                previous_qty=0.0, physical_qty=0.0, consumed_qty=0.0,
                portions=1.0, price_per_portion=amount, vat_percent=vat_pct,
                amount_net=amount,
            ))
            added_net += amount
            added_gross += _money(amount * vat_mult)
        elif not kg_mode and below_prices:
            price = max(below_prices)
            amount = _money(shortfall_portions * price)
            db.add(SettlementLine(
                settlement_id=settlement.id,
                product_name=(
                    f"Minimum adag különbözet ({shortfall_portions:.0f} adag — "
                    f"{days} napra {min_due_portions:.0f} adag a minimum)"
                ),
                previous_qty=0.0, physical_qty=0.0, consumed_qty=0.0,
                portions=round(shortfall_portions), price_per_portion=price,
                vat_percent=vat_pct,
                amount_net=amount,
            ))
            added_net += amount
            added_gross += _money(amount * vat_mult)

    return _money(added_net), _money(added_gross)


async def _previous_settlement_at(
    db: AsyncSession, s: Settlement
) -> datetime | None:
    """A partner megelőző elszámolásának időpontja (az időszak kezdete)."""
    return (
        await db.execute(
            select(sa_func.max(Settlement.created_at)).where(
                Settlement.partner_id == s.partner_id,
                Settlement.created_at < s.created_at,
                Settlement.id != s.id,
            )
        )
    ).scalar_one_or_none()


async def _get_settlement_or_404(db: AsyncSession, settlement_id: str) -> Settlement:
    try:
        sid = uuid.UUID(settlement_id)
    except ValueError:
        raise HTTPException(status_code=404, detail={"code": "settlement.not_found"})
    s = (await db.execute(select(Settlement).where(Settlement.id == sid))).scalar_one_or_none()
    if s is None:
        raise HTTPException(status_code=404, detail={"code": "settlement.not_found"})
    return s


@settlements_router.post("/preview")
async def preview_settlement(
    body: SettlementCreate,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_perm("settlements")),
):
    """201. kör (hibajegy 7b19413a): a PONTOS végösszeg a rögzítés ELŐTT.

    Ugyanaz a számítás fut, mint a mentésnél — gép-sorok, leltár, átadott áru,
    nyitott szállítólevelek, szerződéses tételek (bérleti díj, minimum-
    különbözet), késedelmi felár, kerekítés, tartozás-görgetés —, csak a végén
    nem mentünk, hanem visszagörgetjük. Így az űrlapon látott szám és a
    bizonylat soha nem térhet el."""
    return await _create_settlement_impl(body, request, db, actor, dry_run=True)


@settlements_router.post("", response_model=SettlementOut, status_code=201)
async def create_settlement(
    body: SettlementCreate,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_perm("settlements")),
):
    """Elszámolás rögzítése: a fizikai leltár alapján kiszámolja a fogyást
    (adag) és az összeget (adag × ár/adag), levonja a partner készletéből.
    A számlázás külön lépés (POST /{id}/invoice)."""
    return await _create_settlement_impl(body, request, db, actor)


async def _create_settlement_impl(
    body: SettlementCreate,
    request: Request,
    db: AsyncSession,
    actor: User,
    *,
    dry_run: bool = False,
):
    """A rögzítés és a pontos előnézet közös törzse (dry_run → visszagörgetés)."""
    if body.payment_method not in PAYMENT_METHODS:
        raise HTTPException(status_code=422, detail={"code": "settlement.bad_payment"})
    # Kedvezményes (ÁFA/számla nélküli) elszámolás KIZÁRÓLAG készpénzben mehet.
    if body.no_vat and body.payment_method != "cash":
        raise HTTPException(status_code=422, detail={"code": "settlement.no_vat_cash_only"})
    partner = await _get_partner_or_404(db, body.partner_id)

    if not body.lines and not body.machines and not body.handovers:
        # Üres leltár/gép-lista is elfogadható, ha van betöltendő nyitott
        # szállítólevél VAGY most átadott áru — az elszámolás azokat számlázza.
        from app.models import DeliveryNote as _DN

        has_open = (
            await db.execute(
                select(_DN.id).where(
                    _DN.partner_id == partner.id, _DN.status == "open"
                ).limit(1)
            )
        ).scalar_one_or_none()
        if has_open is None:
            raise HTTPException(status_code=422, detail={"code": "settlement.empty"})

    # Az elszámolás a MA érvényes szerződés feltételeivel számol — a partner
    # tükör-mezőit frissítjük az aktív szerződésből.
    from app.services.wfm.contracts import apply_active_contract

    await apply_active_contract(db, partner)

    # ELSZÁMOLNI csak PARTNERREL lehet. Partner-viszonyt jelent: kihelyezett
    # tárgyi-eszköz gép VAGY kint lévő bizományi készlet VAGY korábbi
    # elszámolás. Tiszta ügyfélnek (egyik sincs) csak azonnali értékesítés /
    # kiszállítás megy — ott lines/machines nélkül jön a mentés.
    if body.lines or body.machines:
        has_placed = (
            await db.execute(
                select(Asset.id).where(
                    Asset.partner_id == partner.id,
                    Asset.tangible.is_(True),
                    Asset.customer_owned.is_(False),
                ).limit(1)
            )
        ).first()
        if has_placed is None:
            has_stock = (
                await db.execute(
                    select(PartnerStock.product_id)
                    .where(PartnerStock.partner_id == partner.id)
                    .limit(1)
                )
            ).first()
            has_prior = (
                await db.execute(
                    select(Settlement.id)
                    .where(Settlement.partner_id == partner.id)
                    .limit(1)
                )
            ).first()
            if has_stock is None and has_prior is None:
                raise HTTPException(
                    status_code=422, detail={"code": "settlement.customer_only"}
                )

    settlement = Settlement(
        partner_id=partner.id,
        settled_by_user_id=actor.id,
        settled_by_name=actor.display_name,
        invoicing_company=partner.invoicing_company,
        payment_method=body.payment_method,
        no_vat=body.no_vat,
        total_net=0.0,
        total_gross=0.0,
        note=body.note,
        due_days=body.due_days,
    )
    settlement.invoice_emails = _clean_emails(body.invoice_emails)
    db.add(settlement)
    await db.flush()

    price_overrides = await _partner_price_map(db, partner.id)
    # Kézi átírások gyűjtése (egységár, szerviz-adag) — riporthoz auditálva.
    manual_overrides: list[dict] = []

    # ── Gép-soros elszámolás: gépenként lefőzött adag (számláló-különbség) −
    # szerviz-adag, kedvezménnyel árazva; termékenként összegződik és a
    # termék-sor számlázási alapja lesz. A gép számlálója frissül.
    machine_billed: dict[uuid.UUID, float] = {}   # termék → számlázott adag
    machine_brewed: dict[uuid.UUID, float] = {}   # termék → lefőzött adag (kg-ellenőrzés)
    machine_amount: dict[uuid.UUID, float] = {}   # termék → nettó összeg (kedvezménnyel)
    if body.machines:
        # A gép termék-tartaléka csak KÁVÉ (bizományos) lehet — a darabra menő
        # egyéb termék (pl. tejszín) sosem lehet a gép adagára.
        stock_pids = (
            await db.execute(
                select(PartnerStock.product_id)
                .join(Product, Product.id == PartnerStock.product_id)
                .where(PartnerStock.partner_id == partner.id,
                       Product.is_consignment.is_(True))
            )
        ).scalars().all()
        fallback_pid = stock_pids[0] if len(stock_pids) == 1 else None
        # Sávos adagárazás (tiered modul): a szerződés sávjai — az elszámolt
        # adagszám sávja adja a gép adagárát (kézi felülírás erősebb).
        from app.services.wfm.license import module_enabled

        price_tiers = (
            partner.contract_price_tiers
            if isinstance(partner.contract_price_tiers, list) and partner.contract_price_tiers
            else None
        )
        if price_tiers and not await module_enabled(db, "tiered"):
            price_tiers = None
        for m_in in body.machines:
            try:
                aid = uuid.UUID(m_in.asset_id)
            except ValueError:
                raise HTTPException(status_code=404, detail={"code": "asset.not_found"})
            asset = (
                await db.execute(select(Asset).where(Asset.id == aid))
            ).scalar_one_or_none()
            if asset is None:
                raise HTTPException(status_code=404, detail={"code": "asset.not_found"})
            swap_pending = (
                asset.swap_pending
                if isinstance(asset.swap_pending, dict)
                and asset.swap_pending.get("partner_id") == str(partner.id)
                else None
            )
            if asset.partner_id != partner.id and swap_pending is None:
                raise HTTPException(
                    status_code=422, detail={"code": "settlement.machine_wrong_partner"}
                )
            # 168. kör: leolvashatatlan számlálójú csere — amíg a szerviz nem
            # rögzíti a záró állást, a gép nem számolható el
            if swap_pending is not None and swap_pending.get("counter_pending"):
                raise HTTPException(
                    status_code=422,
                    detail={"code": "settlement.swap_counter_pending", "barcode": asset.barcode},
                )
            prev_counter, _ = await _machine_prev_counter(db, asset)
            new_counter = (
                sum(m_in.new_counters) if m_in.new_counters else m_in.new_counter
            )
            if new_counter < prev_counter:
                raise HTTPException(
                    status_code=422,
                    detail={"code": "settlement.counter_below_prev",
                            "barcode": asset.barcode},
                )
            brewed = new_counter - prev_counter
            # Számlálónkénti különbség a norma-súlyozott kg-ellenőrzéshez
            # (a korábbi állások a gépen tárolt `counters` pillanatképből).
            per_counter_diffs: list[float] | None = None
            if (
                m_in.new_counters
                and isinstance(asset.counters, list)
                and len(asset.counters) == len(m_in.new_counters)
            ):
                per_counter_diffs = [
                    max(new_c - (asset.counters[i] or 0), 0)
                    for i, new_c in enumerate(m_in.new_counters)
                ]
            # ÖSSZESÍTŐ számláló: 0 Ft-os szerződéses adagár = a gép összes
            # főzését számoló kontroll-számláló. A fogyásba NEM számít bele
            # (dupla számolás lenne), csak ellenőrzésre való: a különbségének
            # meg kell egyeznie a többi számláló összegével.
            cps_early = (
                asset.counter_prices if isinstance(asset.counter_prices, list) else None
            )
            control_idx: set[int] = set()
            if per_counter_diffs is not None and cps_early:
                control_idx = {
                    i for i, p in enumerate(cps_early)
                    if i < len(per_counter_diffs) and p == 0
                }
            if control_idx:
                brewed = sum(
                    d for i, d in enumerate(per_counter_diffs) if i not in control_idx
                )
            billed = max(brewed - m_in.service_portions, 0)
            # Termék (erősorrend): kérésbeli felülírás → a gép beállítása →
            # a partner egyetlen készlet-terméke.
            override_pid: uuid.UUID | None = None
            if m_in.product_id:
                try:
                    override_pid = uuid.UUID(m_in.product_id)
                except ValueError:
                    raise HTTPException(
                        status_code=404, detail={"code": "product.not_found"}
                    )
            pid = override_pid or asset.default_product_id or fallback_pid
            if pid is None:
                raise HTTPException(
                    status_code=422,
                    detail={"code": "settlement.machine_no_product",
                            "barcode": asset.barcode},
                )
            product = await _get_product_or_404(db, str(pid))
            # Beállítás nélküli gép: a most választott terméket megjegyezzük
            if asset.default_product_id is None:
                asset.default_product_id = product.id
            base_price = _effective_price(product, price_overrides)
            unit_price = base_price
            # Szerződéses adagár SZÁMLÁLÓNKÉNT: ha a gépen rögzítve van és a
            # számlálónkénti különbségek ismertek, az egységár a különbségekkel
            # súlyozott átlag (None elem = az adott számlálóra a termékár él).
            cps = (
                asset.counter_prices
                if isinstance(asset.counter_prices, list)
                else None
            )
            # Kitöltetlen számláló tartaléka: a gép ELSŐ (nem kontroll)
            # szerződéses ára — a partner erre az árra szerződött, nem a
            # termék alapárára; annak híján a termék-/partnerár.
            cps_default = next(
                (
                    p for i, p in enumerate(cps or [])
                    if p is not None and i not in control_idx
                ),
                None,
            )
            # 199. kör (hibajegyek 0838eb7a, 39a9273f): EGY számlálós gépnél is a gépen
            # rögzített szerződéses adagár az egységár — eddig csak a többszámlálós ág
            # vette figyelembe, az egyszámlálós a termék-/partnerárra esett vissza
            if cps_default is not None and cps_default > 0:
                unit_price = float(cps_default)
            if (
                per_counter_diffs is not None
                and cps
                and any(p is not None for p in cps)
                and brewed > 0
            ):
                weighted = sum(
                    diff * (
                        cps[i] if i < len(cps) and cps[i] is not None
                        else (cps_default if cps_default is not None else base_price)
                    )
                    for i, diff in enumerate(per_counter_diffs)
                    if i not in control_idx  # az összesítő nem fogyás
                )
                unit_price = weighted / brewed
            # Sávos ár: a számlázott adagszám sávjának ára felülírja a
            # termék-/számláló-árat (a kézi felülírás ezt is felülírja).
            tier_price: float | None = None
            if price_tiers and billed > 0:
                for t_ in price_tiers:
                    try:
                        lo = float(t_.get("qty_from") or 0)
                        hi = t_.get("qty_to")
                        hi_f = float(hi) if hi not in (None, "") else None
                    except (TypeError, ValueError, AttributeError):
                        continue
                    if billed >= lo and (hi_f is None or billed <= hi_f):
                        try:
                            tier_price = float(t_.get("price"))
                        except (TypeError, ValueError):
                            tier_price = None
                        break
                if tier_price is not None:
                    unit_price = tier_price
            if m_in.price_per_portion is not None:
                if abs(m_in.price_per_portion - unit_price) > 1e-9:
                    manual_overrides.append({
                        "field": "unit_price", "target": asset.barcode,
                        "product": product.name,
                        "from": unit_price, "to": m_in.price_per_portion,
                    })
                unit_price = m_in.price_per_portion
            if m_in.service_portions:
                manual_overrides.append({
                    "field": "service_portions", "target": asset.barcode,
                    "product": product.name, "from": 0, "to": m_in.service_portions,
                })
            amount = _money(billed * unit_price * (1 - m_in.discount_pct / 100.0))
            # Számlálónkénti bontás pillanatképe — a bizonylaton és az
            # előzményben soronként látszik, "mintha külön gépek lennének".
            counters_detail = None
            if per_counter_diffs is not None and m_in.new_counters:
                prevs = (
                    asset.counters
                    if isinstance(asset.counters, list)
                    and len(asset.counters) == len(m_in.new_counters)
                    else [None] * len(m_in.new_counters)
                )
                counters_detail = []
                cnames = asset.counter_names if isinstance(asset.counter_names, list) else []
                for i, diff in enumerate(per_counter_diffs):
                    cname = (cnames[i] or "").strip() if i < len(cnames) and cnames[i] else None
                    if i in control_idx:
                        # összesítő (kontroll) sor: nem fogyás, 0 Ft
                        counters_detail.append({
                            "prev": prevs[i] or 0,
                            "new": m_in.new_counters[i],
                            "portions": diff,
                            "price": 0.0,
                            "amount": 0.0,
                            "control": True,
                            "control_ok": abs(diff - brewed) < 0.5,
                            **({"name": cname} if cname else {}),
                        })
                        continue
                    if m_in.price_per_portion is not None:
                        row_price = unit_price  # kézi felülírás minden számlálóra
                    elif tier_price is not None:
                        row_price = tier_price  # sávos ár minden számlálóra
                    elif cps and i < len(cps) and cps[i] is not None:
                        row_price = float(cps[i])
                    elif cps_default is not None:
                        row_price = float(cps_default)  # szerződéses ár a tartalék
                    else:
                        row_price = base_price
                    counters_detail.append({
                        "prev": prevs[i] or 0,
                        "new": m_in.new_counters[i],
                        "portions": diff,
                        "price": _money(row_price),
                        "amount": _money(diff * row_price * (1 - m_in.discount_pct / 100.0)),
                        **({"name": cname} if cname else {}),
                    })
            db.add(SettlementMachine(
                settlement_id=settlement.id,
                asset_id=asset.id,
                barcode=asset.barcode,
                asset_name=asset.name,
                product_id=product.id,
                product_name=product.name,
                prev_counter=prev_counter,
                new_counter=new_counter,
                service_portions=m_in.service_portions,
                discount_pct=m_in.discount_pct,
                portions_billed=billed,
                price_per_portion=unit_price,
                amount_net=amount,
                counters_detail=counters_detail,
            ))
            # Kg-keresztellenőrzés: számlálónkénti normával súlyozva. A norma
            # jelentése ADAG/KG (hány adag készül 1 kg kávéból — az Xpresso-
            # konvenció); 0 = az adott számláló (pl. forró csoki) nem
            # fogyaszt kávét.
            cross_brewed = float(brewed)
            norms = asset.norms if isinstance(asset.norms, list) else None
            if (
                per_counter_diffs is not None
                and norms
                and product.grams_per_portion
            ):
                grams = 0.0
                for i, diff in enumerate(per_counter_diffs):
                    if i in control_idx:
                        continue  # összesítő számláló: nem fogyaszt, csak számol
                    n = norms[i] if i < len(norms) and norms[i] is not None else None
                    if n is None:
                        g_per_portion = product.grams_per_portion  # nincs norma → termék-alap
                    elif n > 0:
                        g_per_portion = 1000.0 / n  # adag/kg → g/adag
                    else:
                        g_per_portion = 0.0  # nem használ kávét
                    grams += diff * g_per_portion
                cross_brewed = grams / product.grams_per_portion
            machine_billed[product.id] = machine_billed.get(product.id, 0.0) + billed
            machine_brewed[product.id] = machine_brewed.get(product.id, 0.0) + cross_brewed
            machine_amount[product.id] = machine_amount.get(product.id, 0.0) + amount
            old_counter = asset.counter
            asset.counter = new_counter
            if m_in.new_counters and asset.counter_count > 1:
                asset.counters = list(m_in.new_counters)
            # Gépcsere függő elszámolása lezárva — a cseréig lefőzött adagok
            # ezzel az elszámolással kiszámlázódtak.
            if swap_pending is not None:
                asset.swap_pending = None
            db.add(AssetMovement(
                asset_id=asset.id, action="counter", partner_id=partner.id,
                actor_user_id=actor.id,
                detail=f"Elszámolás: {old_counter if old_counter is not None else '?'} → {new_counter}"[:512],
            ))

    total_net = 0.0
    total_gross = 0.0
    total_portions = 0.0
    total_consumed_kg = 0.0
    settled_pids: set[uuid.UUID] = set()
    for line_in in body.lines:
        product = await _get_product_or_404(db, line_in.product_id)
        stock = (
            await db.execute(
                select(PartnerStock).where(
                    PartnerStock.partner_id == partner.id,
                    PartnerStock.product_id == product.id,
                )
            )
        ).scalar_one_or_none()
        previous = stock.quantity if stock is not None else 0.0
        # Összevont kávékészlet: az előző mennyiség az ÖSSZES bizományos
        # termék készletének összege (többféle átadott kávé egy kalap alatt).
        pooled_stocks: list[PartnerStock] | None = None
        if line_in.pooled and product.is_consignment:
            pooled_stocks = (
                await db.execute(
                    select(PartnerStock)
                    .join(Product, Product.id == PartnerStock.product_id)
                    .where(
                        PartnerStock.partner_id == partner.id,
                        Product.is_consignment.is_(True),
                    )
                )
            ).scalars().all()
            previous = sum(ps.quantity for ps in pooled_stocks)
        consumed = max(previous - line_in.physical_qty, 0.0)
        # Számlázott adagszám (erősorrend): a gép-sorok összege erre a
        # termékre → a kézzel megadott számláló-adag → a kg-fogyásból számolva.
        # A kg-keresztellenőrzés alapja a LEFŐZÖTT adag (szerviz-adagokkal
        # együtt — azok is fogyasztottak kávét, csak nem számlázzuk őket).
        unit_price = _effective_price(product, price_overrides)
        if line_in.price_per_portion is not None:
            if abs(line_in.price_per_portion - unit_price) > 1e-9:
                manual_overrides.append({
                    "field": "unit_price", "target": "leltár",
                    "product": product.name,
                    "from": unit_price, "to": line_in.price_per_portion,
                })
            unit_price = line_in.price_per_portion
        pooled_pids = (
            [ps.product_id for ps in pooled_stocks] if pooled_stocks is not None else []
        )
        if not product.is_consignment:
            # NEM kávé (pl. tejszín): darabra megy — fogyás × egységár, az
            # adag-logika és a gép-számlálók nem érintik.
            portions = consumed
            amount_net = _money(consumed * unit_price)
            cross_portions: float | None = None
        elif pooled_pids and any(pid in machine_billed for pid in pooled_pids):
            # Összevont készlet: a gépek AKÁRMELYIK kávéra számláztak, a
            # pool-sor az összeset képviseli (dupla számlázás kizárva).
            portions = sum(machine_billed[p] for p in pooled_pids if p in machine_billed)
            amount_net = _money(
                sum(machine_amount[p] for p in pooled_pids if p in machine_billed)
            )
            cross_portions = sum(
                machine_brewed[p] for p in pooled_pids if p in machine_brewed
            )
            settled_pids.update(p for p in pooled_pids if p in machine_billed)
        elif product.id in machine_billed:
            portions = machine_billed[product.id]
            amount_net = _money(machine_amount[product.id])
            cross_portions = machine_brewed[product.id]
        elif line_in.counter_portions is not None:
            portions = line_in.counter_portions
            amount_net = _money(portions * unit_price)
            cross_portions = line_in.counter_portions
        else:
            portions = portions_from(consumed, product.grams_per_portion)
            amount_net = _money(portions * unit_price)
            cross_portions = None
        line_vat = 0 if (body.no_vat and product.is_consignment) else product.vat_percent
        # Gép-soros elszámolásnál az összeg a gép (szerződéses) adagárával
        # készül — a bizonylaton is EZ az ár szerepeljen, ne a termék
        # alapára (4061c36e: 120 Ft-os adag mellett 200 Ft látszott).
        if product.is_consignment and portions and abs(amount_net / portions - unit_price) > 0.005:
            unit_price = _money(amount_net / portions)
        amount_gross = _money(amount_net * (1 + line_vat / 100))
        total_net += amount_net
        total_gross += amount_gross
        total_portions += portions
        total_consumed_kg += consumed
        settled_pids.add(product.id)

        db.add(
            SettlementLine(
                settlement_id=settlement.id,
                product_id=product.id,
                product_name=product.name,
                previous_qty=previous,
                physical_qty=line_in.physical_qty,
                consumed_qty=consumed,
                portions=portions,
                counter_portions=cross_portions,
                price_per_portion=unit_price,
                vat_percent=line_vat,
                amount_net=amount_net,
            )
        )

        # Kg-keresztellenőrzés: a számláló szerint ennyi készletnek KELLENE
        # lennie — ha a mért ennél kevesebb, a hiányt kg-áron számlázzuk
        # (beszerzési ár, ha van; különben az adagár kg-egyenértéke).
        if cross_portions is not None:
            expected_remaining = previous - (
                cross_portions * product.grams_per_portion / 1000.0
            )
            shortage_kg = expected_remaining - line_in.physical_qty
            if shortage_kg >= 0.05:
                # A képviselő átírhatja a hiány kg-árát; None → beszerzési
                # ár, annak híján az adagár kg-egyenértéke.
                default_kg_price = product.purchase_price or (
                    unit_price * 1000.0 / max(product.grams_per_portion, 1)
                )
                kg_price = (
                    line_in.kg_price if line_in.kg_price is not None else default_kg_price
                )
                short_net = _money(shortage_kg * kg_price)
                # Elengedett hiány (0 Ft-ra írva): a bizonylaton kedvezményként
                # látszik, mennyit ért volna (4061c36e — „érezze, hogy kapott”)
                if short_net <= 0 and default_kg_price > 0:
                    waived = _money(shortage_kg * default_kg_price)
                    short_name = (
                        f"Készlethiány — {product.name} ({shortage_kg:.2f} kg) — "
                        f"kedvezményként elengedve: {waived:,.0f} Ft".replace(",", " ")
                    )
                else:
                    short_name = (
                        f"Készlethiány — {product.name} "
                        f"({shortage_kg:.2f} kg, számláló-ellenőrzés)"
                    )
                db.add(
                    SettlementLine(
                        settlement_id=settlement.id,
                        product_id=product.id,
                        product_name=short_name[:256],
                        previous_qty=0.0, physical_qty=0.0,
                        consumed_qty=0.0, portions=1.0,
                        price_per_portion=short_net, vat_percent=line_vat,
                        amount_net=short_net,
                    )
                )
                total_net += short_net
                total_gross += _money(short_net * (1 + line_vat / 100))
        # A könyv szerinti készlet a leltár utáni fizikai mennyiségre áll.
        # Összevont készletnél a többi kávé-sor 0-ra áll, és a teljes maradék
        # a sor termékére olvad össze (mozgás-naplóval).
        if pooled_stocks is not None:
            for ps in pooled_stocks:
                if ps.product_id != product.id and ps.quantity:
                    db.add(StockMovement(
                        partner_id=partner.id, product_id=ps.product_id,
                        action="settlement", quantity_delta=-ps.quantity,
                        settlement_id=settlement.id,
                        note="Készlet-összevonás (közös kávékészlet)",
                        actor_user_id=actor.id,
                    ))
                    ps.quantity = 0.0
        if stock is None:
            stock = PartnerStock(
                partner_id=partner.id, product_id=product.id, quantity=line_in.physical_qty
            )
            db.add(stock)
        else:
            stock.quantity = line_in.physical_qty
        if consumed > 0:
            db.add(
                StockMovement(
                    partner_id=partner.id, product_id=product.id, action="settlement",
                    quantity_delta=-consumed, settlement_id=settlement.id, actor_user_id=actor.id,
                )
            )

    # Gép-sorokból számlázott termékek, amelyekhez NEM érkezett leltár-sor:
    # önálló tételként kerülnek be (készlet-módosítás nélkül).
    for pid, billed in machine_billed.items():
        if pid in settled_pids:
            continue
        product = await _get_product_or_404(db, str(pid))
        unit_price = _effective_price(product, price_overrides)
        line_vat = 0 if (body.no_vat and product.is_consignment) else product.vat_percent
        amount_net = _money(machine_amount[pid])
        db.add(SettlementLine(
            settlement_id=settlement.id,
            product_id=product.id,
            product_name=product.name,
            previous_qty=0.0, physical_qty=0.0, consumed_qty=0.0,
            portions=billed,
            counter_portions=machine_brewed[pid],
            price_per_portion=unit_price,
            vat_percent=line_vat,
            amount_net=amount_net,
        ))
        total_net += amount_net
        total_gross += _money(amount_net * (1 + line_vat / 100))
        total_portions += billed

    # Átadott áru. Bizományos (kávé): a leltár UTÁN növeli a készletet — a
    # következő időszakban számolódik el. Minden más termék ELADÁS: azonnal
    # fizetendő tételként kerül az elszámolásra, készletbe nem megy.
    # A ma érvényes szerződés számlára-kerülő normája (None = nincs ilyen
    # kijelzés) — csak a 0 Ft-os kávésort és a számla-megjegyzést vezérli.
    invoice_norma_contract = None
    if body.handovers:
        from app.models import PartnerContract as _PC

        _today = date.today()
        _ac = (
            await db.execute(
                select(_PC)
                .where(_PC.partner_id == partner.id, _PC.valid_from <= _today)
                .order_by(_PC.valid_from.desc())
            )
        ).scalars().first()
        if _ac is not None and (_ac.valid_to is None or _ac.valid_to >= _today):
            invoice_norma_contract = _ac.invoice_norma

    for h in body.handovers:
        product = await _get_product_or_404(db, h.product_id)
        if product.is_consignment:
            h_stock = (
                await db.execute(
                    select(PartnerStock).where(
                        PartnerStock.partner_id == partner.id,
                        PartnerStock.product_id == product.id,
                    )
                )
            ).scalar_one_or_none()
            if h_stock is None:
                h_stock = PartnerStock(partner_id=partner.id, product_id=product.id, quantity=0.0)
                db.add(h_stock)
            h_stock.quantity += h.quantity
            db.add(StockMovement(
                partner_id=partner.id, product_id=product.id, action="replenish",
                quantity_delta=h.quantity, unit_cost=h.unit_cost,
                settlement_id=settlement.id, note="Elszámoláskor átadva",
                actor_user_id=actor.id,
            ))
            # Az átadott kávé 0 Ft-os tételként MINDIG a bizonylatra és a
            # számlára kerül (3075a933: „8 kg utólagos adagelszámolásra”) —
            # a normás szerződés csak a lefőzhető adagok megjegyzését adja.
            if True:
                db.add(SettlementLine(
                    settlement_id=settlement.id,
                    product_id=product.id,
                    product_name=f"{product.name} (utólagos adagelszámolásra átadva)",
                    # consumed_qty=0: az átadás NEM fogyás — a fogyás-statisztikák (esedékesség,
                    # fogyás-riasztás, asszisztens) nem számolhatják bele; a kg a portions-ban
                    previous_qty=0.0, physical_qty=0.0, consumed_qty=0.0,
                    portions=h.quantity,
                    counter_portions=None,
                    price_per_portion=0.0,
                    vat_percent=product.vat_percent,
                    amount_net=0.0,
                ))
        else:
            unit_price = _effective_price(product, price_overrides)
            if h.price is not None:
                if abs(h.price - unit_price) > 1e-9:
                    manual_overrides.append({
                        "field": "unit_price", "target": "átadás",
                        "product": product.name,
                        "from": unit_price, "to": h.price,
                    })
                unit_price = h.price
            line_vat = 0 if (body.no_vat and product.is_consignment) else product.vat_percent
            amount_net = _money(h.quantity * unit_price)
            db.add(SettlementLine(
                settlement_id=settlement.id,
                product_id=product.id,
                product_name=f"{product.name} — átadva ({h.quantity:g} {product.unit})",
                previous_qty=0.0, physical_qty=0.0, consumed_qty=h.quantity,
                portions=h.quantity,
                counter_portions=None,
                price_per_portion=unit_price,
                vat_percent=line_vat,
                amount_net=amount_net,
            ))
            total_net += amount_net
            total_gross += _money(amount_net * (1 + line_vat / 100))
            db.add(StockMovement(
                partner_id=partner.id, product_id=product.id, action="sale",
                quantity_delta=0.0, unit_cost=h.unit_cost,
                settlement_id=settlement.id,
                note=f"Elszámoláskor eladva: {h.quantity:g} {product.unit}",
                actor_user_id=actor.id,
            ))
        if h.unit_cost is not None:
            product.purchase_price = h.unit_cost

    # 204. kör: az előző elszámolás óta a „Feltöltés” gombbal (elszámolás nélkül) a
    # partnerhez bevitt bizományos kávé is 0 Ft-os tájékoztató sorként a bizonylatra és
    # a számlára kerül (dátummal) — így nem fordulhat elő, hogy „ment be kávé, de nincs
    # nyoma a számlán”. A mozgást NEM kötjük az elszámoláshoz (a törlés-visszaállítás a
    # kötött mozgásokat fordítja vissza); az időablak (előző elszámolás óta) garantálja,
    # hogy minden feltöltés pontosan egyszer kerül bizonylatra.
    _prev_at = (
        await db.execute(
            select(sa_func.max(Settlement.created_at)).where(
                Settlement.partner_id == partner.id, Settlement.id != settlement.id
            )
        )
    ).scalar_one_or_none()
    _mv_q = select(StockMovement).where(
        StockMovement.partner_id == partner.id,
        StockMovement.action == "replenish",
        StockMovement.settlement_id.is_(None),
        StockMovement.quantity_delta > 0,
    )
    if _prev_at is not None:
        _mv_q = _mv_q.where(StockMovement.created_at > _prev_at)
    for mv in (await db.execute(_mv_q.order_by(StockMovement.created_at))).scalars().all():
        _prod = (await db.execute(select(Product).where(Product.id == mv.product_id))).scalar_one_or_none()
        if _prod is None or not _prod.is_consignment:
            continue
        _day = mv.created_at.strftime("%Y.%m.%d.") if mv.created_at else ""
        db.add(SettlementLine(
            settlement_id=settlement.id,
            product_id=_prod.id,
            product_name=f"{_prod.name} (utólagos adagelszámolásra átadva — feltöltés {_day})".strip(),
            previous_qty=0.0, physical_qty=0.0, consumed_qty=0.0,  # nem fogyás
            portions=mv.quantity_delta,
            counter_portions=None,
            price_per_portion=0.0,
            vat_percent=_prod.vat_percent,
            amount_net=0.0,
        ))

    # Nyitott szállítólevelek betöltése: a korábban (elszámolás nélkül)
    # kiszállított áru itt számlázódik ki, SZL-hivatkozással.
    from app.models import DeliveryNote, DeliveryNoteLine

    open_notes = (
        await db.execute(
            select(DeliveryNote).where(
                DeliveryNote.partner_id == partner.id, DeliveryNote.status == "open"
            ).order_by(DeliveryNote.created_at)
        )
    ).scalars().all()
    for dn in open_notes:
        dn_lines = (
            await db.execute(
                select(DeliveryNoteLine).where(DeliveryNoteLine.delivery_note_id == dn.id)
            )
        ).scalars().all()
        for ln in dn_lines:
            # kedvezmény (no_vat) csak a kávéra jár — a szállítóleveles áru
            # a saját ÁFA-jával megy
            line_vat = ln.vat_percent
            amount_net = _money(ln.quantity * ln.unit_price)
            db.add(SettlementLine(
                settlement_id=settlement.id,
                product_id=ln.product_id,
                product_name=f"{ln.product_name} ({dn.serial})",
                previous_qty=0.0, physical_qty=0.0, consumed_qty=ln.quantity,
                portions=ln.quantity,
                counter_portions=None,
                price_per_portion=ln.unit_price,
                vat_percent=line_vat,
                amount_net=amount_net,
            ))
            total_net += amount_net
            total_gross += _money(amount_net * (1 + line_vat / 100))
        dn.status = "settled"
        dn.settlement_id = settlement.id

    # Szerződéses tételek: bérleti díj + minimum különbözet (automatikus).
    # total_portions/total_consumed_kg a termék-sorokból gyűlt a ciklusban.
    extra_net, extra_gross = await apply_contract_lines(
        db, partner, settlement, total_portions, total_consumed_kg
    )
    total_net += extra_net
    total_gross += extra_gross

    # ── Késedelmi felár (9c7f54e5): 30+ napja lejárt tartozásnál +10% MINDEN
    # tételre, az ÁSZF-re hivatkozva; a képviselő pipával kikapcsolhatja —
    # mindkét eset naplózott + Telegram az adminnak/managernek.
    LATE_FEE_PCT = 10.0
    overdue_ref = None  # (settlement, lejárat napja)
    cutoff_30 = date.today() - timedelta(days=30)
    for old_s in (
        await db.execute(
            select(Settlement)
            .where(Settlement.partner_id == partner.id, Settlement.id != settlement.id)
            .order_by(Settlement.created_at)
        )
    ).scalars().all():
        paid = old_s.paid_amount if old_s.paid_amount is not None else old_s.total_gross
        if old_s.total_gross - paid <= 0.5:
            continue
        ref_day = old_s.due_date or old_s.created_at.date()
        if ref_day <= cutoff_30:
            overdue_ref = (old_s, ref_day)
            break  # a legrégebbi lejárt tétel a hivatkozás
    if overdue_ref is not None and not body.late_fee_waived:
        factor = 1 + LATE_FEE_PCT / 100.0
        await db.flush()
        fee_lines = (
            await db.execute(
                select(SettlementLine).where(SettlementLine.settlement_id == settlement.id)
            )
        ).scalars().all()
        for obj in fee_lines:
            obj.amount_net = _money(obj.amount_net * factor)
            obj.price_per_portion = round(obj.price_per_portion * factor, 2)
            obj.product_name = f"{obj.product_name} (+10% késedelmi felár)"[:256]
        total_net = _money(total_net * factor)
        total_gross = _money(total_gross * factor)
        settlement.late_fee_pct = LATE_FEE_PCT
        ref_s, ref_day = overdue_ref
        aszf_line = (
            f"Késedelmi felár 10% az ÁSZF alapján — lejárt tartozás: "
            f"{ref_s.created_at.date().isoformat()} elszámolás"
            + (f" (számla: {ref_s.billingo_document_id})" if ref_s.billingo_document_id else "")
            + f", fizetési határidő: {ref_day.isoformat()}"
        )
        settlement.note = f"{body.note}\n{aszf_line}" if body.note else aszf_line

    settlement.total_net = _money(total_net)
    exact_gross = _money(total_gross)
    rounded_gross = round_gross(exact_gross, body.payment_method)
    settlement.total_gross = rounded_gross
    settlement.rounding_adjust = (
        _money(rounded_gross - exact_gross) if abs(rounded_gross - exact_gross) >= 0.005 else None
    )

    # Tartozás-görgetés: nyitott egyenleg pillanatképe + a fizetett összeg.
    settlement.debt_before = await _partner_debt(db, partner.id, exclude_id=settlement.id)
    settlement.paid_amount = body.paid_amount

    if dry_run:
        # Pontos előnézet: minden kiszámolva, semmi sem marad meg (sem sor, sem
        # számláló-frissítés, sem készlet-levonás, sem napló).
        await db.flush()
        rows = (
            await db.execute(
                select(SettlementLine).where(SettlementLine.settlement_id == settlement.id)
            )
        ).scalars().all()
        lines_out = [
            {
                "product_name": r.product_name,
                "portions": r.portions,
                "price_per_portion": r.price_per_portion,
                "vat_percent": r.vat_percent,
                "amount_net": _money(r.amount_net),
                "amount_gross": _money(r.amount_net * (1 + (r.vat_percent or 0) / 100)),
                "is_contract": r.product_id is None,
            }
            for r in rows
        ]
        preview_out = {
            "total_net": settlement.total_net,
            "total_gross": settlement.total_gross,
            "rounding_adjust": settlement.rounding_adjust,
            "late_fee_pct": settlement.late_fee_pct,
            "debt_before": _money(settlement.debt_before or 0),
            "payable": _money(settlement.total_gross + (settlement.debt_before or 0)),
            "lines": lines_out,
        }
        await db.rollback()
        return preview_out

    await record_audit(
        db, actor=actor, action="settlement.create", entity_type="settlement",
        entity_id=str(settlement.id),
        detail={"partner": partner.name, "gross": settlement.total_gross},
        request=request,
    )
    if manual_overrides:
        # Kézi átírások (egységár, szerviz-adag) — riport a Naplóból
        # (action = settlement.override) szűrhető.
        await record_audit(
            db, actor=actor, action="settlement.override", entity_type="settlement",
            entity_id=str(settlement.id),
            detail={"partner": partner.name, "overrides": manual_overrides[:50]},
            request=request,
        )
    if overdue_ref is not None:
        # Felár alkalmazva VAGY kikapcsolva — mindkettő naplózott esemény.
        await record_audit(
            db, actor=actor, action="settlement.late_fee", entity_type="settlement",
            entity_id=str(settlement.id),
            detail={
                "partner": partner.name,
                "applied": not body.late_fee_waived,
                "pct": LATE_FEE_PCT,
                "waived_by": actor.display_name if body.late_fee_waived else None,
                "overdue_since": overdue_ref[1].isoformat(),
            },
            request=request,
        )
    await db.commit()

    # Telegram a vezetőknek a késedelmi felárról (alkalmazva/kikapcsolva) —
    # best-effort, kattintható linkkel.
    if overdue_ref is not None:
        try:
            from app.core.config import get_settings as _gs_lf
            from app.models import Employee as _Emp
            from app.services.wfm.telegram import send_personal as _send_p

            link = f"{_gs_lf().frontend_origin.rstrip('/')}/elszamolas?partner={partner.id}"
            if body.late_fee_waived:
                msg = (
                    f"⚠️ Késedelmi felár KIKAPCSOLVA: {partner.name} — "
                    f"{actor.display_name} kapcsolta ki (lejárt tartozás: "
                    f"{overdue_ref[1].isoformat()}).\n🔗 {link}"
                )
            else:
                msg = (
                    f"💸 Késedelmi felár (+10%) felszámítva: {partner.name} — "
                    f"elszámolás: {settlement.total_gross:,.0f} Ft (lejárt tartozás: "
                    f"{overdue_ref[1].isoformat()}).\n🔗 {link}"
                ).replace(",", " ")
            boss_ids = (
                await db.execute(select(User.id).where(User.role.in_(("admin", "manager"))))
            ).scalars().all()
            for emp in (
                await db.execute(select(_Emp).where(_Emp.user_id.in_(boss_ids)))
            ).scalars().all():
                await _send_p(db, emp, msg)
        except Exception:  # pragma: no cover — értesítési hiba nem akaszt
            import logging

            logging.getLogger(__name__).warning("late fee notify failed", exc_info=True)

    # Automatizálások (háttérben, saját sessionnel)
    from app.services.wfm.automation import fire_event

    fire_event("settlement.created", {
        "_partner_id": partner.id,
        "_settlement_id": str(settlement.id),
        "partner_nev": partner.name,
        "partner_kod": partner.partner_code,
        "partner_email": partner.contact_email,
        "vegosszeg_brutto": settlement.total_gross,
        "vegosszeg_netto": settlement.total_net,
        "fizetes_mod": settlement.payment_method,
        "elszamolo": settlement.settled_by_name,
        "ceg": settlement.invoicing_company or "",
        "afa_nelkul": "igen" if settlement.no_vat else "nem",
    })
    # Alacsony készlet: a leltár utáni mennyiség a küszöb alatt van-e
    for line_in in body.lines:
        try:
            prod = await _get_product_or_404(db, line_in.product_id)
        except HTTPException:
            continue
        st = (
            await db.execute(
                select(PartnerStock).where(
                    PartnerStock.partner_id == partner.id,
                    PartnerStock.product_id == prod.id,
                )
            )
        ).scalar_one_or_none()
        threshold = (st.min_quantity if st and st.min_quantity is not None
                     else prod.low_stock_threshold)
        if threshold is not None and line_in.physical_qty <= threshold:
            fire_event("stock.low", {
                "_partner_id": partner.id,
                "partner_nev": partner.name,
                "termek_nev": prod.name,
                "keszlet_kg": line_in.physical_qty,
                "kuszob_kg": threshold,
            })

    # A partner feldolgozatlan számláló-bejelentései lezárulnak — ez az
    # elszámolás dolgozta fel őket.
    from app.models import CounterReport as _CR

    open_reports = (
        await db.execute(
            select(_CR).where(
                _CR.partner_id == partner.id, _CR.processed_at.is_(None),
            )
        )
    ).scalars().all()
    for r in open_reports:
        r.processed_at = datetime.now(UTC)
        r.settlement_id = settlement.id
    if open_reports:
        await db.commit()

    # Automata számlázás: MINDEN elszámolás mentése után a számla azonnal
    # kiállítódik (kivéve a kedvezményes / ÁFA nélkülit) — best-effort: hiba
    # esetén a mentés érvényes marad, a Kiszámlázás gombbal pótolható.
    if not settlement.no_vat and settlement.total_net > 0:
        from app.services.wfm.invoicing import create_invoice_for_settlement

        try:
            document_id, mode, due = await create_invoice_for_settlement(
                db, settlement, partner,
            )
            settlement.invoiced = True
            settlement.billingo_document_id = document_id
            settlement.billingo_status = mode
            await _auto_send_invoice(db, settlement, partner, document_id)
            # Utánvét/készpénz/kártya: azonnal fizetve; utalásnál határidő.
            if settlement.payment_method in ("cash", "card", "cod"):
                settlement.payment_status = "paid"
                settlement.paid_at = datetime.now(UTC)
            else:
                settlement.payment_status = "outstanding"
                settlement.due_date = due
            await record_audit(
                db, actor=actor, action="settlement.auto_invoice",
                entity_type="settlement", entity_id=str(settlement.id),
                detail={"billingo_id": document_id, "mode": mode}, request=request,
            )
            await db.commit()
            await _cashbook_autopush(db, settlement)
        except Exception:
            logger.warning("auto billing failed for %s", settlement.id, exc_info=True)
            settlement.billingo_status = "error"
            await db.commit()

    out = _settlement_out(settlement, partner.name)
    out.lines = [
        _line_out(line)
        for line in (
            await db.execute(
                select(SettlementLine).where(SettlementLine.settlement_id == settlement.id)
            )
        ).scalars()
    ]
    out.machines = [
        _machine_out(m)
        for m in (
            await db.execute(
                select(SettlementMachine)
                .where(SettlementMachine.settlement_id == settlement.id)
                .order_by(SettlementMachine.barcode)
            )
        ).scalars()
    ]
    return out


@settlements_router.get("", response_model=list[SettlementOut])
async def list_settlements(
    partner_id: str | None = Query(default=None),
    settled_by: str | None = Query(default=None),  # user_id
    company: str | None = Query(default=None),  # xp | pc — cégenkénti bontás
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    scope: str = Query(default="all", pattern="^(all|system)$"),  # system = csak a rendszerben készültek
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_perm("settlements")),
):
    # Az előző elszámolás időpontja partnerenként (időszak-kezdet) — a teljes
    # állományon számolt ablak-függvény, hogy a szűrők ne csonkolják.
    prev_sub = (
        select(
            Settlement.id.label("sid"),
            type_coerce(
                sa_func.lag(Settlement.created_at).over(
                    partition_by=Settlement.partner_id,
                    order_by=Settlement.created_at,
                ),
                DateTime(timezone=True),
            ).label("prev_at"),
        )
    ).subquery()
    query = (
        select(Settlement, Partner.name, prev_sub.c.prev_at)
        .join(Partner, Partner.id == Settlement.partner_id)
        .join(prev_sub, prev_sub.c.sid == Settlement.id)
        .order_by(Settlement.created_at.desc())
    )
    if company:
        if company not in ("xp", "pc"):
            raise HTTPException(status_code=422, detail={"code": "settlement.bad_company"})
        query = query.where(Settlement.invoicing_company == company)
    if partner_id:
        try:
            query = query.where(Settlement.partner_id == uuid.UUID(partner_id))
        except ValueError:
            raise HTTPException(status_code=422, detail={"code": "settlement.bad_partner"})
    if scope == "system":
        from app.api.stats import CASH_EPOCH

        query = query.where(Settlement.created_at >= datetime.combine(CASH_EPOCH, time.min, tzinfo=UTC))
    if settled_by:
        try:
            query = query.where(Settlement.settled_by_user_id == uuid.UUID(settled_by))
        except ValueError:
            raise HTTPException(status_code=422, detail={"code": "settlement.bad_user"})
    if date_from:
        query = query.where(Settlement.created_at >= datetime.combine(date_from, datetime.min.time()))
    if date_to:
        query = query.where(Settlement.created_at <= datetime.combine(date_to, datetime.max.time()))

    rows = (await db.execute(query.limit(1000))).all()
    out = []
    for s, name, prev_at in rows:
        item = _settlement_out(s, name)
        item.previous_at = prev_at
        out.append(item)
    return out


@settlements_router.post("/bulk-delete")
async def bulk_delete_settlements(
    body: BulkDeleteBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_perm("delete")),
):
    """Elszámolások (tömeges) törlése. Már kiszámlázott elszámolás nem
    törölhető (a Billingó-bizonylat létezik). Törléskor a levont készlet
    visszakerül a partner külső raktárába (revert mozgással), így az
    elszámolás megismételhető."""
    deleted = 0
    blocked: list[dict] = []
    for raw in body.ids:
        try:
            sid = uuid.UUID(raw)
        except ValueError:
            continue
        settlement = (
            await db.execute(select(Settlement).where(Settlement.id == sid))
        ).scalar_one_or_none()
        if settlement is None:
            continue
        partner_name = (
            await db.execute(select(Partner.name).where(Partner.id == settlement.partner_id))
        ).scalar_one_or_none()
        label = f"{partner_name or '?'} ({settlement.created_at:%Y-%m-%d})"
        if settlement.invoiced:
            blocked.append({"id": str(sid), "name": label, "code": "settlement.invoiced"})
            continue

        lines = (
            (
                await db.execute(
                    select(SettlementLine).where(SettlementLine.settlement_id == sid)
                )
            )
            .scalars()
            .all()
        )
        # Készlet-visszaállítás: a fogyás visszakerül a partner raktárába.
        for line in lines:
            if line.product_id is None or line.consumed_qty <= 0:
                continue  # törölt termék fogyása nem állítható vissza
            if line.amount_net == 0 and line.price_per_portion == 0 and "átadva" in line.product_name:
                # 204. kör: a 0 Ft-os „átadva” tájékoztató sor NEM fogyás (átadott/feltöltött
                # kávé) — visszaállítani nincs mit; a készlet-növekedés mozgása megmarad
                continue
            stock = (
                await db.execute(
                    select(PartnerStock).where(
                        PartnerStock.partner_id == settlement.partner_id,
                        PartnerStock.product_id == line.product_id,
                    )
                )
            ).scalar_one_or_none()
            if stock is None:
                stock = PartnerStock(
                    partner_id=settlement.partner_id, product_id=line.product_id, quantity=0.0
                )
                db.add(stock)
            stock.quantity += line.consumed_qty
            db.add(
                StockMovement(
                    partner_id=settlement.partner_id, product_id=line.product_id,
                    action="revert", quantity_delta=line.consumed_qty,
                    note=f"elszámolás törölve ({label})", actor_user_id=actor.id,
                )
            )
        # az eredeti fogyás-mozgások megmaradnak, csak a hivatkozás oldódik
        await db.execute(
            sa_update(StockMovement)
            .where(StockMovement.settlement_id == sid)
            .values(settlement_id=None)
        )
        await db.execute(sa_delete(SettlementLine).where(SettlementLine.settlement_id == sid))
        await db.delete(settlement)
        deleted += 1
    await record_audit(
        db, actor=actor, action="settlement.bulk_delete", entity_type="settlement",
        detail={"deleted": deleted, "blocked": len(blocked)}, request=request,
    )
    await db.commit()
    return {"deleted": deleted, "blocked": blocked}


# ─── Üzletkötő-elszámolás (Phase 4) ──────────────────────────────────────────
# FONTOS: a statikus útvonalak (/agents, /summary) a /{settlement_id} ELŐTT
# legyenek, különben a path-paraméter elnyelné őket.


class AgentOut(BaseModel):
    user_id: str | None
    name: str
    count: int


@settlements_router.get("/agents", response_model=list[AgentOut])
async def settlement_agents(
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_perm("agent_report")),
):
    """Az elszámolást végzők (üzletkötők) listája — a szűrő legördülőhöz."""
    rows = (
        await db.execute(
            select(
                Settlement.settled_by_user_id,
                Settlement.settled_by_name,
                sa_func.count(),
            )
            .group_by(Settlement.settled_by_user_id, Settlement.settled_by_name)
            .order_by(Settlement.settled_by_name)
        )
    ).all()
    return [
        AgentOut(user_id=str(uid) if uid else None, name=name, count=int(cnt))
        for uid, name, cnt in rows
    ]


class PendingReportOut(BaseModel):
    id: str
    partner_id: str | None
    partner_name: str | None
    asset_name: str | None
    barcode: str | None
    counters: list[int] | None
    total: int | None
    stock_kg: float | None
    reporter_name: str | None
    created_at: datetime


@settlements_router.get("/pending-reports", response_model=list[PendingReportOut])
async def pending_counter_reports(
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_perm("settlements")),
):
    """Feldolgozatlan (még el nem számolt) számláló-bejelentések (0df8e8ea):
    a QR-oldali bejelentés ÖNMAGÁBAN nem elszámolás — itt látszik, hogy mi
    vár a képviselőre, és egy kattintással tölthető be az elszámolásba."""
    from app.models import Asset as _Asset, CounterReport

    rows = (
        await db.execute(
            select(CounterReport, Partner.name, _Asset.name)
            .outerjoin(Partner, Partner.id == CounterReport.partner_id)
            .outerjoin(_Asset, _Asset.id == CounterReport.asset_id)
            .where(CounterReport.processed_at.is_(None))
            .order_by(CounterReport.created_at.desc())
            .limit(100)
        )
    ).all()
    return [
        PendingReportOut(
            id=str(r.id), partner_id=str(r.partner_id) if r.partner_id else None,
            partner_name=pname, asset_name=aname, barcode=r.barcode,
            counters=r.counters, total=r.total, stock_kg=r.stock_kg,
            reporter_name=r.reporter_name, created_at=r.created_at,
        )
        for r, pname, aname in rows
    ]


def _payment_filters(query, settled_by, date_from, date_to):
    if settled_by:
        try:
            query = query.where(Settlement.settled_by_user_id == uuid.UUID(settled_by))
        except ValueError:
            raise HTTPException(status_code=422, detail={"code": "settlement.bad_user"})
    if date_from:
        query = query.where(Settlement.created_at >= datetime.combine(date_from, datetime.min.time()))
    if date_to:
        query = query.where(Settlement.created_at <= datetime.combine(date_to, datetime.max.time()))
    return query


@settlements_router.get("/summary")
async def settlement_summary(
    settled_by: str | None = Query(default=None),
    company: str | None = Query(default=None),  # xp | pc — cégenkénti bontás
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_perm("agent_report")),
):
    """Fizetési módonkénti összesítés (üzletkötő-elszámoláshoz): darab + nettó +
    bruttó, a teljes összeg, valamint számlázó cégenkénti bontás."""
    query = _payment_filters(select(Settlement), settled_by, date_from, date_to)
    if company:
        if company not in ("xp", "pc"):
            raise HTTPException(status_code=422, detail={"code": "settlement.bad_company"})
        query = query.where(Settlement.invoicing_company == company)
    settlements = (await db.execute(query)).scalars().all()

    by_payment = {m: {"count": 0, "net": 0.0, "gross": 0.0} for m in PAYMENT_METHODS}
    by_company = {c: {"count": 0, "net": 0.0, "gross": 0.0} for c in ("xp", "pc", "none")}
    for s in settlements:
        bucket = by_payment.get(s.payment_method)
        if bucket is not None:
            bucket["count"] += 1
            bucket["net"] += s.total_net
            bucket["gross"] += s.total_gross
        cbucket = by_company[s.invoicing_company if s.invoicing_company in ("xp", "pc") else "none"]
        cbucket["count"] += 1
        cbucket["net"] += s.total_net
        cbucket["gross"] += s.total_gross

    for bucket in (*by_payment.values(), *by_company.values()):
        bucket["net"] = _money(bucket["net"])
        bucket["gross"] = _money(bucket["gross"])

    # Képviselői költségek az időszakban — a kasszából (készpénz) levonódnak.
    from app.models import AgentExpense

    exp_q = select(
        AgentExpense.entry_type,
        sa_func.coalesce(sa_func.sum(AgentExpense.amount_gross), 0.0),
    ).group_by(AgentExpense.entry_type)
    if settled_by:
        try:
            exp_q = exp_q.where(AgentExpense.user_id == uuid.UUID(settled_by))
        except ValueError:
            raise HTTPException(status_code=422, detail={"code": "settlement.bad_user"})
    if date_from:
        exp_q = exp_q.where(AgentExpense.expense_date >= date_from)
    if date_to:
        exp_q = exp_q.where(AgentExpense.expense_date <= date_to)
    by_type = {et or "expense": float(total or 0.0) for et, total in (await db.execute(exp_q)).all()}
    expenses_total = by_type.get("expense", 0.0)
    deposits_total = by_type.get("deposit", 0.0)
    withdrawals_total = by_type.get("withdrawal", 0.0)

    return {
        "by_payment": by_payment,
        "by_company": by_company,
        "total_net": _money(sum(s.total_net for s in settlements)),
        "total_gross": _money(sum(s.total_gross for s in settlements)),
        "count": len(settlements),
        "expenses_total": _money(expenses_total),
        "deposits_total": _money(deposits_total),
        "withdrawals_total": _money(withdrawals_total),
        # Kassza: készpénzes bruttó bevétel + betétek − kivétek − költségek
        "cash_balance": _money(
            by_payment["cash"]["gross"] + deposits_total
            - withdrawals_total - expenses_total
        ),
    }


# ─── Képviselői költségek (a kasszából levonódnak) ──────────────────────────


class ExpenseBody(BaseModel):
    # 209. kör: korrekciónál előjeles (negatív = csökkenti az egyenleget); a többi
    # típusnál a kezelő követeli meg a pozitív összeget.
    amount_gross: float = Field(ge=-10_000_000, le=10_000_000)
    note: str | None = Field(default=None, max_length=512)
    expense_date: date | None = None  # None = ma
    user_id: str | None = None  # csak invoicing joggal írható más nevére
    # Kassza-tétel: expense (költség) | deposit (betét, +) | withdrawal
    # (kivét, -). Betét/kivét CSAK invoicing joggal rögzíthető.
    entry_type: str = Field(default="expense", pattern="^(expense|deposit|withdrawal|adjustment)$")
    supplier: str | None = Field(default=None, max_length=256)  # beszállító
    receipt_no: str | None = Field(default=None, max_length=64)  # bizonylatszám


class ExpenseOut(BaseModel):
    id: str
    user_id: str
    user_name: str | None
    expense_date: date
    amount_gross: float
    note: str | None
    entry_type: str = "expense"
    supplier: str | None = None
    receipt_no: str | None = None
    created_at: datetime


@settlements_router.get("/expenses", response_model=list[ExpenseOut])
async def list_expenses(
    settled_by: str | None = Query(default=None),
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_perm("agent_report")),
):
    from app.models import AgentExpense

    q = select(AgentExpense)
    if settled_by:
        try:
            q = q.where(AgentExpense.user_id == uuid.UUID(settled_by))
        except ValueError:
            raise HTTPException(status_code=422, detail={"code": "settlement.bad_user"})
    if date_from:
        q = q.where(AgentExpense.expense_date >= date_from)
    if date_to:
        q = q.where(AgentExpense.expense_date <= date_to)
    rows = (
        await db.execute(q.order_by(AgentExpense.expense_date.desc()).limit(500))
    ).scalars().all()
    user_ids = {r.user_id for r in rows}
    names: dict = {}
    if user_ids:
        for u in (
            await db.execute(select(User).where(User.id.in_(user_ids)))
        ).scalars():
            names[u.id] = u.display_name
    return [
        ExpenseOut(
            id=str(r.id), user_id=str(r.user_id), user_name=names.get(r.user_id),
            expense_date=r.expense_date, amount_gross=r.amount_gross,
            note=r.note, entry_type=r.entry_type or "expense",
            supplier=r.supplier, receipt_no=r.receipt_no, created_at=r.created_at,
        )
        for r in rows
    ]


@settlements_router.post("/expenses", response_model=ExpenseOut, status_code=201)
async def create_expense(
    body: ExpenseBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(get_current_user),
):
    """Költség rögzítése — a SAJÁT kasszájára MINDEN bejelentkezett dolgozó
    (szervizes is) jogosult, külön jog nélkül (590a9b99); más nevére, illetve
    betét/kivét csak invoicing joggal."""
    from app.api.deps import get_permission_matrix, permissions_for
    from app.models import AgentExpense

    target_id = actor.id
    # Betét/kivét/korrekció CSAK admin és manager (5870270b, e16fec86) — a képviselő csak költséget rögzít.
    if body.entry_type in ("deposit", "withdrawal", "adjustment") and not is_manager(actor):
        raise HTTPException(status_code=403, detail={"code": "auth.forbidden"})
    # 209. kör: a korrekció előjeles és nem nulla; minden más típus pozitív
    if body.entry_type == "adjustment":
        if body.amount_gross == 0:
            raise HTTPException(status_code=422, detail={"code": "expense.amount_required"})
    elif body.amount_gross <= 0:
        raise HTTPException(status_code=422, detail={"code": "expense.amount_required"})
    needs_invoicing = bool(body.user_id and body.user_id != str(actor.id))
    if needs_invoicing:
        matrix = await get_permission_matrix(db)
        if "invoicing" not in permissions_for(actor.role, matrix):
            raise HTTPException(status_code=403, detail={"code": "auth.forbidden"})
    if body.user_id and body.user_id != str(actor.id):
        try:
            target_id = uuid.UUID(body.user_id)
        except ValueError:
            raise HTTPException(status_code=404, detail={"code": "user.not_found"})
    exp = AgentExpense(
        user_id=target_id,
        expense_date=body.expense_date or date.today(),
        amount_gross=body.amount_gross,
        note=body.note,
        entry_type=body.entry_type,
        supplier=(body.supplier or "").strip() or None,
        receipt_no=(body.receipt_no or "").strip() or None,
        created_by=actor.id,
    )
    db.add(exp)
    await db.flush()
    await record_audit(
        db, actor=actor, action="expense.create", entity_type="agent_expense",
        entity_id=str(exp.id),
        detail={"amount": body.amount_gross, "note": body.note}, request=request,
    )
    await db.commit()
    return ExpenseOut(
        id=str(exp.id), user_id=str(exp.user_id), user_name=actor.display_name,
        expense_date=exp.expense_date, amount_gross=exp.amount_gross,
        note=exp.note, entry_type=exp.entry_type, supplier=exp.supplier,
        receipt_no=exp.receipt_no, created_at=exp.created_at,
    )


@settlements_router.delete("/expenses/{expense_id}")
async def delete_expense(
    expense_id: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_perm("invoicing")),
):
    from app.models import AgentExpense

    try:
        eid = uuid.UUID(expense_id)
    except ValueError:
        raise HTTPException(status_code=404, detail={"code": "expense.not_found"})
    exp = (
        await db.execute(select(AgentExpense).where(AgentExpense.id == eid))
    ).scalar_one_or_none()
    if exp is None:
        raise HTTPException(status_code=404, detail={"code": "expense.not_found"})
    await record_audit(
        db, actor=actor, action="expense.delete", entity_type="agent_expense",
        entity_id=str(exp.id), detail={"amount": exp.amount_gross}, request=request,
    )
    await db.delete(exp)
    await db.commit()
    return {"ok": True}


class DuePartnerOut(BaseModel):
    partner_id: str
    phone_visit: bool = False  # telefonos partner karbantartó-látogatása
    partner_code: str | None
    name: str
    contact_phone: str | None
    address: str | None = None  # útvonal-tervezéshez
    city: str | None = None  # földrajzi csoportosításhoz
    last_settlement_at: datetime | None  # None = még sosem volt elszámolva
    days_since: int | None
    stock_products: int  # hány termékből van kint készlete
    # Ütemezés a szerződésből: 1/2/4 hetente (alapértelmezés 4), azonos
    # napokon; a következő időpont kedd–csütörtökre igazítva.
    interval_weeks: int = 4
    next_due: date | None = None
    # Fogyás-előrejelzés az elszámolás-előzményekből (utolsó 180 nap):
    avg_daily_kg: float | None = None  # átlagos napi fogyás (kg)
    days_left: int | None = None  # várhatóan ennyi nap múlva fogy ki
    suggested_kg: float | None = None  # javasolt vinnivaló (30 napra)
    # 133. kör — telemetria a partner kávégépeiről (ha van hozzákötve):
    tel_machines: int = 0  # hány gép van a partnerhez kötve
    tel_drinks_since: int | None = None  # italok az utolsó elszámolás óta (vagy 30 nap)
    tel_daily_drinks: float | None = None  # átlagos napi ital (utolsó 14 nap)
    tel_days_left: int | None = None  # adag-készlet / napi ital
    tel_open_errors: int = 0  # nyitott gép-hibák (szervizlátogatás)
    tel_offline: bool = False  # minden gép >24 órája nem jelentkezett
    due_reasons: list[str] = []  # schedule | runs_out | tel_runs_out | tel_error | tel_offline


@settlements_router.get("/due", response_model=list[DuePartnerOut])
async def due_settlements(
    days: int = Query(default=30, ge=1, le=365),  # kompatibilitás — nem használt
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_perm("settlements")),
):
    """Esedékes elszámolások (látogatási terv): azok az aktív partnerek, akiknél
    van kint készlet vagy volt már elszámolás, és az utolsó elszámolásuk a
    szerződéses gyakoriságnál (1/2/4 hét, alapértelmezés 4) régebben történt
    (vagy még sosem) VAGY a fogyás-előrejelzés szerint 7 napon belül kifogynak.
    A legrégebben elszámoltak elöl."""
    last_at = {
        pid: at
        for pid, at in (
            await db.execute(
                select(Settlement.partner_id, sa_func.max(Settlement.created_at))
                .group_by(Settlement.partner_id)
            )
        ).all()
    }
    stock_counts = {
        pid: int(cnt)
        for pid, cnt in (
            await db.execute(
                select(PartnerStock.partner_id, sa_func.count())
                .where(PartnerStock.quantity > 0)
                .group_by(PartnerStock.partner_id)
            )
        ).all()
    }
    stock_kg = {
        pid: float(total or 0)
        for pid, total in (
            await db.execute(
                select(PartnerStock.partner_id, sa_func.sum(PartnerStock.quantity))
                .group_by(PartnerStock.partner_id)
            )
        ).all()
    }

    # Fogyás az utolsó 180 nap elszámolásaiból: összes fogyás (kg) + időablak.
    now = datetime.now(UTC)
    window_start = now - timedelta(days=180)
    consumption = {
        pid: (float(kg or 0), first, last)
        for pid, kg, first, last in (
            await db.execute(
                select(
                    Settlement.partner_id,
                    sa_func.sum(SettlementLine.consumed_qty),
                    sa_func.min(Settlement.created_at),
                    sa_func.max(Settlement.created_at),
                )
                .join(SettlementLine, SettlementLine.settlement_id == Settlement.id)
                .where(Settlement.created_at >= window_start)
                .group_by(Settlement.partner_id)
            )
        ).all()
    }

    def _aware(dt: datetime | None) -> datetime | None:
        if dt is not None and dt.tzinfo is None:
            return dt.replace(tzinfo=UTC)  # SQLite naiv datetime-ot ad vissza
        return dt

    # 133. kör: telemetria a partnerhez kötött kávégépekről
    tel = await _telemetry_by_partner(db, last_at, now)

    relevant = set(last_at) | set(stock_counts) | set(tel)
    if not relevant:
        return []
    partners = (
        await db.execute(
            select(Partner).where(Partner.id.in_(relevant), Partner.is_active.is_(True))
        )
    ).scalars().all()

    def _tue_thu(d: date) -> date:
        """A javasolt napot a kedd–csütörtök ablakba igazítja (hétfő→kedd,
        péntek→csütörtök, szombat→csütörtök, vasárnap→kedd)."""
        shift = {0: 1, 4: -1, 5: -2, 6: 2}.get(d.weekday(), 0)
        return d + timedelta(days=shift)

    out: list[DuePartnerOut] = []
    for p in partners:
        last = _aware(last_at.get(p.id))
        since = (now - last).days if last is not None else None
        interval_weeks = p.contract_settlement_weeks or 4
        # Telefonos elszámolású partner: az útvonalba NEM kerül be — kivéve,
        # ha a szerződésben karbantartó-látogatási ciklus (visit_weeks) van.
        phone = bool(getattr(p, "contract_phone_settlement", False))
        if phone:
            if not p.contract_visit_weeks:
                continue
            interval_weeks = p.contract_visit_weeks
        interval_days = interval_weeks * 7
        next_due = (
            _tue_thu((last + timedelta(days=interval_days)).date())
            if last is not None
            else None
        )

        avg_daily = days_left = suggested = None
        cons = consumption.get(p.id)
        if cons and cons[0] > 0:
            kg, first, clast = cons[0], _aware(cons[1]), _aware(cons[2])
            span = max((clast - first).days if first and clast else 0, 14)
            avg_daily = round(kg / span, 3)
            if avg_daily > 0:
                remaining = stock_kg.get(p.id, 0.0)
                days_left = max(int(remaining / avg_daily), 0)
                suggested = round(max(avg_daily * 30 - remaining, 0), 1)

        runs_out_soon = days_left is not None and days_left <= 7
        due_by_schedule = next_due is None or next_due <= now.date()
        t = tel.get(p.id)
        tel_runs_out = bool(t and t["days_left"] is not None and t["days_left"] <= 7)
        tel_error = bool(t and t["open_errors"] > 0)
        tel_offline = bool(t and t["offline"])
        reasons = [
            r for r, ok in (
                ("schedule", due_by_schedule), ("runs_out", runs_out_soon),
                ("tel_runs_out", tel_runs_out), ("tel_error", tel_error), ("tel_offline", tel_offline),
            ) if ok
        ]
        if not reasons:
            continue
        if t and t["days_left"] is not None and (days_left is None or t["days_left"] < days_left):
            days_left = t["days_left"]  # a telemetria pontosabb, mint az elszámolás-előzmény
        out.append(
            DuePartnerOut(
                tel_machines=t["machines"] if t else 0,
                tel_drinks_since=t["drinks_since"] if t else None,
                tel_daily_drinks=t["daily"] if t else None,
                tel_days_left=t["days_left"] if t else None,
                tel_open_errors=t["open_errors"] if t else 0,
                tel_offline=tel_offline,
                due_reasons=reasons,
                partner_id=str(p.id),
                partner_code=p.partner_code,
                name=p.name,
                contact_phone=p.contact_phone,
                address=p.address,
                city=p.address_city,
                last_settlement_at=last,
                days_since=since,
                stock_products=stock_counts.get(p.id, 0),
                interval_weeks=interval_weeks,
                next_due=next_due,
                avg_daily_kg=avg_daily,
                days_left=days_left,
                suggested_kg=suggested,
                phone_visit=phone,
            )
        )
    # gép-hibások legelöl, aztán a hamarosan kifogyók, a sosem elszámoltak, majd a legrégebbiek
    out.sort(
        key=lambda d: (
            0 if d.tel_open_errors > 0 else 1,
            d.days_left if d.days_left is not None and d.days_left <= 7 else 999,
            d.days_since is not None,
            -(d.days_since or 0),
        )
    )
    return out


async def _telemetry_by_partner(db: AsyncSession, last_at: dict, now: datetime) -> dict:
    """Partnerenként a hozzákötött kávégépek telemetriája (133. kör):
    gépek száma, italok az utolsó elszámolás óta (vagy 30 nap), napi átlag az
    utolsó 14 napból, kifogyás-becslés az adag-készletből, nyitott hibák, offline."""
    from app.models import VendingError, VendingMachine, VendingSalesDay

    machines = (
        await db.execute(
            select(VendingMachine.id, VendingMachine.partner_id, VendingMachine.last_seen_at)
            .where(VendingMachine.partner_id.is_not(None), VendingMachine.is_active.is_(True))
        )
    ).all()
    if not machines:
        return {}
    by_partner: dict = {}
    machine_partner: dict = {}
    for mid, pid, seen in machines:
        machine_partner[mid] = pid
        entry = by_partner.setdefault(pid, {"machines": 0, "seen": [], "drinks_since": 0, "daily": None, "days_left": None, "open_errors": 0, "offline": False})
        entry["machines"] += 1
        entry["seen"].append(seen)

    today = now.date()
    window14 = today - timedelta(days=14)
    window30 = today - timedelta(days=30)
    sales = (
        await db.execute(
            select(VendingSalesDay.machine_id, VendingSalesDay.day, VendingSalesDay.drinks_ok)
            .where(VendingSalesDay.machine_id.in_(list(machine_partner)), VendingSalesDay.day >= window30)
        )
    ).all()
    daily_sum: dict = {}
    for mid, day, ok in sales:
        pid = machine_partner[mid]
        last = last_at.get(pid)
        since_day = (last.date() if last is not None else window30)
        if day >= since_day:
            by_partner[pid]["drinks_since"] += int(ok or 0)
        if day >= window14:
            daily_sum[pid] = daily_sum.get(pid, 0) + int(ok or 0)
    # adag-készlet partnerenként (külső raktár: kg / adag-grammsúly)
    stock_rows = (
        await db.execute(
            select(PartnerStock.partner_id, PartnerStock.quantity, Product.grams_per_portion)
            .join(Product, Product.id == PartnerStock.product_id)
            .where(PartnerStock.partner_id.in_(list(by_partner)))
        )
    ).all()
    portions: dict = {}
    for pid, qty, gpp in stock_rows:
        portions[pid] = portions.get(pid, 0.0) + float(portions_from(qty, gpp))
    for pid, entry in by_partner.items():
        if pid in daily_sum and daily_sum[pid] > 0:
            entry["daily"] = round(daily_sum[pid] / 14, 2)
            if pid in portions:
                entry["days_left"] = max(int(portions[pid] / entry["daily"]), 0)
        seen = [s for s in entry.pop("seen") if s is not None]
        entry["offline"] = not seen or all((now - (s if s.tzinfo else s.replace(tzinfo=UTC))).total_seconds() > 86400 for s in seen)
    errors = (
        await db.execute(
            select(VendingError.machine_id, sa_func.count())
            .where(VendingError.machine_id.in_(list(machine_partner)), VendingError.resolved_at.is_(None))
            .group_by(VendingError.machine_id)
        )
    ).all()
    for mid, cnt in errors:
        by_partner[machine_partner[mid]]["open_errors"] += int(cnt)
    return by_partner


@settlements_router.get("/monthly-report")
async def monthly_report(
    year: int = Query(ge=2000, le=2100),
    month: int = Query(ge=1, le=12),
    company: str | None = Query(default=None),  # xp | pc | None (összes)
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_perm("agent_report")),
):
    """Havi zárás PDF a könyvelőnek — cégenként vagy összesítve."""
    from fastapi import Response

    from app.services.wfm.billingo_service import COMPANIES
    from app.services.wfm.monthly_report import build_monthly_report_pdf

    if company is not None and company not in ("xp", "pc"):
        raise HTTPException(status_code=422, detail={"code": "settlement.bad_company"})
    start = datetime(year, month, 1, tzinfo=UTC)
    end = datetime(year + 1, 1, 1, tzinfo=UTC) if month == 12 else datetime(year, month + 1, 1, tzinfo=UTC)

    query = (
        select(Settlement, Partner.name)
        .join(Partner, Partner.id == Settlement.partner_id)
        .where(Settlement.created_at >= start, Settlement.created_at < end)
        .order_by(Settlement.created_at)
    )
    if company:
        query = query.where(Settlement.invoicing_company == company)
    rows = [
        {
            "date": f"{s.created_at:%m.%d. %H:%M}",
            "partner": name or "—",
            "method": s.payment_method,
            "net": s.total_net,
            "gross": s.total_gross,
            "invoiced": s.invoiced,
            "payment_status": s.payment_status,
        }
        for s, name in (await db.execute(query)).all()
    ]
    pdf = build_monthly_report_pdf(
        company_label=COMPANIES.get(company, "Mindkét cég összesítve") if company else "Mindkét cég összesítve",
        period_label=f"{year}. {month:02d}. hónap",
        rows=rows,
    )
    fn = f"zaras-{company or 'osszes'}-{year}-{month:02d}.pdf"
    return Response(
        content=pdf, media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{fn}"'},
    )


class ReceivableOut(BaseModel):
    id: str
    partner_id: str
    partner_name: str | None
    payment_method: str
    total_gross: float
    billingo_document_id: str | None
    billingo_status: str | None
    due_date: date | None
    days_overdue: int  # 0, ha még nem járt le
    created_at: datetime


@settlements_router.get("/receivables", response_model=list[ReceivableOut])
async def list_receivables(
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_perm("invoicing")),
):
    """Kintlévőségek: kiszámlázott, de még nem fizetett elszámolások.
    A lejártak elöl, a legrégebb óta lejárt legfelül."""
    rows = (
        await db.execute(
            select(Settlement, Partner.name)
            .join(Partner, Partner.id == Settlement.partner_id)
            .where(Settlement.invoiced.is_(True), Settlement.payment_status == "outstanding")
            .order_by(Settlement.due_date.asc().nulls_last())
        )
    ).all()
    today = date.today()
    out = []
    for s, partner_name in rows:
        overdue = (today - s.due_date).days if s.due_date and s.due_date < today else 0
        out.append(
            ReceivableOut(
                id=str(s.id),
                partner_id=str(s.partner_id),
                partner_name=partner_name,
                payment_method=s.payment_method,
                total_gross=s.total_gross,
                billingo_document_id=s.billingo_document_id,
                billingo_status=s.billingo_status,
                due_date=s.due_date,
                days_overdue=overdue,
                created_at=s.created_at,
            )
        )
    out.sort(key=lambda r: -r.days_overdue)
    return out


async def _cashbook_autopush(db: AsyncSession, s: Settlement) -> None:
    """Best-effort feladás a CashBooknak (számla-kiállításkor és fizetéskor).
    Hiba esetén csak a státusz jelzi — a fő folyamatot sosem akasztja meg."""
    from app.services.wfm.cashbook_service import get_or_create_settings, send_settlement

    try:
        modules = license_service.effective_modules(await license_service.get_license_row(db))
        if modules is not None and "cashbook" not in modules:
            return
        settings = await get_or_create_settings(db)
        if not settings.enabled or not settings.api_key_encrypted:
            return
        pool_hash, status = await send_settlement(db, s)
        s.cashbook_hash = pool_hash or s.cashbook_hash
        s.cashbook_status = status
        s.cashbook_sent_at = datetime.now(UTC)
        await db.commit()
    except Exception:
        logger.warning("CashBook autopush hiba (settlement %s)", s.id, exc_info=True)
        try:
            s.cashbook_status = "error"
            await db.commit()
        except Exception:
            pass


@settlements_router.post(
    "/{settlement_id}/cashbook", response_model=SettlementOut,
    dependencies=[Depends(license_service.require_module("cashbook"))],
)
async def push_settlement_to_cashbook(
    settlement_id: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_perm("invoicing")),
):
    """Kézi feladás/újraküldés a CashBooknak — fizetett számlánál a
    kiegyenlítés-blokkal együtt megy az XML."""
    from app.services.wfm.cashbook_service import send_settlement

    s = await _get_settlement_or_404(db, settlement_id)
    try:
        pool_hash, status = await send_settlement(db, s)
    except ValueError as exc:
        code = str(exc)
        if code == "cashbook_no_items":
            raise HTTPException(status_code=422, detail={"code": "settlement.no_items"})
        raise HTTPException(status_code=422, detail={"code": "settings.cashbook_not_configured"})
    except Exception:
        s.cashbook_status = "error"
        await db.commit()
        raise HTTPException(status_code=502, detail={"code": "settlement.cashbook_failed"})
    s.cashbook_hash = pool_hash or s.cashbook_hash
    s.cashbook_status = status
    s.cashbook_sent_at = datetime.now(UTC)
    partner_name = (
        await db.execute(select(Partner.name).where(Partner.id == s.partner_id))
    ).scalar_one_or_none()
    await record_audit(
        db, actor=actor, action="settlement.cashbook_push", entity_type="settlement",
        entity_id=str(s.id), detail={"status": status}, request=request,
    )
    await db.commit()
    return _settlement_out(s, partner_name)


@settlements_router.post("/{settlement_id}/mark-paid", response_model=SettlementOut)
async def mark_settlement_paid(
    settlement_id: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_perm("invoicing")),
):
    """Kézi „fizetve” jelölés (pl. beérkezett utalás alapján)."""
    s = await _get_settlement_or_404(db, settlement_id)
    if not s.invoiced:
        raise HTTPException(status_code=422, detail={"code": "settlement.not_invoiced"})
    if s.payment_status == "paid":
        raise HTTPException(status_code=409, detail={"code": "settlement.already_paid"})
    s.payment_status = "paid"
    s.paid_at = datetime.now(UTC)
    partner_name = (
        await db.execute(select(Partner.name).where(Partner.id == s.partner_id))
    ).scalar_one_or_none()
    await record_audit(
        db, actor=actor, action="settlement.mark_paid", entity_type="settlement",
        entity_id=str(s.id), request=request,
    )
    await db.commit()
    await _cashbook_autopush(db, s)  # kiegyenlítés feladása (best-effort)
    from app.services.wfm.payment_sync import fire_paid_event

    await fire_paid_event(db, s, (await db.get(Partner, s.partner_id)) if s.partner_id else None, "kézi")
    return _settlement_out(s, partner_name)


@settlements_router.post("/{settlement_id}/sync-payment")
async def sync_settlement_payment(
    settlement_id: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_perm("invoicing")),
):
    """Fizetési státusz frissítése a Billingóból. Ha ott már fizetve, itt is
    fizetettre áll."""
    from app.services.wfm.invoicing import fetch_payment_status

    s = await _get_settlement_or_404(db, settlement_id)
    if not s.invoiced or not s.billingo_document_id:
        raise HTTPException(status_code=422, detail={"code": "settlement.not_invoiced"})
    try:
        status = await fetch_payment_status(db, s.billingo_document_id, s.invoicing_company)
    except ValueError:
        raise HTTPException(status_code=422, detail={"code": "settings.billingo_not_configured"})
    except Exception:
        raise HTTPException(status_code=502, detail={"code": "settlement.sync_failed"})

    changed = False
    if status == "paid" and s.payment_status != "paid":
        s.payment_status = "paid"
        s.paid_at = datetime.now(UTC)
        changed = True
    if changed:
        await record_audit(
            db, actor=actor, action="settlement.payment_synced", entity_type="settlement",
            entity_id=str(s.id), detail={"billingo_status": status, "number": s.billingo_document_number}, request=request,
        )
        await db.commit()
        await _cashbook_autopush(db, s)  # kiegyenlítés feladása (best-effort)
        from app.services.wfm.payment_sync import fire_paid_event

        await fire_paid_event(db, s, (await db.get(Partner, s.partner_id)) if s.partner_id else None, "Billingó")
    return {"billingo_payment_status": status, "payment_status": s.payment_status}


@settlements_router.get("/{settlement_id}", response_model=SettlementOut)
async def get_settlement(
    settlement_id: str,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_perm("settlements")),
):
    s = await _get_settlement_or_404(db, settlement_id)
    partner = (
        await db.execute(select(Partner.name).where(Partner.id == s.partner_id))
    ).scalar_one_or_none()
    out = _settlement_out(s, partner)
    out.previous_at = await _previous_settlement_at(db, s)
    out.lines = [
        _line_out(line)
        for line in (
            await db.execute(
                select(SettlementLine).where(SettlementLine.settlement_id == s.id)
            )
        ).scalars()
    ]
    out.machines = [
        _machine_out(m)
        for m in (
            await db.execute(
                select(SettlementMachine)
                .where(SettlementMachine.settlement_id == s.id)
                .order_by(SettlementMachine.barcode)
            )
        ).scalars()
    ]
    return out


@settlements_router.post("/{settlement_id}/invoice", response_model=SettlementOut)
async def invoice_settlement(
    settlement_id: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_perm("invoicing")),
):
    """„Kiszámlázott” gomb: a fogyás kiszámlázása a Billingón keresztül.
    Teszt-módban díjbekérő (proforma) készül, éles módban számla."""
    from app.services.wfm.invoicing import create_invoice_for_settlement

    s = await _get_settlement_or_404(db, settlement_id)
    if s.no_vat:
        # ÁFA/számla nélküli elszámolás — Billingó-számla nem készülhet hozzá.
        raise HTTPException(status_code=409, detail={"code": "settlement.no_vat_no_invoice"})
    if s.invoiced:
        raise HTTPException(status_code=409, detail={"code": "settlement.already_invoiced"})
    partner = (
        await db.execute(select(Partner).where(Partner.id == s.partner_id))
    ).scalar_one_or_none()
    if partner is None:
        raise HTTPException(status_code=404, detail={"code": "partner.not_found"})

    try:
        document_id, mode, due = await create_invoice_for_settlement(db, s, partner)
    except ValueError as exc:
        code = str(exc)
        if code == "billingo_not_configured":
            raise HTTPException(status_code=422, detail={"code": "settings.billingo_not_configured"})
        if code == "billingo_no_items":
            raise HTTPException(status_code=422, detail={"code": "settlement.no_items"})
        raise HTTPException(status_code=502, detail={"code": "settlement.invoice_failed"})
    except Exception:
        s.billingo_status = "error"
        await db.commit()
        raise HTTPException(status_code=502, detail={"code": "settlement.invoice_failed"})

    s.invoiced = True
    await _auto_send_invoice(db, s, partner, document_id)
    s.billingo_document_id = document_id
    s.billingo_status = mode  # 'proforma' (teszt) | 'invoice' (éles)
    # Kintlévőség: utánvét/készpénz/kártya azonnal fizetve; utalásnál
    # határidő fut.
    if s.payment_method in ("cash", "card", "cod"):
        s.payment_status = "paid"
        s.paid_at = datetime.now(UTC)
    else:
        s.payment_status = "outstanding"
        s.due_date = due
    await record_audit(
        db, actor=actor, action="settlement.invoice", entity_type="settlement",
        entity_id=str(s.id), detail={"billingo_id": document_id, "mode": mode}, request=request,
    )
    await db.commit()
    await _cashbook_autopush(db, s)  # könyvelési feladás (best-effort)
    return _settlement_out(s, partner.name)


class TimelineEventOut(BaseModel):
    at: datetime
    kind: str  # audit | stock | delivery
    action: str
    actor: str | None = None
    entity_type: str | None = None
    entity_id: str | None = None
    detail: dict | None = None
    text: str | None = None


class SettlementTimelineOut(BaseModel):
    events: list[TimelineEventOut]
    delivery_notes: list[str]


class SettlementMetaBody(BaseModel):
    payment_method: str | None = Field(default=None, pattern="^(cash|card|transfer|cod)$")
    settled_by_user_id: str | None = None


@settlements_router.patch("/{settlement_id}/meta", response_model=SettlementOut)
async def fix_settlement_meta(
    settlement_id: str,
    body: SettlementMetaBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_perm("settlements")),
):
    """205. kör (50096b2c): a régi rendszerből átemelt (vagy tévesen rögzített)
    elszámolás FIZETÉSI MÓDJA és RÖGZÍTŐJE admin által javítható — ezek döntik el,
    kinek a kasszájában és készpénzként jelenik-e meg. Naplózva (előtte/utána);
    kiszámlázott elszámolásnál a fizetési mód nem írható át (a számla rögzíti)."""
    if actor.role != "admin":
        raise HTTPException(status_code=403, detail={"code": "auth.admin_only"})
    s = await _get_settlement_or_404(db, settlement_id)
    before = {"payment_method": s.payment_method, "settled_by": s.settled_by_name}
    changed = False
    if body.payment_method is not None and body.payment_method != s.payment_method:
        if s.invoiced and s.billingo_document_id:
            raise HTTPException(status_code=422, detail={"code": "settlement.meta_invoiced"})
        if s.no_vat and body.payment_method != "cash":
            raise HTTPException(status_code=422, detail={"code": "settlement.no_vat_cash_only"})
        s.payment_method = body.payment_method
        if body.payment_method in ("cash", "card", "cod"):
            s.payment_status = "paid"
            s.paid_at = s.paid_at or s.created_at
        changed = True
    if body.settled_by_user_id:
        try:
            uid = uuid.UUID(body.settled_by_user_id)
        except ValueError:
            raise HTTPException(status_code=422, detail={"code": "settlement.bad_user"})
        u = (await db.execute(select(User).where(User.id == uid))).scalar_one_or_none()
        if u is None:
            raise HTTPException(status_code=422, detail={"code": "settlement.bad_user"})
        if u.id != s.settled_by_user_id:
            s.settled_by_user_id = u.id
            s.settled_by_name = u.display_name
            changed = True
    if changed:
        await record_audit(
            db, actor=actor, action="settlement.meta_fix", entity_type="settlement",
            entity_id=str(s.id),
            detail={"before": before, "after": {"payment_method": s.payment_method, "settled_by": s.settled_by_name}},
            request=request,
        )
        await db.commit()
        await db.refresh(s)
    pname = (await db.execute(select(Partner.name).where(Partner.id == s.partner_id))).scalar_one_or_none()
    return _settlement_out(s, pname)


@settlements_router.get("/{settlement_id}/timeline", response_model=SettlementTimelineOut)
async def settlement_timeline(
    settlement_id: str,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_perm("settlements")),
):
    """204. kör: mi történt az elszámolással és ki csinálta — a napló eseményei
    (rögzítés, kézi átírás, felár, számla, sztornó, e-mail, aláírás, fizetés, kassza),
    a hozzá kötött készletmozgások (átvett/eladott/feltöltött áru) és a benne
    kiszámlázott szállítólevelek, időrendben."""
    from app.models import AuditEvent, DeliveryNote

    s = await _get_settlement_or_404(db, settlement_id)
    events: list[TimelineEventOut] = []
    user_names: dict = {}

    async def _name(uid) -> str | None:
        if uid is None:
            return None
        if uid not in user_names:
            u = (await db.execute(select(User).where(User.id == uid))).scalar_one_or_none()
            user_names[uid] = (u.display_name if u else None)
        return user_names[uid]

    audits = (
        await db.execute(
            select(AuditEvent)
            .where(AuditEvent.entity_type == "settlement", AuditEvent.entity_id == str(s.id))
            .order_by(AuditEvent.created_at)
        )
    ).scalars().all()
    for a in audits:
        events.append(TimelineEventOut(
            at=a.created_at, kind="audit", action=a.action, actor=await _name(a.actor_user_id),
            entity_type=a.entity_type, entity_id=a.entity_id, detail=a.detail,
        ))
    moves = (
        await db.execute(
            select(StockMovement, Product.name, Product.unit)
            .join(Product, Product.id == StockMovement.product_id)
            .where(StockMovement.settlement_id == s.id)
            .order_by(StockMovement.created_at)
        )
    ).all()
    for mv, pname, unit in moves:
        events.append(TimelineEventOut(
            at=mv.created_at, kind="stock", action=f"stock.{mv.action}", actor=await _name(mv.actor_user_id),
            detail={"product": pname, "delta": mv.quantity_delta, "unit": unit, "note": mv.note, "unit_cost": mv.unit_cost},
            text=f"{pname}: {mv.quantity_delta:+g} {unit}" + (f" — {mv.note}" if mv.note else ""),
        ))
    notes = (
        await db.execute(select(DeliveryNote).where(DeliveryNote.settlement_id == s.id).order_by(DeliveryNote.created_at))
    ).scalars().all()
    for dn in notes:
        events.append(TimelineEventOut(at=dn.created_at, kind="delivery", action="delivery.settled", detail={"serial": dn.serial}, text=dn.serial))
    events.sort(key=lambda e: e.at)
    return SettlementTimelineOut(events=events, delivery_notes=[dn.serial for dn in notes])


@settlements_router.get("/{settlement_id}/invoice-pdf")
async def settlement_invoice_pdf(
    settlement_id: str,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_perm("settlements")),
):
    """A kiállított számla/díjbekérő SZÁMLAKÉPE (a számlázó szolgáltatótól)."""
    from app.services.wfm.invoicing import download_invoice_pdf

    s = await _get_settlement_or_404(db, settlement_id)
    if not s.invoiced or not s.billingo_document_id:
        raise HTTPException(status_code=404, detail={"code": "settlement.not_invoiced"})
    try:
        pdf = await download_invoice_pdf(db, s.billingo_document_id, s.invoicing_company)
    except ValueError:
        raise HTTPException(status_code=422, detail={"code": "settlement.invoice_pdf_unavailable"})
    except Exception:
        raise HTTPException(status_code=502, detail={"code": "settlement.invoice_failed"})
    return Response(
        content=pdf,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="szamla-{s.billingo_document_id}.pdf"'},
    )


class InvoiceStornoBody(BaseModel):
    reason: str = Field(min_length=3, max_length=512)


@settlements_router.post("/{settlement_id}/invoice-storno", response_model=SettlementOut)
async def settlement_invoice_storno(
    settlement_id: str,
    body: InvoiceStornoBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_role("admin")),
):
    """171. kör: a kiállított számla sztornózása a számlázóban, kötelező
    indokkal — CSAK admin (a user kérése: senki másnak ne legyen elérhető). Az elszámolás megmarad, újra kiszámlázható; a kintlévőség törlődik.
    A könyvelési feladást (CashBook) nem vonja vissza — azt kézzel kell rendezni."""
    from app.services.wfm.invoicing import cancel_invoice

    s = await _get_settlement_or_404(db, settlement_id)
    if not s.invoiced or not s.billingo_document_id:
        raise HTTPException(status_code=404, detail={"code": "settlement.not_invoiced"})
    partner = (
        await db.execute(select(Partner).where(Partner.id == s.partner_id))
    ).scalar_one_or_none()
    reason = body.reason.strip()
    try:
        recipients = _split_emails(s.invoice_emails or (partner.contact_email if partner else None))
        storno_id, storno_number = await cancel_invoice(
            db, s.billingo_document_id, reason, s.invoicing_company, recipients
        )
    except ValueError as exc:
        if str(exc) == "billingo_not_configured":
            raise HTTPException(status_code=422, detail={"code": "settings.billingo_not_configured"})
        logger.warning("storno failed for %s: %s", s.id, exc)
        raise HTTPException(status_code=502, detail={"code": "settlement.storno_failed", "message": str(exc)[:300]})
    except Exception as exc:  # noqa: BLE001 — a számlázó hibája a hívóhoz
        logger.warning("storno failed for %s", s.id, exc_info=True)
        msg = exc.message() if hasattr(exc, "message") and callable(exc.message) else str(exc)[:300]
        raise HTTPException(status_code=502, detail={"code": "settlement.storno_failed", "message": msg})

    s.storno_document_id = storno_id or None
    s.storno_document_number = storno_number
    s.storno_original_number = s.billingo_document_number
    s.storno_reason = reason
    s.storno_at = datetime.now(UTC)
    s.storno_by_name = actor.display_name
    s.invoiced = False
    s.billingo_status = "storno"
    s.payment_status = "none"
    s.paid_at = None
    s.due_date = None
    await record_audit(
        db, actor=actor, action="settlement.invoice_storno", entity_type="settlement",
        entity_id=str(s.id),
        detail={"reason": reason, "storno_number": storno_number, "original": s.storno_original_number,
                "partner": partner.name if partner else None, "cashbook": bool(s.cashbook_sent_at)},
        request=request,
    )
    await db.commit()
    return _settlement_out(s, partner.name if partner else None)


class InvoiceEmailBody(BaseModel):
    to: EmailStr | None = None  # None → a partner kapcsolattartói címe


@settlements_router.post("/{settlement_id}/invoice-email", response_model=SettlementOut)
async def settlement_invoice_email(
    settlement_id: str,
    body: InvoiceEmailBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_perm("settlements")),
):
    """A kiállított számla (újra)küldése emailben a számlázón keresztül."""
    from app.services.wfm.invoicing import send_invoice_email

    s = await _get_settlement_or_404(db, settlement_id)
    if not s.invoiced or not s.billingo_document_id:
        raise HTTPException(status_code=404, detail={"code": "settlement.not_invoiced"})
    partner = (
        await db.execute(select(Partner).where(Partner.id == s.partner_id))
    ).scalar_one_or_none()
    to = (str(body.to) if body.to else None) or s.invoice_emails or (partner.contact_email if partner else None)
    if not to:
        raise HTTPException(status_code=422, detail={"code": "settlement.no_email"})
    try:
        await send_invoice_email(db, s.billingo_document_id, _split_emails(to), s.invoicing_company)
    except ValueError:
        raise HTTPException(status_code=422, detail={"code": "settlement.invoice_pdf_unavailable"})
    except Exception:
        raise HTTPException(status_code=502, detail={"code": "settlement.invoice_failed"})
    await record_audit(
        db, actor=actor, action="settlement.invoice_email", entity_type="settlement",
        entity_id=str(s.id), detail={"to": to}, request=request,
    )
    await db.commit()
    return _settlement_out(s, partner.name if partner else None)


# ─── Bizonylat: PDF + aláírás + email ────────────────────────────────────────


def _budapest(dt: datetime | None) -> datetime | None:
    """UTC (vagy naiv-UTC) időbélyeg budapesti helyi időre — a bizonylaton a
    helyi idő szerepel."""
    from zoneinfo import ZoneInfo

    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(ZoneInfo("Europe/Budapest"))


def _receipt_no(s: Settlement) -> str:
    return f"ELSZ-{_budapest(s.created_at):%Y%m%d}-{str(s.id)[:8].upper()}"


async def _build_settlement_pdf(db: AsyncSession, s: Settlement, width_mm: int | None = None) -> tuple[bytes, str]:
    """A bizonylat PDF-je — (pdf_bytes, bizonylatszám)."""
    from app.models import WorksheetSettings
    from app.services.wfm.settlement_pdf import build_settlement_pdf, build_settlement_receipt_pdf

    partner = (
        await db.execute(select(Partner).where(Partner.id == s.partner_id))
    ).scalar_one_or_none()
    lines = (
        await db.execute(select(SettlementLine).where(SettlementLine.settlement_id == s.id))
    ).scalars().all()
    machines = (
        await db.execute(
            select(SettlementMachine)
            .where(SettlementMachine.settlement_id == s.id)
            .order_by(SettlementMachine.barcode)
        )
    ).scalars().all()

    branding = (
        await db.execute(select(WorksheetSettings).where(WorksheetSettings.id == 1))
    ).scalar_one_or_none()
    # A fejlécben AZ a cég szerepel, amelyik a partnerhez be van állítva
    # (xp / pc), nem mindig a globális arculaté; a logó marad (8b48f283).
    from app.services.wfm.billingo_service import COMPANIES as _COMPANIES

    _company = _COMPANIES.get(s.invoicing_company or "xp")
    _is_default = (s.invoicing_company or "xp") == "xp"
    settings = {
        "company_name": _company or (branding.company_name if branding is not None else None),
        "company_address": branding.company_address if (branding is not None and _is_default) else None,
        "footer_text": branding.footer_text if branding is not None else None,
        "accent_color": branding.accent_color if branding is not None else None,
        "logo_bytes": bytes(branding.logo_data) if (branding is not None and branding.logo_data) else None,
    }

    previous_at = await _previous_settlement_at(db, s)
    receipt_no = _receipt_no(s)
    if s.invoiced and s.billingo_document_id and not s.billingo_document_number:
        # régebbi elszámolás: a számlázói bizonylatszámot utólag kérjük le
        try:
            from app.services.wfm.billingo_service import fetch_document_number

            num = await fetch_document_number(
                db, s.billingo_document_id, s.invoicing_company or (partner.invoicing_company if partner else None)
            )
            if num:
                s.billingo_document_number = num
                await db.commit()
        except Exception:
            pass
    pdf = (build_settlement_receipt_pdf if width_mm else build_settlement_pdf)(
        {
            "receipt_no": receipt_no,
            "created_at": f"{_budapest(s.created_at):%Y-%m-%d %H:%M}",
            "previous_at": f"{_budapest(previous_at):%Y-%m-%d %H:%M}" if previous_at else None,
            "partner_name": partner.name if partner else "—",
            "partner_code": partner.partner_code if partner else None,
            "partner_address": partner.address if partner else None,
            "partner_tax_number": partner.tax_number if partner else None,
            "settled_by_name": s.settled_by_name,
            "payment_method": s.payment_method,
            "invoiced": s.invoiced,
            "billingo_document_id": s.billingo_document_id,
            "billingo_document_number": s.billingo_document_number,
            "rounding_adjust": s.rounding_adjust,
            "note": s.note,
            # 7bee598e: kedvezményes (készpénzes) elszámoláson a tételek bruttón
            # jelennek meg — a kávé ÁFA nélkül megy, a nem-kávé a saját ÁFA-jával,
            # így a sor és a fizetendő egyezik
            "no_vat": bool(s.no_vat),
            "lines": [
                {
                    "product_name": line.product_name,
                    "previous_qty": line.previous_qty,
                    "physical_qty": line.physical_qty,
                    "consumed_qty": line.consumed_qty,
                    "portions": line.portions,
                    "price_per_portion": line.price_per_portion,
                    "vat_percent": line.vat_percent,
                    "price_gross": round(line.price_per_portion * (1 + line.vat_percent / 100), 2),
                    "amount_net": line.amount_net,
                    "amount_gross": _money(line.amount_net * (1 + line.vat_percent / 100)),
                }
                for line in lines
            ],
            "machines": [
                {
                    "barcode": m.barcode,
                    "asset_name": m.asset_name,
                    "prev_counter": m.prev_counter,
                    "new_counter": m.new_counter,
                    "service_portions": m.service_portions,
                    "discount_pct": m.discount_pct,
                    "portions_billed": m.portions_billed,
                    "amount_net": m.amount_net,
                    "counters_detail": m.counters_detail,
                }
                for m in machines
            ],
            "total_net": s.total_net,
            "total_gross": s.total_gross,
            "debt_before": s.debt_before,
            "paid_amount": s.paid_amount,
            "partner_signature": s.partner_signature,
            "signer_name": s.signer_name,
            "generated_at": datetime.now(UTC).strftime("%Y-%m-%d %H:%M"),
        },
        settings,
        **({"width_mm": width_mm} if width_mm else {}),
    )
    return pdf, receipt_no


@settlements_router.get("/{settlement_id}/pdf")
async def settlement_pdf(
    settlement_id: str,
    request: Request,
    format: str = Query(default="a4", pattern="^(a4|50|80)$"),  # 50/80 mm-es nyugtanyomtató (11e969d6)
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_perm("settlements")),
):
    s = await _get_settlement_or_404(db, settlement_id)
    pdf, receipt_no = await _build_settlement_pdf(db, s, width_mm=int(format) if format != "a4" else None)
    if format != "a4":
        receipt_no = f"{receipt_no}-{format}mm"
    await record_audit(
        db, actor=actor, action="settlement.pdf", entity_type="settlement",
        entity_id=str(s.id), request=request,
    )
    await db.commit()
    return Response(
        content=pdf,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{receipt_no}.pdf"'},
    )


class SignatureBody(BaseModel):
    signature: str = Field(min_length=30, max_length=500_000)
    # Az aláíróhoz KÖTELEZŐEN begépelt név — így biztos, ki írta alá.
    signer_name: str = Field(min_length=2, max_length=256)
    # Opcionális e-mail-gyűjtés aláíráskor: csak akkor mentjük a partnerre,
    # ha még nincs e-mail címe (kézi értéket nem írunk felül).
    partner_email: EmailStr | None = None


@settlements_router.post("/{settlement_id}/signature", response_model=SettlementOut)
async def sign_settlement(
    settlement_id: str,
    body: SignatureBody,
    request: Request,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_perm("settlements")),
):
    """A partner képernyős aláírásának rögzítése a bizonylathoz. Ha az
    Értesítéseknél be van kapcsolva, a bizonylat automatikusan kimegy
    e-mailben a partnernek aláírás után."""
    if not body.signature.startswith("data:image/png;base64,"):
        raise HTTPException(status_code=422, detail={"code": "settlement.bad_signature"})
    s = await _get_settlement_or_404(db, settlement_id)
    s.partner_signature = body.signature
    s.signer_name = body.signer_name.strip()
    partner = (
        await db.execute(select(Partner).where(Partner.id == s.partner_id))
    ).scalar_one_or_none()
    if body.partner_email and partner is not None and not partner.contact_email:
        partner.contact_email = str(body.partner_email)
        await record_audit(
            db, actor=actor, action="partner.email_collected", entity_type="partner",
            entity_id=str(partner.id), request=request,
        )
    await record_audit(
        db, actor=actor, action="settlement.sign", entity_type="settlement",
        entity_id=str(s.id), request=request,
    )
    await db.commit()

    # Automatikus bizonylat-küldés (best-effort, háttérben)
    from app.services.wfm.notifier import get_or_create_settings as _notif

    notif = await _notif(db)
    await db.commit()
    partner_email = s.invoice_emails or (partner.contact_email if partner else None)
    if notif.auto_receipt and partner_email:
        background_tasks.add_task(_auto_send_receipt, str(s.id), partner_email)

    from app.services.wfm.automation import fire_event

    fire_event("settlement.signed", {
        "_partner_id": partner.id if partner else None,
        "_settlement_id": str(s.id),
        "partner_nev": partner.name if partner else "",
        "partner_kod": partner.partner_code if partner else "",
        "partner_email": partner_email,
        "vegosszeg_brutto": s.total_gross,
        "elszamolo": s.settled_by_name,
    })
    return _settlement_out(s, partner.name if partner else None)


async def _auto_send_receipt(settlement_id: str, to: str) -> None:
    """Háttérfeladat: bizonylat-PDF küldése aláírás után (saját session)."""
    from app.db import get_session_factory
    from app.services.wfm.email_service import load_smtp_config, send_email

    try:
        async with get_session_factory()() as db:
            s = (
                await db.execute(
                    select(Settlement).where(Settlement.id == uuid.UUID(settlement_id))
                )
            ).scalar_one_or_none()
            if s is None:
                return
            smtp = await load_smtp_config(db)
            if smtp is None:
                return
            pdf, receipt_no = await _build_settlement_pdf(db, s)
            ok = await send_email(
                smtp, to,
                f"Elszámolási bizonylat — {receipt_no}",
                (
                    f"Tisztelt Partnerünk!\n\nMellékelve küldjük a(z) {receipt_no} számú "
                    f"elszámolási bizonylatot.\n\nÜdvözlettel:\n{s.settled_by_name}"
                ),
                attachments=[(f"{receipt_no}.pdf", pdf, "application", "pdf")],
            )
            if ok:
                s.receipt_sent_at = datetime.now(UTC)
                await db.commit()
    except Exception:  # noqa: BLE001 — háttérfeladat, nem dobhat a kérésre
        import logging

        logging.getLogger(__name__).warning("auto receipt send failed", exc_info=True)


class ReceiptEmailBody(BaseModel):
    to: EmailStr | None = None  # None → a partner kapcsolattartói email-címe


@settlements_router.post("/{settlement_id}/receipt-email", response_model=SettlementOut)
async def email_settlement_receipt(
    settlement_id: str,
    body: ReceiptEmailBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_perm("settlements")),
):
    """A bizonylat PDF elküldése emailben a partnernek (vagy megadott címre)."""
    from app.services.wfm.email_service import load_smtp_config, send_email

    s = await _get_settlement_or_404(db, settlement_id)
    partner = (
        await db.execute(select(Partner).where(Partner.id == s.partner_id))
    ).scalar_one_or_none()
    to = body.to or (partner.contact_email if partner else None)
    if not to:
        raise HTTPException(status_code=422, detail={"code": "settlement.no_email"})

    smtp = await load_smtp_config(db)
    if smtp is None:
        raise HTTPException(status_code=422, detail={"code": "settings.email_not_configured"})

    pdf, receipt_no = await _build_settlement_pdf(db, s)
    ok = await send_email(
        smtp,
        to,
        f"Elszámolási bizonylat — {receipt_no}",
        (
            f"Tisztelt Partnerünk!\n\nMellékelve küldjük a(z) {receipt_no} számú "
            f"elszámolási bizonylatot.\n\nÜdvözlettel:\n{s.settled_by_name}"
        ),
        attachments=[(f"{receipt_no}.pdf", pdf, "application", "pdf")],
    )
    if not ok:
        raise HTTPException(status_code=502, detail={"code": "settings.email_send_failed"})

    s.receipt_sent_at = datetime.now(UTC)
    await record_audit(
        db, actor=actor, action="settlement.receipt_email", entity_type="settlement",
        entity_id=str(s.id), detail={"to": to}, request=request,
    )
    await db.commit()
    return _settlement_out(s, partner.name if partner else None)
