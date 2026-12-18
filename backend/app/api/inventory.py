"""Készlet-nyilvántartás: partnerek + eszközök (gépek) egyedi vonalkóddal.

Eszköz életciklus: raktáron (in_stock) → kihelyezve partnerhez (deployed) →
visszavéve (in_stock). Minden mozgás az asset_movements táblába kerül
(kihelyezési előzmény + audit). A vonalkód egyedi, scannerrel kereshető.
"""

from __future__ import annotations

import re
import uuid
from datetime import UTC, date, datetime

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import delete as sa_delete, func, or_, select, update as sa_update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import record_audit, require_any_perm, require_perm
from app.db import get_db
from app.models import (
    Asset,
    AssetMovement,
    Partner,
    PartnerPrice,
    PartnerStock,
    Product,
    Settlement,
    StockMovement,
    User,
)

router = APIRouter()  # /api/partners
assets_router = APIRouter()  # /api/assets

from app.api.asset_protocols import ProtocolFields, create_protocol, send_protocol_email  # noqa: E402

ASSET_STATUSES = ("in_stock", "deployed", "maintenance", "retired")


# ─── Partnerek ───────────────────────────────────────────────────────────────


PARTNER_TYPES = ("customer", "supplier", "both")
# Saját számlázó cégeink (a partner szerződött cége): xp | pc
INVOICING_COMPANIES = ("xp", "pc")


def compose_address(
    zip_: str | None, city: str | None, street: str | None, number: str | None
) -> str | None:
    """Strukturált részek → egysoros cím ('1051 Budapest, Fő utca 1.')."""
    left = " ".join(x.strip() for x in (zip_, city) if x and x.strip())
    right = " ".join(x.strip() for x in (street, number) if x and x.strip())
    if left and right:
        return f"{left}, {right}"
    return left or right or None


class PartnerBody(BaseModel):
    name: str = Field(min_length=1, max_length=256)
    company_name: str | None = Field(default=None, max_length=256)
    invoicing_company: str | None = None  # xp | pc | None
    partner_type: str = Field(default="customer")
    tax_number: str | None = Field(default=None, max_length=32)
    eu_tax_number: str | None = Field(default=None, max_length=32)
    group_tax_number: str | None = Field(default=None, max_length=32)  # 203. kör: csoportazonosító
    reg_number: str | None = Field(default=None, max_length=64)
    contact_name: str | None = Field(default=None, max_length=256)
    # Több cím vesszővel/pontosvesszővel — minden számla/értesítés mindre megy.
    contact_email: str | None = Field(default=None, max_length=1000)
    contact_phone: str | None = Field(default=None, max_length=32)

    @field_validator("contact_email")
    @classmethod
    def _check_emails(cls, v: str | None) -> str | None:
        if v is None or not v.strip():
            return None
        from app.services.wfm.email_service import split_addresses

        parts = split_addresses(v)
        for p in parts:
            if "@" not in p or " " in p or len(p) > 320:
                raise ValueError("partner.bad_email")
        return ", ".join(parts)
    website: str | None = Field(default=None, max_length=256)
    address: str | None = Field(default=None, max_length=512)
    billing_address: str | None = Field(default=None, max_length=512)
    address_zip: str | None = Field(default=None, max_length=16)
    address_city: str | None = Field(default=None, max_length=128)
    address_street: str | None = Field(default=None, max_length=256)
    address_number: str | None = Field(default=None, max_length=32)
    billing_zip: str | None = Field(default=None, max_length=16)
    billing_city: str | None = Field(default=None, max_length=128)
    billing_street: str | None = Field(default=None, max_length=256)
    billing_number: str | None = Field(default=None, max_length=32)
    bank_account: str | None = Field(default=None, max_length=64)
    payment_terms_days: int | None = Field(default=None, ge=0, le=365)
    # Felelős képviselő (üzletkötő) — az ő dolga a partner igényeinek
    # kezelése; az automatizálások "képviselő" címzettje hozzá irányít.
    agent_user_id: str | None = None
    # A szerződéses feltételek KÜLÖN entitásban élnek (/contracts) — a
    # partner-űrlap nem írja őket; a partneren lévő contract_* mezők a
    # mindenkor aktív szerződés tükrei.
    notes: str | None = None
    is_active: bool = True

    @field_validator("partner_type")
    @classmethod
    def _check_type(cls, v: str) -> str:
        if v not in PARTNER_TYPES:
            raise ValueError("partner.bad_type")
        return v

    @field_validator("invoicing_company")
    @classmethod
    def _check_company(cls, v: str | None) -> str | None:
        if v in (None, ""):
            return None
        if v not in INVOICING_COMPANIES:
            raise ValueError("partner.bad_company")
        return v

    def resolved(self) -> dict:
        """Mezők úgy, hogy az egysoros címek a strukturált részekből álljanak
        össze, ha azok (bármelyike) ki van töltve."""
        data = self.model_dump()
        composed = compose_address(
            self.address_zip, self.address_city, self.address_street, self.address_number
        )
        if composed:
            data["address"] = composed
        composed_billing = compose_address(
            self.billing_zip, self.billing_city, self.billing_street, self.billing_number
        )
        if composed_billing:
            data["billing_address"] = composed_billing
        if self.agent_user_id:
            try:
                data["agent_user_id"] = uuid.UUID(self.agent_user_id)
            except ValueError:
                raise HTTPException(status_code=404, detail={"code": "user.not_found"})
        else:
            data["agent_user_id"] = None
        return data


class PartnerOut(BaseModel):
    id: str
    partner_code: str | None
    name: str
    company_name: str | None
    invoicing_company: str | None
    partner_type: str
    tax_number: str | None
    eu_tax_number: str | None
    group_tax_number: str | None = None
    reg_number: str | None
    contact_name: str | None
    contact_email: str | None
    contact_phone: str | None
    website: str | None
    address: str | None
    billing_address: str | None
    address_zip: str | None
    address_city: str | None
    address_street: str | None
    address_number: str | None
    billing_zip: str | None
    billing_city: str | None
    billing_street: str | None
    billing_number: str | None
    bank_account: str | None
    payment_terms_days: int | None
    contract_min_portions: int | None
    contract_below_min_price: float | None
    contract_min_kg: float | None
    contract_below_min_price_kg: float | None
    contract_no_min_until: date | None
    contract_rent_if_below_min: bool
    agent_user_id: str | None = None
    notes: str | None
    is_active: bool
    asset_count: int = 0
    # Kihelyezett TÁRGYI ESZKÖZ gépeink száma — 0 = ügyfél (csak vásárol /
    # javíttat), >0 = elszámolós partner. A megkülönböztetés ebből származik.
    # FIZIKAI gépek (0e8c6908): az Xpresso-importban számlálónként képzett
    # -A/-B… utótagos sorok egy gépnek számítanak.
    placed_machine_count: int = 0
    # Számláló-sorok száma (érdekesség / elszámolási nézet — a régi "gépszám")
    counter_count: int = 0


_COUNTER_SUFFIX_RE = re.compile(r"-[A-Za-z]$")


def machine_base_barcode(barcode: str | None) -> str:
    """Fizikai gép kulcsa: a számlálónként képzett -A/-B/… utótag nélküli
    vonalkód (0e8c6908) — az elszámolás soronként továbbra is külön kezeli."""
    return _COUNTER_SUFFIX_RE.sub("", (barcode or "").strip())


def physical_machine_counts(rows) -> tuple[dict, dict]:
    """(partner_id → fizikai gépek száma, partner_id → számláló-sorok száma)
    a (partner_id, barcode) sorokból."""
    phys: dict = {}
    counters: dict = {}
    seen: set = set()
    for pid, bc in rows:
        counters[pid] = counters.get(pid, 0) + 1
        key = (pid, machine_base_barcode(bc))
        if key not in seen:
            seen.add(key)
            phys[pid] = phys.get(pid, 0) + 1
    return phys, counters


def _partner_out(
    p: Partner, asset_count: int = 0, placed_machine_count: int = 0,
    counter_count: int = 0,
) -> PartnerOut:
    return PartnerOut(
        id=str(p.id),
        partner_code=p.partner_code,
        name=p.name,
        company_name=p.company_name,
        invoicing_company=p.invoicing_company,
        partner_type=p.partner_type,
        tax_number=p.tax_number,
        eu_tax_number=p.eu_tax_number,
        group_tax_number=p.group_tax_number,
        reg_number=p.reg_number,
        contact_name=p.contact_name,
        contact_email=p.contact_email,
        contact_phone=p.contact_phone,
        website=p.website,
        address=p.address,
        billing_address=p.billing_address,
        address_zip=p.address_zip,
        address_city=p.address_city,
        address_street=p.address_street,
        address_number=p.address_number,
        billing_zip=p.billing_zip,
        billing_city=p.billing_city,
        billing_street=p.billing_street,
        billing_number=p.billing_number,
        bank_account=p.bank_account,
        payment_terms_days=p.payment_terms_days,
        contract_min_portions=p.contract_min_portions,
        contract_below_min_price=p.contract_below_min_price,
        contract_min_kg=p.contract_min_kg,
        contract_below_min_price_kg=p.contract_below_min_price_kg,
        contract_no_min_until=p.contract_no_min_until,
        contract_rent_if_below_min=p.contract_rent_if_below_min,
        agent_user_id=str(p.agent_user_id) if p.agent_user_id else None,
        notes=p.notes,
        is_active=p.is_active,
        asset_count=asset_count,
        placed_machine_count=placed_machine_count,
        counter_count=counter_count,
    )


async def _get_partner_or_404(db: AsyncSession, partner_id: str) -> Partner:
    try:
        pid = uuid.UUID(partner_id)
    except ValueError:
        raise HTTPException(status_code=404, detail={"code": "partner.not_found"})
    p = (await db.execute(select(Partner).where(Partner.id == pid))).scalar_one_or_none()
    if p is None:
        raise HTTPException(status_code=404, detail={"code": "partner.not_found"})
    return p


class PartnerOverviewOut(BaseModel):
    partner: PartnerOut
    debt: float
    contracts: list[dict]
    machines: list[dict]
    stock: list[dict]
    recent_settlements: list[dict]
    open_deliveries: int
    open_deliveries_net: float
    open_tickets: int
    # Javítás-előzmények: a partner gépeihez / nevéhez tartozó munkalapok
    # (az ügyfél-adatlapon a korábbi szervizmunkák is látszanak — 077af934).
    repairs: list[dict] = []
    # 127. kör: partner-egészség (None = nem elszámolós partner)
    health: dict | None = None


@router.get("/{partner_id}/overview", response_model=PartnerOverviewOut)
async def partner_overview(
    partner_id: str,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_perm("partners")),
):
    """Minden a partnerről egy nézetben — a listákból kattintva nyíló
    partner-adatlap adatai: törzsadatok, szerződések, kihelyezett gépek,
    készlet, tartozás, utolsó elszámolások, nyitott szállítólevelek."""
    from sqlalchemy import func as sa_func

    from app.api.consignment import _partner_debt
    from app.api.contracts import _out as contract_out
    from app.models import (
        Asset,
        DeliveryNote,
        DeliveryNoteLine,
        PartnerContract,
        PartnerStock,
        Product,
        ServiceTicket,
        Settlement,
    )

    p = await _get_partner_or_404(db, partner_id)

    assets = (
        await db.execute(
            select(Asset)
            .where(Asset.partner_id == p.id, Asset.status == "deployed")
            .order_by(Asset.barcode)
        )
    ).scalars().all()
    stock_rows = (
        await db.execute(
            select(PartnerStock, Product)
            .join(Product, Product.id == PartnerStock.product_id)
            .where(PartnerStock.partner_id == p.id)
            .order_by(Product.name)
        )
    ).all()
    contracts = (
        await db.execute(
            select(PartnerContract)
            .where(PartnerContract.partner_id == p.id)
            .order_by(PartnerContract.valid_from.desc())
        )
    ).scalars().all()
    settlements = (
        await db.execute(
            select(Settlement)
            .where(Settlement.partner_id == p.id)
            .order_by(Settlement.created_at.desc())
            .limit(5)
        )
    ).scalars().all()
    open_notes = (
        await db.execute(
            select(DeliveryNote.id).where(
                DeliveryNote.partner_id == p.id, DeliveryNote.status == "open"
            )
        )
    ).scalars().all()
    open_net = 0.0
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
    open_tickets = (
        await db.execute(
            select(sa_func.count()).select_from(ServiceTicket).where(
                ServiceTicket.partner_id == p.id,
                ServiceTicket.status.in_(("open", "in_progress")),
            )
        )
    ).scalar_one()

    # Javítás-előzmények: munkalapok a partner BÁRMELY gépéhez (nem csak a
    # kihelyezettekhez) vagy a partner nevére rögzített ügyfélhez.
    from app.models import Task, Worksheet

    partner_asset_ids = (
        await db.execute(select(Asset.id).where(Asset.partner_id == p.id))
    ).scalars().all()
    ws_cond = Worksheet.client_name.ilike(p.name)
    if partner_asset_ids:
        ws_cond = ws_cond | Worksheet.asset_id.in_(partner_asset_ids)
    repair_rows = (
        await db.execute(
            select(Worksheet, Task)
            .join(Task, Task.id == Worksheet.task_id)
            .where(ws_cond)
            .order_by(Worksheet.created_at.desc())
            .limit(15)
        )
    ).all()
    repairs = [
        {
            "task_id": str(task.id),
            "serial": ws.serial,
            "title": task.title,
            "status": task.status,
            "external": ws.external_service,
            "created_at": (ws.created_at or task.created_at).isoformat(),
            "picked_up": ws.picked_up_at is not None,
            "handed_over": ws.handed_over_at is not None,
        }
        for ws, task in repair_rows
    ]

    from app.services.wfm.partner_health import compute_partner_health

    _health = (await compute_partner_health(db)).get(p.id)
    return PartnerOverviewOut(
        health=_health.as_dict() if _health else None,
        repairs=repairs,
        partner=_partner_out(p, asset_count=len(assets)),
        debt=await _partner_debt(db, p.id),
        contracts=[contract_out(c).model_dump(mode="json") for c in contracts],
        machines=[
            {"id": str(a.id), "barcode": a.barcode, "name": a.name,
             "counter": a.counter, "customer_owned": a.customer_owned,
             "rented": a.rented}
            for a in assets
        ],
        stock=[
            {"product_name": prod.name, "quantity": round(s.quantity, 2), "unit": prod.unit}
            for s, prod in stock_rows
        ],
        recent_settlements=[
            {"id": str(s.id), "created_at": s.created_at.isoformat(),
             "total_gross": s.total_gross, "paid_amount": s.paid_amount,
             "invoiced": s.invoiced, "payment_method": s.payment_method}
            for s in settlements
        ],
        open_deliveries=len(open_notes),
        open_deliveries_net=round(open_net, 2),
        open_tickets=open_tickets,
    )


@router.get("", response_model=list[PartnerOut])
async def list_partners(
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_perm("partners")),
):
    partners = (
        (await db.execute(select(Partner).order_by(Partner.name))).scalars().all()
    )
    counts = dict(
        (
            await db.execute(
                select(Asset.partner_id, func.count())
                .where(Asset.partner_id.is_not(None))
                .group_by(Asset.partner_id)
            )
        ).all()
    )
    # Kihelyezett TÁRGYI ESZKÖZ gépek partnerenként — ebből tudja a felület,
    # hogy ki elszámolós partner és ki csak ügyfél. FIZIKAI gépet számolunk
    # (0e8c6908), a számláló-sorok száma külön mezőben megy.
    placed_rows = (
        await db.execute(
            select(Asset.partner_id, Asset.barcode)
            .where(
                Asset.partner_id.is_not(None),
                Asset.tangible.is_(True),
                Asset.customer_owned.is_(False),
            )
        )
    ).all()
    placed, counter_rows = physical_machine_counts(placed_rows)
    return [
        _partner_out(
            p, int(counts.get(p.id, 0)), int(placed.get(p.id, 0)),
            int(counter_rows.get(p.id, 0)),
        )
        for p in partners
    ]


@router.get("/health")
async def partners_health(
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_perm("partners")),
):
    """Partner-egészség pontszám (127. kör): 0–100 és szint (good/watch/risk)
    minden aktív, elszámolós partnerre, az okokkal — a lista-chipnek és a
    térképnek. Csak számol, nem tárol."""
    from app.services.wfm.partner_health import compute_partner_health

    rows = await compute_partner_health(db)
    out = [h.as_dict() for h in rows.values()]
    out.sort(key=lambda r: r["score"])
    return out


@router.get("/tax-lookup")
async def tax_lookup(
    tax_number: str = Query(min_length=8, max_length=32),
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_perm("partners")),
):
    """Cégadat-lekérés adószám alapján. Először a Billingó NAV-alapú
    ellenőrzése (az EU-s adószámmal nem rendelkező magyar vállalkozásokat is
    ismeri), tartalékként az EU VIES. Cégjegyzékszám/e-mail nincs ingyenes
    közhiteles forrásban."""
    import re as _re

    import httpx

    digits = _re.sub(r"\D", "", tax_number)
    if len(digits) < 8:
        raise HTTPException(status_code=422, detail={"code": "partner.bad_tax_number"})
    vat = digits[:8]

    # 1) Billingó (NAV) — EU-s adószám nélküli magyar cégeket is megtalálja.
    from app.services.wfm.billingo_service import check_tax_number

    billingo = await check_tax_number(db, tax_number.strip())
    if billingo is not None:
        raw_addr = (billingo.get("address") or "").replace("\n", " ").strip() or None
        zip_code = city = street = None
        if raw_addr:
            m = _re.match(r"^(\d{4})\s+(\S+)\s+(.+)$", raw_addr)
            if m:
                zip_code, city, street = m.group(1), m.group(2), m.group(3)
        return {
            "found": True,
            "company_name": billingo["name"],
            "address": raw_addr,
            "address_zip": zip_code,
            "address_city": city,
            "address_street": street,
            "source": "billingo",
        }

    # 2) VIES tartalék (EU-s adószámot igényel)
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            res = await client.get(
                f"https://ec.europa.eu/taxation_customs/vies/rest-api/ms/HU/vat/{vat}"
            )
            res.raise_for_status()
            data = res.json()
    except httpx.HTTPError:
        raise HTTPException(status_code=502, detail={"code": "partner.lookup_failed"})
    if not data.get("isValid"):
        return {"found": False}

    suffixes = {"kft": "Kft.", "kft.": "Kft.", "bt": "Bt.", "bt.": "Bt.",
                "zrt": "Zrt.", "zrt.": "Zrt.", "nyrt": "Nyrt.", "nyrt.": "Nyrt.",
                "kkt": "Kkt.", "kkt.": "Kkt."}
    lower_words = {"és", "a", "az"}

    def _pretty(raw: str) -> str:
        words = raw.strip().split()
        out = []
        for i, w in enumerate(words):
            lw = w.lower()
            if lw in suffixes:
                out.append(suffixes[lw])
            elif lw in lower_words and i > 0:
                out.append(lw)
            else:
                out.append(lw.capitalize())
        return " ".join(out)

    name = _pretty(data.get("name") or "") or None
    raw_address = (data.get("address") or "").replace("\n", " ").strip() or None
    # Cím best-effort bontása: "FŐ UTCA 1. 1011 BUDAPEST" → irsz + város + utca
    zip_code = city = street = None
    if raw_address:
        m = _re.search(r"\b(\d{4})\b\s+(.+)$", raw_address)
        if m:
            zip_code = m.group(1)
            city = m.group(2).strip().title() or None
            street = raw_address[: m.start()].strip(" ,") or None
        else:
            street = raw_address
    return {
        "found": True,
        "company_name": name,
        "address": raw_address,
        "address_zip": zip_code,
        "address_city": city,
        "address_street": street,
    }


@router.post("", response_model=PartnerOut, status_code=201)
async def create_partner(
    body: PartnerBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_perm("partners")),
):
    from app.services.wfm.codes import generate_partner_code

    data = body.resolved()
    # 208. kör (cf60ee6a): ugyanaz az ügyfél kétszer — ha azonos névvel ÉS azonos
    # telefonnal / e-maillel már van aktív partner, azt adjuk vissza (az átvételi
    # űrlap újrapróbálása vagy dupla érintés ne duplázzon kartont).
    _name = (data.get("name") or "").strip().casefold()
    _phone = (data.get("contact_phone") or "").strip()
    _email = (data.get("contact_email") or "").strip().lower()
    if _name and (_phone or _email):
        from sqlalchemy import func as _f, or_ as _or

        _conds = []
        if _phone:
            _conds.append(Partner.contact_phone == _phone)
        if _email:
            _conds.append(_f.lower(Partner.contact_email) == _email)
        # a név-egyezést Pythonban nézzük: az SQLite lower() az ékezetes
        # nagybetűket (É, Ő) nem kisbetűsíti
        _cands = (
            await db.execute(
                select(Partner)
                .where(Partner.is_active.is_(True), _or(*_conds))
                .order_by(Partner.created_at.desc())
            )
        ).scalars().all()
        _dup = next((c for c in _cands if (c.name or "").strip().casefold() == _name), None)
        if _dup is not None:
            return _partner_out(_dup)
    p = Partner(**data, partner_code=await generate_partner_code(db))
    db.add(p)
    await db.flush()
    await record_audit(
        db, actor=actor, action="partner.create", entity_type="partner",
        entity_id=str(p.id), request=request,
    )
    await db.commit()

    from app.services.wfm.geocode import schedule_geocode

    schedule_geocode(p.id)

    from app.services.wfm.automation import fire_event

    fire_event("partner.created", {
        "_partner_id": p.id,
        "partner_nev": p.name,
        "partner_kod": p.partner_code,
        "varos": p.address_city or "",
        "ceg": p.invoicing_company or "",
    })
    return _partner_out(p)


@router.patch("/{partner_id}", response_model=PartnerOut)
async def update_partner(
    partner_id: str,
    body: PartnerBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_perm("partners")),
):
    p = await _get_partner_or_404(db, partner_id)
    old_address = (p.address, p.address_zip, p.address_city, p.address_street, p.address_number)
    for key, value in body.resolved().items():
        setattr(p, key, value)
    address_changed = old_address != (
        p.address, p.address_zip, p.address_city, p.address_street, p.address_number
    )
    await record_audit(
        db, actor=actor, action="partner.update", entity_type="partner",
        entity_id=str(p.id), request=request,
    )
    await db.commit()
    if address_changed or (p.lat is None and p.address):
        from app.services.wfm.geocode import schedule_geocode

        schedule_geocode(p.id)
    return _partner_out(p)


class BulkDeleteBody(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=1000)


def _parse_uuid_list(ids: list[str]) -> list[uuid.UUID]:
    out = []
    for raw in ids:
        try:
            out.append(uuid.UUID(raw))
        except ValueError:
            continue  # érvénytelen id → egyszerűen kihagyjuk
    return out


@router.post("/bulk-delete")
async def bulk_delete_partners(
    body: BulkDeleteBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_perm("delete")),
):
    """Partnerek (tömeges) törlése. Védőkorlátok: elszámolással rendelkező vagy
    kihelyezett géppel rendelkező partner nem törölhető (blocked listában
    jelezzük, a többi törlődik)."""
    ids = _parse_uuid_list(body.ids)
    deleted = 0
    blocked: list[dict] = []
    for pid in ids:
        partner = (
            await db.execute(select(Partner).where(Partner.id == pid))
        ).scalar_one_or_none()
        if partner is None:
            continue
        has_settlement = (
            await db.execute(select(Settlement.id).where(Settlement.partner_id == pid).limit(1))
        ).first()
        if has_settlement is not None:
            blocked.append({"id": str(pid), "name": partner.name, "code": "partner.has_settlements"})
            continue
        has_deployed = (
            await db.execute(
                select(Asset.id).where(Asset.partner_id == pid, Asset.status == "deployed").limit(1)
            )
        ).first()
        if has_deployed is not None:
            blocked.append({"id": str(pid), "name": partner.name, "code": "partner.has_assets"})
            continue
        # függő rekordok explicit takarítása (SQLite-on nincs FK-cascade garancia)
        await db.execute(sa_delete(PartnerStock).where(PartnerStock.partner_id == pid))
        await db.execute(sa_delete(StockMovement).where(StockMovement.partner_id == pid))
        await db.execute(sa_delete(PartnerPrice).where(PartnerPrice.partner_id == pid))
        await db.execute(
            sa_update(AssetMovement).where(AssetMovement.partner_id == pid).values(partner_id=None)
        )
        await db.execute(
            sa_update(Asset).where(Asset.partner_id == pid).values(partner_id=None)
        )
        await db.delete(partner)
        deleted += 1
    await record_audit(
        db, actor=actor, action="partner.bulk_delete", entity_type="partner",
        detail={"deleted": deleted, "blocked": len(blocked)}, request=request,
    )
    await db.commit()
    return {"deleted": deleted, "blocked": blocked}


# ─── Eszközök ────────────────────────────────────────────────────────────────


class AssetBody(BaseModel):
    barcode: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=256)  # Típus
    category: str | None = Field(default=None, max_length=128)
    model: str | None = Field(default=None, max_length=128)
    manufacturer: str | None = Field(default=None, max_length=128)
    article_number: str | None = Field(default=None, max_length=64)
    serial_number: str | None = Field(default=None, max_length=128)
    location_type: str | None = Field(default=None, max_length=64)  # figyelmen kívül — származtatott
    counter: int | None = Field(default=None, ge=0)
    # Számlálók száma: gyakorlatilag korlátlan (technikai plafon: 99).
    counter_count: int = Field(default=1, ge=1, le=99)
    counters: list[int] | None = Field(default=None, max_length=99)  # állások (több számlálós)
    # Szabadszavas számláló-nevek (None/üres elem = sorszám jelenik meg).
    counter_names: list[str | None] | None = Field(default=None, max_length=99)
    norm: float | None = Field(default=None, ge=0)
    # Számlálónkénti norma (g kávé/adag) több számlálós gépnél; 0 = nem használ kávét.
    norms: list[float] | None = Field(default=None, max_length=99)
    default_product_id: str | None = None  # melyik terméket (kávét) főzi
    # Szerződéses adagár számlálónként (nettó Ft/adag) — None elem: termékár.
    counter_prices: list[float | None] | None = Field(default=None, max_length=99)
    tangible: bool = False
    customer_owned: bool = False  # az ügyfél saját gépe
    rented: bool = False  # általunk bérelt gép — címkén nincs tulajdonos-felirat
    contract_min_portions: int | None = Field(default=None, ge=0, le=1_000_000)
    contract_below_min_price: float | None = Field(default=None, ge=0)
    rent_fee: float | None = Field(default=None, ge=0)
    maintenance_fee: float | None = Field(default=None, ge=0)
    notes: str | None = None


class AssetPatch(BaseModel):
    model_config = {"extra": "forbid"}
    barcode: str | None = Field(default=None, min_length=1, max_length=64)
    name: str | None = Field(default=None, min_length=1, max_length=256)
    category: str | None = None
    model: str | None = None
    manufacturer: str | None = None
    article_number: str | None = None
    serial_number: str | None = None
    location_type: str | None = None  # figyelmen kívül — származtatott
    counter: int | None = Field(default=None, ge=0)
    counter_count: int | None = Field(default=None, ge=1, le=99)
    counters: list[int] | None = Field(default=None, max_length=99)
    counter_names: list[str | None] | None = Field(default=None, max_length=99)
    norm: float | None = Field(default=None, ge=0)
    norms: list[float] | None = Field(default=None, max_length=99)
    default_product_id: str | None = None  # "" → törlés
    counter_prices: list[float | None] | None = Field(default=None, max_length=99)
    tangible: bool | None = None
    customer_owned: bool | None = None
    rented: bool | None = None
    contract_min_portions: int | None = Field(default=None, ge=0, le=1_000_000)
    contract_below_min_price: float | None = Field(default=None, ge=0)
    rent_fee: float | None = Field(default=None, ge=0)
    maintenance_fee: float | None = Field(default=None, ge=0)
    notes: str | None = None
    status: str | None = None  # csak in_stock|maintenance|retired (deploy külön)


class DeployBody(BaseModel):
    partner_id: str
    note: str | None = Field(default=None, max_length=512)
    # Telepítési cím — a gépek gyakran NEM a cég székhelyén üzemelnek.
    # Ha meg van adva, beüzemeléskor FELÜLÍRJA a partner címét (a számlázási
    # cím érintetlen), és a partner újra-geokódolódik az útvonaltervezéshez.
    site_zip: str | None = Field(default=None, max_length=16)
    site_city: str | None = Field(default=None, max_length=128)
    site_street: str | None = Field(default=None, max_length=256)
    site_number: str | None = Field(default=None, max_length=32)
    # 121. kör: jegyzőkönyv-adatok (helyszíni aláírás, számlálók, küldés)
    protocol: ProtocolFields | None = None


class ReturnBody(BaseModel):
    note: str | None = Field(default=None, max_length=512)
    protocol: ProtocolFields | None = None


class MovementOut(BaseModel):
    id: str
    action: str
    partner_id: str | None
    partner_name: str | None
    detail: str | None
    actor_name: str | None = None  # ki csinálta (230771e0)
    created_at: datetime


class AssetOut(BaseModel):
    id: str
    barcode: str
    name: str
    category: str | None
    model: str | None
    manufacturer: str | None
    article_number: str | None
    serial_number: str | None
    location_type: str | None
    counter: int | None
    counter_count: int = 1
    counters: list[int] | None = None
    counter_names: list[str | None] | None = None
    norm: float | None
    norms: list[float] | None = None
    default_product_id: str | None = None
    counter_prices: list[float | None] | None = None
    tangible: bool
    customer_owned: bool
    rented: bool = False
    contract_min_portions: int | None
    contract_below_min_price: float | None
    rent_fee: float | None
    maintenance_fee: float | None
    status: str
    partner_id: str | None
    partner_name: str | None
    deployed_at: datetime | None
    # 121. kör: a mozgáshoz készült jegyzőkönyv (deploy / return / swap válaszban)
    protocol_id: str | None = None
    protocol_serial: str | None = None
    protocol_emailed_to: str | None = None
    notes: str | None
    created_at: datetime
    movements: list[MovementOut] | None = None
    # 173. kör (5dfe9c67): szerviztörténet — átvételek és munkalapok (ki, mikor, mit)
    service_history: list[dict] | None = None
    # 207. kör: szervizen lévő gépnél a hozzá tartozó (legutóbbi) feladat/munkalap —
    # kinél van, melyik munkalapon, nyitott-e (a Gépek oldal linkeli)
    service_task: dict | None = None


def _derived_location(a: Asset) -> str:
    """A gép aktuális helye — nem kézzel töltött adat, a státuszból következik.
    Kód megy ki, a kliens i18n-nel fordítja (inv.loc_*)."""
    if a.status == "deployed":
        return "customer" if a.customer_owned else "partner"
    if a.status == "maintenance":
        return "service"
    if a.status == "retired":
        return "retired"
    return "warehouse"


async def _maybe_send_protocol(db, proto, fields) -> list[str]:
    """Jegyzőkönyv küldése a partnernek, ha a kérés kérte — best-effort."""
    if not (fields and fields.send_email):
        return []
    try:
        return await send_protocol_email(db, proto)
    except Exception:  # pragma: no cover — a küldés hibája nem akasztja a mozgást
        import logging

        logging.getLogger(__name__).warning("protocol e-mail failed", exc_info=True)
        return []


def _with_protocol(out: AssetOut, proto, sent: list[str]) -> AssetOut:
    out.protocol_id = str(proto.id)
    out.protocol_serial = proto.serial
    out.protocol_emailed_to = ", ".join(sent) if sent else None
    return out


async def _service_tasks(db: AsyncSession, assets: list[Asset]) -> dict:
    """207. kör: a szervizen (maintenance) lévő gépekhez a legutóbbi munkalapos feladat:
    {asset_id: {task_id, worksheet_serial, status, assignee, technician, external, created_at,
    completed_at}} — a Gépek oldal ebből mutatja, kinél van a gép és linkeli a feladatot."""
    from app.models import Employee, Task, Worksheet

    ids = [a.id for a in assets if a.status == "maintenance"]
    if not ids:
        return {}
    rows = (
        await db.execute(
            select(Worksheet, Task)
            .join(Task, Task.id == Worksheet.task_id)
            .where(Worksheet.asset_id.in_(ids))
            .order_by(Task.created_at.desc())
        )
    ).all()
    emp_ids = {t.employee_id for _w, t in rows if t.employee_id}
    emp_names: dict = {}
    if emp_ids:
        for e in (await db.execute(select(Employee).where(Employee.id.in_(emp_ids)))).scalars():
            emp_names[e.id] = f"{e.last_name} {e.first_name}".strip()
    out: dict = {}
    for w, t in rows:
        if w.asset_id in out:
            continue  # a legutóbbi (created_at desc) nyer
        out[w.asset_id] = {
            "task_id": str(t.id),
            "worksheet_serial": w.serial,
            "status": t.status,
            "assignee": emp_names.get(t.employee_id),
            "technician": t.technician_name,
            "external": bool(w.external_service),
            "created_at": t.created_at.isoformat() if t.created_at else None,
            "completed_at": t.completed_at.isoformat() if t.completed_at else None,
        }
    return out


def _asset_out(a: Asset, partner_name: str | None = None, service_task: dict | None = None) -> AssetOut:
    return AssetOut(
        service_task=service_task,
        id=str(a.id),
        barcode=a.barcode,
        name=a.name,
        category=a.category,
        model=a.model,
        manufacturer=a.manufacturer,
        article_number=a.article_number,
        serial_number=a.serial_number,
        location_type=_derived_location(a),
        counter=a.counter,
        counter_count=a.counter_count or 1,
        counters=a.counters,
        counter_names=a.counter_names,
        norm=a.norm,
        norms=a.norms,
        default_product_id=str(a.default_product_id) if a.default_product_id else None,
        counter_prices=a.counter_prices,
        tangible=a.tangible,
        customer_owned=a.customer_owned,
        rented=a.rented,
        contract_min_portions=a.contract_min_portions,
        contract_below_min_price=a.contract_below_min_price,
        rent_fee=a.rent_fee,
        maintenance_fee=a.maintenance_fee,
        status=a.status,
        partner_id=str(a.partner_id) if a.partner_id else None,
        partner_name=partner_name,
        deployed_at=a.deployed_at,
        notes=a.notes,
        created_at=a.created_at,
    )


async def _partner_names(db: AsyncSession, partner_ids: set) -> dict:
    ids = {pid for pid in partner_ids if pid}
    if not ids:
        return {}
    rows = (await db.execute(select(Partner.id, Partner.name).where(Partner.id.in_(ids)))).all()
    return {pid: name for pid, name in rows}


async def _parse_default_product(db: AsyncSession, raw: str | None) -> uuid.UUID | None:
    """A gép „ebből főz" termék-hivatkozásának ellenőrzése. Üres → None."""
    if not raw:
        return None
    try:
        pid = uuid.UUID(raw)
    except ValueError:
        raise HTTPException(status_code=404, detail={"code": "product.not_found"})
    exists = (await db.execute(select(Product.id).where(Product.id == pid))).first()
    if exists is None:
        raise HTTPException(status_code=404, detail={"code": "product.not_found"})
    return pid


async def _get_asset_or_404(db: AsyncSession, asset_id: str) -> Asset:
    try:
        aid = uuid.UUID(asset_id)
    except ValueError:
        raise HTTPException(status_code=404, detail={"code": "asset.not_found"})
    a = (await db.execute(select(Asset).where(Asset.id == aid))).scalar_one_or_none()
    if a is None:
        raise HTTPException(status_code=404, detail={"code": "asset.not_found"})
    return a


async def _next_barcode(db: AsyncSession) -> str:
    """Generált vonalkód: 11 jegyű számsor, előtag NÉLKÜL — a meglévő gépek
    is így vannak tárolva (Xpresso-örökség), a régi ESZ- kódok érvényesek
    maradnak, de újat nem generálunk belőlük."""
    import secrets as _secrets

    for _ in range(20):
        candidate = str(_secrets.randbelow(9 * 10**10) + 10**10)  # 11 jegy, nem 0-val kezdődik
        clash = (
            await db.execute(select(Asset.id).where(Asset.barcode == candidate))
        ).first()
        if clash is None:
            return candidate
    raise HTTPException(status_code=500, detail={"code": "asset.barcode_gen_failed"})


@assets_router.get("/generate-barcode")
async def generate_barcode(
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_perm("machines")),
):
    return {"barcode": await _next_barcode(db)}


@assets_router.get("", response_model=list[AssetOut])
async def list_assets(
    q: str | None = Query(default=None),
    status: str | None = Query(default=None),
    partner_id: str | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
    # A szervizes/átvételi szerepkörnek is kell a gép-választóhoz (gépek menü
    # nélkül).
    _: User = Depends(require_any_perm("machines", "service", "intake")),
):
    query = select(Asset).order_by(Asset.created_at.desc())
    if q:
        like = f"%{q.strip()}%"
        query = query.where(
            or_(Asset.barcode.ilike(like), Asset.name.ilike(like),
                Asset.serial_number.ilike(like), Asset.model.ilike(like),
                Asset.manufacturer.ilike(like), Asset.article_number.ilike(like))
        )
    if status:
        # 'customer' = az ügyfél saját gépei (bármilyen állapotban);
        # 'deployed' = csak a SAJÁT kihelyezett gépeink.
        if status == "customer":
            query = query.where(Asset.customer_owned.is_(True))
        elif status == "deployed":
            query = query.where(Asset.status == "deployed", Asset.customer_owned.is_(False))
        elif status in ASSET_STATUSES:
            query = query.where(Asset.status == status)
        else:
            raise HTTPException(status_code=422, detail={"code": "asset.bad_status"})
    if partner_id:
        try:
            query = query.where(Asset.partner_id == uuid.UUID(partner_id))
        except ValueError:
            raise HTTPException(status_code=422, detail={"code": "asset.bad_partner"})

    assets = list((await db.execute(query.limit(1000))).scalars())
    names = await _partner_names(db, {a.partner_id for a in assets})
    svc = await _service_tasks(db, assets)
    return [_asset_out(a, names.get(a.partner_id), svc.get(a.id)) for a in assets]


class TypeDefaultsOut(BaseModel):
    manufacturer: str | None
    article_number: str | None
    norm: float | None
    norms: list[float] | None
    counter_count: int
    counter_names: list[str | None] | None = None


@assets_router.get("/type-defaults", response_model=TypeDefaultsOut | None)
async def asset_type_defaults(
    name: str = Query(min_length=2, max_length=256),
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_perm("machines")),
):
    """Új gép felvételekor: ha van már ilyen nevű (típusú) gép, annak adatai
    előtölthetők (cikkszám, gyártó, norma, számláló-szám)."""
    a = (
        await db.execute(
            select(Asset)
            .where(func.lower(Asset.name) == name.strip().lower())
            .order_by(Asset.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if a is None:
        return None
    # Számláló-nevek: a legutóbbi NEM üres névsorú azonos típusú gépről
    # (54efbc9b) — a legfrissebb példányon gyakran még nincs kitöltve.
    counter_names = a.counter_names
    if not counter_names or not any(counter_names):
        named = (
            await db.execute(
                select(Asset.counter_names)
                .where(
                    func.lower(Asset.name) == name.strip().lower(),
                    Asset.counter_names.is_not(None),
                )
                .order_by(Asset.created_at.desc())
                .limit(5)
            )
        ).scalars().all()
        counter_names = next((n for n in named if n and any(n)), counter_names)
    return TypeDefaultsOut(
        manufacturer=a.manufacturer, article_number=a.article_number,
        norm=a.norm, norms=a.norms, counter_count=a.counter_count or 1,
        counter_names=counter_names,
    )


@assets_router.get("/type-options")
async def asset_type_options(
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_perm("machines")),
):
    """Új gép felvételéhez: a meglévő állomány gyártói és típusai (típusonként
    a legutóbbi cikkszámmal) — a gyártó/típus mező ezekből szűkíthető, de
    szabad szöveg is megadható."""
    rows = (
        await db.execute(
            select(Asset.name, Asset.manufacturer, Asset.article_number, Asset.created_at)
            .order_by(Asset.created_at.desc())
            .limit(2000)
        )
    ).all()
    seen_types: dict[str, dict] = {}
    manufacturers: list[str] = []
    for name, manufacturer, article_number, _created in rows:
        key = (name or "").strip()
        if key and key.lower() not in {k.lower() for k in seen_types}:
            seen_types[key] = {
                "name": key,
                "manufacturer": manufacturer,
                "article_number": article_number,
            }
        m = (manufacturer or "").strip()
        if m and m.lower() not in {x.lower() for x in manufacturers}:
            manufacturers.append(m)
    return {
        "types": sorted(seen_types.values(), key=lambda x: x["name"].lower()),
        "manufacturers": sorted(manufacturers, key=str.lower),
    }


@assets_router.post("/backfill-customer-owned")
async def backfill_customer_owned(
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_perm("machines")),
):
    """Egyszeri átjelölés az importált állományra: minden NEM tárgyi eszköz
    gép „az ügyfél gépe, csak javítjuk” jelölést kap — így a QR-címkéjükre
    nem kerül tulajdon-felirat. A már jelölt gépekhez nem nyúl; tévedés
    esetén a gép-szerkesztőben egyesével visszavehető a pipa."""
    rows = (
        await db.execute(
            select(Asset).where(
                Asset.tangible.is_(False), Asset.customer_owned.is_(False)
            )
        )
    ).scalars().all()
    for a in rows:
        a.customer_owned = True
    await record_audit(
        db, actor=actor, action="asset.backfill_customer_owned", entity_type="asset",
        detail={"updated": len(rows)}, request=request,
    )
    await db.commit()
    return {"updated": len(rows)}


@assets_router.get("/by-barcode/{barcode}", response_model=AssetOut)
async def asset_by_barcode(
    barcode: str,
    db: AsyncSession = Depends(get_db),
    # az átvétel-űrlap kamerás beolvasójának a szerviz-/átvétel-jog is elég
    _: User = Depends(require_any_perm("machines", "service", "intake")),
):
    """Gép keresése vonalkód VAGY QR-token alapján — a gépre ragasztott QR a
    támogatási URL-t kódolja, aminek az utolsó szakasza a qr_token."""
    code = barcode.strip()
    a = (
        await db.execute(select(Asset).where(Asset.barcode == code))
    ).scalar_one_or_none()
    if a is None and code:
        a = (
            await db.execute(select(Asset).where(Asset.qr_token == code))
        ).scalar_one_or_none()
    if a is None:
        raise HTTPException(status_code=404, detail={"code": "asset.barcode_not_found"})
    names = await _partner_names(db, {a.partner_id})
    return _asset_out(a, names.get(a.partner_id))


MAX_ASSET_PHOTOS = 10
_PHOTO_MIMES = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}


class AssetPhotosBody(BaseModel):
    photos: list[str] = Field(min_length=1, max_length=5)
    note: str | None = Field(default=None, max_length=256)


@assets_router.get("/photos/{photo_id}")
async def get_asset_photo(
    photo_id: str,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_perm("machines")),
):
    from fastapi import Response

    from app.models import AssetPhoto

    try:
        pid = uuid.UUID(photo_id)
    except ValueError:
        raise HTTPException(status_code=404, detail={"code": "asset.photo_not_found"})
    photo = (
        await db.execute(select(AssetPhoto).where(AssetPhoto.id == pid))
    ).scalar_one_or_none()
    if photo is None:
        raise HTTPException(status_code=404, detail={"code": "asset.photo_not_found"})
    return Response(content=photo.data, media_type=photo.mime)


@assets_router.delete("/photos/{photo_id}")
async def delete_asset_photo(
    photo_id: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_perm("machines")),
):
    from app.models import AssetPhoto

    try:
        pid = uuid.UUID(photo_id)
    except ValueError:
        raise HTTPException(status_code=404, detail={"code": "asset.photo_not_found"})
    photo = (
        await db.execute(select(AssetPhoto).where(AssetPhoto.id == pid))
    ).scalar_one_or_none()
    if photo is None:
        raise HTTPException(status_code=404, detail={"code": "asset.photo_not_found"})
    await db.delete(photo)
    await record_audit(
        db, actor=actor, action="asset.photo_delete", entity_type="asset",
        entity_id=str(photo.asset_id), request=request,
    )
    await db.commit()
    return {"ok": True}


@assets_router.get("/{asset_id}/photos")
async def list_asset_photos(
    asset_id: str,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_perm("machines")),
):
    from app.models import AssetPhoto

    a = await _get_asset_or_404(db, asset_id)
    rows = (
        await db.execute(
            select(AssetPhoto.id, AssetPhoto.filename, AssetPhoto.note, AssetPhoto.created_at)
            .where(AssetPhoto.asset_id == a.id)
            .order_by(AssetPhoto.created_at.desc())
        )
    ).all()
    return [
        {"id": str(pid), "filename": fn, "note": note, "created_at": created}
        for pid, fn, note, created in rows
    ]


@assets_router.post("/{asset_id}/photos", status_code=201)
async def upload_asset_photos(
    asset_id: str,
    body: AssetPhotosBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_perm("machines")),
):
    """Fotók a gépről (max 10/gép, 4MB/kép, PNG/JPEG/WebP data URL-ként)."""
    import base64

    from app.models import AssetPhoto

    a = await _get_asset_or_404(db, asset_id)
    existing = (
        await db.execute(
            select(func.count()).select_from(AssetPhoto).where(AssetPhoto.asset_id == a.id)
        )
    ).scalar_one()
    if existing + len(body.photos) > MAX_ASSET_PHOTOS:
        raise HTTPException(status_code=422, detail={"code": "asset.too_many_photos"})

    for i, data_url in enumerate(body.photos):
        try:
            header, b64 = data_url.split(",", 1)
            mime = header.split(";")[0].removeprefix("data:")
            ext = _PHOTO_MIMES[mime]
            raw = base64.b64decode(b64)
        except (ValueError, KeyError):
            raise HTTPException(status_code=422, detail={"code": "asset.bad_photo"})
        if len(raw) > 4 * 1024 * 1024:
            raise HTTPException(status_code=422, detail={"code": "asset.photo_too_large"})
        db.add(AssetPhoto(
            asset_id=a.id,
            filename=f"{a.barcode}-{datetime.now(UTC):%Y%m%d%H%M%S}-{i}.{ext}",
            mime=mime,
            data=raw,
            note=body.note,
            created_by=actor.id,
        ))
    await record_audit(
        db, actor=actor, action="asset.photo_upload", entity_type="asset",
        entity_id=a.barcode, detail={"count": len(body.photos)}, request=request,
    )
    await db.commit()
    return {"uploaded": len(body.photos)}


@assets_router.get("/{asset_id}", response_model=AssetOut)
async def get_asset(
    asset_id: str,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_perm("machines")),
):
    a = await _get_asset_or_404(db, asset_id)
    names = await _partner_names(db, {a.partner_id})
    out = _asset_out(a, names.get(a.partner_id))

    moves = (
        (
            await db.execute(
                select(AssetMovement)
                .where(AssetMovement.asset_id == a.id)
                .order_by(AssetMovement.created_at.desc())
            )
        )
        .scalars()
        .all()
    )
    move_names = await _partner_names(db, {m.partner_id for m in moves})
    # Ki csinálta a mozgást (230771e0) — a felelősség a történetben látszik.
    actor_ids = {m.actor_user_id for m in moves if m.actor_user_id}
    actor_names: dict = {}
    if actor_ids:
        for u in (
            await db.execute(select(User).where(User.id.in_(actor_ids)))
        ).scalars():
            actor_names[u.id] = u.display_name
    out.movements = [
        MovementOut(
            id=str(m.id),
            action=m.action,
            partner_id=str(m.partner_id) if m.partner_id else None,
            partner_name=move_names.get(m.partner_id),
            detail=m.detail,
            actor_name=actor_names.get(m.actor_user_id),
            created_at=m.created_at,
        )
        for m in moves
    ]
    out.service_history = await _service_history(db, a)
    return out


async def _service_history(db: AsyncSession, asset: Asset) -> list[dict]:
    """173. kör (x-presso 5dfe9c67): a gép szerviztörténete — átvételek (AT-…,
    ki vette át, számláló) és munkalapos feladatok (ML-/KSZ-sorszám, szerelő,
    elvégzett munka, állapot, átadás, számláló), időrendben visszafelé."""
    from app.models import Employee, MachineIntake, Task, Worksheet
    from app.services.wfm.counter_reading import reading_text

    items: list[dict] = []
    intakes = (
        await db.execute(select(MachineIntake).where(MachineIntake.asset_id == asset.id))
    ).scalars().all()
    for it in intakes:
        items.append({
            "kind": "intake", "at": it.received_at, "serial": it.serial,
            "title": "Átvétel az ügyféltől", "who": it.received_by_name,
            "detail": it.faults, "counter_text": reading_text(asset, it.counter, it.counters),
            "status": None, "task_id": None,
        })
    # a gép-kapcsolat a munkalapon van (Worksheet.asset_id)
    rows = (
        await db.execute(
            select(Task, Worksheet, Employee)
            .join(Worksheet, Worksheet.task_id == Task.id)
            .outerjoin(Employee, Employee.id == Task.employee_id)
            .where(Worksheet.asset_id == asset.id)
            .order_by(Task.created_at.desc())
            .limit(200)
        )
    ).all()
    for task, ws, emp in rows:
        who = (ws.technician_name if ws and ws.technician_name else None) or task.technician_name
        if not who and emp is not None:
            who = f"{emp.last_name} {emp.first_name}"
        detail = None
        if ws is not None:
            detail = (ws.solution_text or ws.work_description or ws.problem_text or "").strip() or None
            if ws.works:
                try:
                    names = [w.get("name") for w in ws.works if isinstance(w, dict) and w.get("name")]
                    if names:
                        detail = ((detail + " — ") if detail else "") + ", ".join(names)[:400]
                except Exception:  # pragma: no cover
                    pass
        items.append({
            "kind": "task", "at": task.created_at, "serial": ws.serial if ws else None,
            "title": task.title, "who": who, "detail": (detail or task.description or None),
            "counter_text": reading_text(asset, ws.handover_counter, ws.handover_counters) if ws else None,
            "status": task.status, "task_id": str(task.id),
            "completed_at": task.completed_at,
            "handed_over_at": ws.handed_over_at if ws else None,
            "external_service": bool(ws.external_service) if ws else False,
        })
    items.sort(key=lambda x: (x["at"] is None, x["at"]), reverse=True)
    for x in items:
        for k in ("at", "completed_at", "handed_over_at"):
            if x.get(k) is not None:
                x[k] = x[k].isoformat()
    return items


@assets_router.post("", response_model=AssetOut, status_code=201)
async def create_asset(
    body: AssetBody,
    request: Request,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_perm("machines")),
):
    barcode = body.barcode.strip()
    existing = (
        await db.execute(select(Asset.id).where(Asset.barcode == barcode))
    ).first()
    if existing is not None:
        raise HTTPException(status_code=409, detail={"code": "asset.barcode_taken"})
    # Vagy tárgyi eszköz, vagy az ügyfél saját gépe — a kettő együtt hibás.
    if body.rented and body.customer_owned:
        raise HTTPException(status_code=422, detail={"code": "asset.rented_xor_customer"})
    if body.tangible and body.customer_owned:
        raise HTTPException(status_code=422, detail={"code": "asset.tangible_xor_customer"})

    a = Asset(
        barcode=barcode,
        name=body.name.strip(),
        category=(body.category or "").strip() or None,
        model=(body.model or "").strip() or None,
        manufacturer=(body.manufacturer or "").strip() or None,
        article_number=(body.article_number or "").strip() or None,
        serial_number=(body.serial_number or "").strip() or None,
        # location_type nem kézzel töltött — a kimenetben a státuszból származik
        # Több számlálós gép: a `counter` mindig az állások összege
        counter=sum(body.counters) if body.counters else body.counter,
        counter_count=body.counter_count,
        counters=body.counters,
        counter_names=body.counter_names,
        norm=body.norm,
        norms=body.norms,
        default_product_id=await _parse_default_product(db, body.default_product_id),
        counter_prices=body.counter_prices,
        tangible=body.tangible,
        customer_owned=body.customer_owned,
        rented=body.rented,
        contract_min_portions=body.contract_min_portions,
        contract_below_min_price=body.contract_below_min_price,
        rent_fee=body.rent_fee,
        maintenance_fee=body.maintenance_fee,
        notes=body.notes,
        created_by=actor.id,
    )
    db.add(a)
    await db.flush()
    db.add(AssetMovement(asset_id=a.id, action="created", actor_user_id=actor.id))
    await record_audit(
        db, actor=actor, action="asset.create", entity_type="asset",
        entity_id=a.barcode, request=request,
    )
    await db.commit()
    # Új géptípusnál a tudásbázis automatikus bővítése a háttérben (best-effort)
    from app.services.wfm.kb_auto import ensure_machine_kb

    background_tasks.add_task(ensure_machine_kb, a.manufacturer, a.name)
    return _asset_out(a)


@assets_router.patch("/{asset_id}", response_model=AssetOut)
async def update_asset(
    asset_id: str,
    body: AssetPatch,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_perm("machines")),
):
    a = await _get_asset_or_404(db, asset_id)
    data = body.model_dump(exclude_unset=True)
    data.pop("location_type", None)  # származtatott — kézzel nem írható

    if "status" in data:
        if data["status"] not in ("in_stock", "maintenance", "retired"):
            # 'deployed'-ot csak a /deploy végpont állíthat (partner kell hozzá)
            raise HTTPException(status_code=422, detail={"code": "asset.bad_status"})
        if data["status"] != a.status:
            db.add(
                AssetMovement(
                    asset_id=a.id, action="status", detail=data["status"],
                    actor_user_id=actor.id,
                )
            )
        # állapotváltáskor (pl. szervizbe) a kihelyezés megszűnik
        if data["status"] != "deployed":
            a.partner_id = None
            a.deployed_at = None

    if "barcode" in data:
        new_bc = (data["barcode"] or "").strip()
        clash = (
            await db.execute(
                select(Asset.id).where(Asset.barcode == new_bc, Asset.id != a.id)
            )
        ).first()
        if clash is not None:
            raise HTTPException(status_code=409, detail={"code": "asset.barcode_taken"})
        data["barcode"] = new_bc

    if "default_product_id" in data:
        data["default_product_id"] = await _parse_default_product(
            db, data["default_product_id"]
        )

    for key, value in data.items():
        setattr(a, key, value.strip() if isinstance(value, str) and key != "notes" else value)
    # Vagy tárgyi eszköz, vagy az ügyfél saját gépe — együtt nem állhat.
    if a.tangible and a.customer_owned:
        raise HTTPException(status_code=422, detail={"code": "asset.tangible_xor_customer"})
    # Bérelt gép nem lehet egyben az ügyfél saját gépe.
    if a.rented and a.customer_owned:
        raise HTTPException(status_code=422, detail={"code": "asset.rented_xor_customer"})
    # Több számlálós gép: az egyes állásokból a `counter` mindig az összeg
    if data.get("counters"):
        a.counter = sum(data["counters"])
    await record_audit(
        db, actor=actor, action="asset.update", entity_type="asset",
        entity_id=a.barcode, detail={"fields": sorted(data)}, request=request,
    )
    await db.commit()
    names = await _partner_names(db, {a.partner_id})
    return _asset_out(a, names.get(a.partner_id))


@assets_router.post("/{asset_id}/deploy", response_model=AssetOut)
async def deploy_asset(
    asset_id: str,
    body: DeployBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_perm("machines")),
):
    a = await _get_asset_or_404(db, asset_id)
    if a.status == "retired":
        raise HTTPException(status_code=422, detail={"code": "asset.retired"})
    partner = await _get_partner_or_404(db, body.partner_id)

    a.status = "deployed"
    a.partner_id = partner.id
    a.deployed_at = datetime.now(UTC)

    # Telepítési cím: a helyszín címe felülírja a partner címét (a gépek
    # gyakran nem a székhelyen üzemelnek) — a körút-tervezés ezt használja.
    site_updated = False
    if body.site_zip and body.site_city and body.site_street:
        partner.address_zip = body.site_zip.strip()
        partner.address_city = body.site_city.strip()
        partner.address_street = body.site_street.strip()
        partner.address_number = (body.site_number or "").strip() or None
        street_part = " ".join(
            x for x in (partner.address_street, partner.address_number) if x
        )
        partner.address = f"{partner.address_zip} {partner.address_city}, {street_part}"
        site_updated = True

    db.add(
        AssetMovement(
            asset_id=a.id, action="deploy", partner_id=partner.id,
            detail=(
                f"{body.note or ''}"
                + (f" · Telepítési cím: {partner.address}" if site_updated else "")
            ).strip(" ·") or None,
            actor_user_id=actor.id,
        )
    )
    await record_audit(
        db, actor=actor, action="asset.deploy", entity_type="asset",
        entity_id=a.barcode,
        detail={"partner": partner.name,
                **({"site_address": partner.address} if site_updated else {})},
        request=request,
    )
    proto = await create_protocol(
        db, kind="deploy", asset=a, partner=partner, actor=actor, fields=body.protocol, note=body.note,
    )
    sent = await _maybe_send_protocol(db, proto, body.protocol)
    await db.commit()
    if site_updated:
        from app.services.wfm.geocode import schedule_geocode

        schedule_geocode(partner.id)
    return _with_protocol(_asset_out(a, partner.name), proto, sent)


class SwapBody(BaseModel):
    # 210. kör (7ceaa4f8): a cseregép azonosító VAGY vonalkód szerint — a felület
    # raktári listája 1000 gépnél elvágódik, ezért a szerver keres vonalkódra.
    replacement_asset_id: str | None = None
    replacement_barcode: str | None = Field(default=None, max_length=64)
    note: str | None = Field(default=None, max_length=512)
    # Számlálónkénti adagárak a cseregépre — ha a két gép számláló-kiosztása
    # eltér, itt adhatók meg egyesével; None = öröklés (egyező kiosztásnál).
    counter_prices: list[float | None] | None = Field(default=None, max_length=99)
    # A LESZERELT gép ZÁRÓ állásai (73cbc5ee): a cseréig lefőzött adagokat a
    # következő elszámolás ebből számlázza. Több számlálós gépnél mindet!
    old_counters: list[int] | None = Field(default=None, max_length=99)
    old_counter: int | None = Field(default=None, ge=0)
    # A CSEREGÉP induló állásai — a következő elszámolás ehhez képest számol.
    new_counters: list[int] | None = Field(default=None, max_length=99)
    new_counter: int | None = Field(default=None, ge=0)
    protocol: ProtocolFields | None = None
    # 168. kör (9aee0a88): zárlatos gép, a záró állás nem olvasható — az előző
    # állással megy a csere, a tényleges állást a szerviz rögzíti utólag.
    counter_unreadable: bool = False


_STATUS_HU = {
    "in_stock": "Raktáron", "deployed": "Kihelyezve", "maintenance": "Szervizen",
    "retired": "Selejtezve", "handed_over": "Átadott",
}


async def _resolve_replacement(db: AsyncSession, asset_id: str | None, barcode: str | None) -> Asset:
    """210. kör: a cseregép azonosítóval vagy pontos vonalkóddal (szóköz/kisbetű
    nem számít); vonalkódra nincs találat → 404 asset.replacement_not_found."""
    if asset_id:
        return await _get_asset_or_404(db, asset_id)
    code = (barcode or "").strip()
    if not code:
        raise HTTPException(status_code=422, detail={"code": "asset.replacement_required"})
    a = (
        await db.execute(select(Asset).where(func.lower(Asset.barcode) == code.lower()))
    ).scalar_one_or_none()
    if a is None:
        a = (
            await db.execute(select(Asset).where(func.lower(Asset.serial_number) == code.lower()))
        ).scalars().first()
    if a is None:
        raise HTTPException(status_code=404, detail={
            "code": "asset.replacement_not_found",
            "message": f"Nincs {code} vonalkódú (vagy gyári számú) gép a rendszerben — ellenőrizd a számot.",
        })
    return a


async def _replacement_not_in_stock_detail(db: AsyncSession, a: Asset) -> dict:
    """A „nem raktári” hiba megmondja, MI a gép állapota és hol van — eddig csak
    annyit tudott a felhasználó, hogy „nincs ilyen raktári gép” (7ceaa4f8)."""
    where = ""
    if a.partner_id is not None:
        names = await _partner_names(db, {a.partner_id})
        if names.get(a.partner_id):
            where = f" — {names[a.partner_id]}"
    hint = ""
    if a.status == "maintenance":
        hint = " A szerviz-feladat lezárásával vagy a Gépek oldal „Vissza raktárba” gombjával tehető raktárra."
    elif a.status == "deployed":
        hint = " Előbb vedd vissza a partnertől (Visszavétel), utána lehet cseregép."
    return {
        "code": "asset.replacement_not_in_stock",
        "message": (
            f"A(z) {a.barcode} gép jelenleg: {_STATUS_HU.get(a.status, a.status)}{where} — "
            f"cseregép csak Raktáron lévő gép lehet.{hint}"
        ),
        "status": a.status,
    }


@assets_router.post("/{asset_id}/swap", response_model=AssetOut)
async def swap_asset(
    asset_id: str,
    body: SwapBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_perm("machines")),
):
    """Gépcsere egy lépésben: a kihelyezett gép szervizre kerül, a cseregép
    ugyanahhoz a partnerhez kihelyeződik, és ÖRÖKLI a szerződéses feltételeket
    (min. adag, min. alatti adagár, bérleti díj). Mindkét gép előzményébe
    bekerül a csere."""
    old = await _get_asset_or_404(db, asset_id)
    if old.status != "deployed" or old.partner_id is None:
        raise HTTPException(status_code=422, detail={"code": "asset.not_deployed"})
    new = await _resolve_replacement(db, body.replacement_asset_id, body.replacement_barcode)
    if new.status != "in_stock":
        raise HTTPException(status_code=422, detail=await _replacement_not_in_stock_detail(db, new))
    partner = (
        await db.execute(select(Partner).where(Partner.id == old.partner_id))
    ).scalar_one_or_none()

    # cseregép: kihelyezés + az ÖSSZES szerződéses feltétel öröklése
    new.status = "deployed"
    new.partner_id = old.partner_id
    new.deployed_at = datetime.now(UTC)
    new.contract_min_portions = old.contract_min_portions
    new.contract_below_min_price = old.contract_below_min_price
    new.rent_fee = old.rent_fee
    new.maintenance_fee = old.maintenance_fee
    if new.default_product_id is None:
        new.default_product_id = old.default_product_id
    # Számlálónkénti adagárak: kézi megadás nyer; enélkül egyező
    # számláló-kiosztásnál a régi gép árai öröklődnek változatlanul.
    if body.counter_prices is not None:
        new.counter_prices = list(body.counter_prices)[: new.counter_count or 1]
    elif (new.counter_count or 1) == (old.counter_count or 1):
        new.counter_prices = old.counter_prices
    # Egyező kiosztásnál a számláló-nevek is öröklődnek (ha a cseregépen
    # nincsenek sajátok).
    if (
        not new.counter_names
        and (new.counter_count or 1) == (old.counter_count or 1)
    ):
        new.counter_names = old.counter_names
    # A cseregép induló állásai — innen számol a következő elszámolás.
    if body.new_counters:
        new.counters = list(body.new_counters)[: new.counter_count or len(body.new_counters)]
        new.counter = sum(body.new_counters)
    elif body.new_counter is not None:
        new.counter = body.new_counter

    # A leszerelt gép ZÁRÓ állásai FÜGGŐ elszámolásként eltárolva: a partner
    # következő elszámolása ebből számlázza a cseréig lefőzött adagokat
    # (a gép tárolt counters/counter mezőihez NEM nyúlunk — azok az utolsó
    # elszámolt állások, a különbség ebből képződik).
    final_counters = body.old_counters
    final_counter = (
        sum(final_counters) if final_counters
        else (body.old_counter if body.old_counter is not None else old.counter)
    )
    if body.counter_unreadable:
        # az előző (utoljára elszámolt) állás a helyőrző; a szerviz rögzíti a valódit
        final_counters = None
        final_counter = old.counter
    old.swap_pending = {
        "partner_id": str(old.partner_id),
        "counters": list(final_counters) if final_counters else None,
        "counter": int(final_counter or 0),
        "at": datetime.now(UTC).isoformat(),
        "replaced_by": new.barcode,
        **({"counter_pending": True} if body.counter_unreadable else {}),
    }

    # régi gép: szervizre, kihelyezés lezárva
    prev_partner = old.partner_id
    old.status = "maintenance"
    old.partner_id = None
    old.deployed_at = None

    note = (body.note or "").strip()
    db.add(AssetMovement(
        asset_id=old.id, action="return", partner_id=prev_partner,
        detail=f"Gépcsere → {new.barcode} került a helyére. {note}".strip(),
        actor_user_id=actor.id,
    ))
    db.add(AssetMovement(
        asset_id=new.id, action="deploy", partner_id=prev_partner,
        detail=f"Gépcsere: {old.barcode} helyett. {note}".strip(),
        actor_user_id=actor.id,
    ))
    await record_audit(
        db, actor=actor, action="asset.swap", entity_type="asset",
        entity_id=old.barcode,
        detail={"replacement": new.barcode, "partner": partner.name if partner else None},
        request=request,
    )
    swap_proto = await create_protocol(
        db, kind="swap", asset=old, partner=partner, actor=actor, fields=body.protocol, replacement=new,
        counters=None if body.counter_unreadable else (list(final_counters) if final_counters else ([int(final_counter)] if final_counter is not None else None)),
        replacement_counters=list(body.new_counters) if body.new_counters else ([body.new_counter] if body.new_counter is not None else None),
        note=note or None,
    )
    swap_sent = await _maybe_send_protocol(db, swap_proto, body.protocol)

    # Gépcsere után AZONNAL nyílik egy tárgyi-eszköz munkalap a hibás gépre
    # (b3149cb7): a cserélő képviselő feladata a hiba rögzítése. Tulajdonos
    # = X-Presso (a create_task-kal azonos minta).
    try:
        from datetime import date as _date

        from app.models import Employee, Task, Worksheet

        swapper_emp = (
            await db.execute(select(Employee).where(Employee.user_id == actor.id))
        ).scalars().first()
        if swapper_emp is not None:
            from app.api.tasks import _next_worksheet_serial

            swap_task = Task(
                title=f"Gépcsere — hibafelvétel: {old.name} ({old.barcode})",
                description=(
                    "A gépet cseréled a(z) "
                    f"{partner.name if partner else '?'} partnernél — rögzítsd a "
                    "hibáját és a javítási konstrukciókat ezen a munkalapon."
                    + ("\n\n⚠️ A számláló a cserekor nem volt leolvasható — a szervizben "
                       "rögzítsd a záró állást (ezen a feladaton: „Záró számláló rögzítése”), "
                       "az elszámolás addig vár rá." if body.counter_unreadable else "")
                ),
                employee_id=swapper_emp.id,
                due_date=_date.today(),
                created_by=actor.id,
            )
            db.add(swap_task)
            await db.flush()
            db.add(Worksheet(
                task_id=swap_task.id,
                serial=await _next_worksheet_serial(db, False),
                external_service=False,
                asset_id=old.id,
                maintenance_fee=old.maintenance_fee,
                work_description="",
                materials=[],
                client_name="X-Presso Coffee Kft." if (old.tangible and not old.customer_owned) else None,
                created_by=actor.id,
            ))
    except Exception:  # pragma: no cover — a csere a lényeg, a munkalap ráadás
        import logging

        logging.getLogger(__name__).warning("swap worksheet creation failed", exc_info=True)

    await db.commit()
    return _with_protocol(_asset_out(new, partner.name if partner else None), swap_proto, swap_sent)


class SwapCounterBody(BaseModel):
    counters: list[int] | None = Field(default=None, max_length=99)
    counter: int | None = Field(default=None, ge=0)


@assets_router.post("/{asset_id}/swap-counter", response_model=AssetOut)
async def record_swap_counter(
    asset_id: str,
    body: SwapCounterBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_perm("machines")),
):
    """Leolvashatatlan számlálójú gépcsere záró állásának utólagos rögzítése
    (168. kör): a következő elszámolás ezzel az állással számol."""
    from app.services.wfm.swap_counter import apply_swap_counter

    asset = await _get_asset_or_404(db, asset_id)
    final = apply_swap_counter(asset, body.counters, body.counter)
    db.add(AssetMovement(
        asset_id=asset.id, action="counter", partner_id=None,
        detail=f"Gépcsere záró állás utólag rögzítve: {final}", actor_user_id=actor.id,
    ))
    await record_audit(
        db, actor=actor, action="asset.swap_counter", entity_type="asset", entity_id=asset.barcode,
        detail={"counter": final, "counters": body.counters}, request=request,
    )
    await db.commit()
    return _asset_out(asset, None)


@assets_router.post("/{asset_id}/reset-counters", response_model=AssetOut)
async def reset_counters(
    asset_id: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_perm("machines")),
):
    """Minden számláló nullázása a KONTROLL számláló kivételével (0 Ft-os
    egységárral rögzített állás) — a következő elszámolás nulláról indul.
    Naplózott művelet; az admin és manager Telegram-értesítést kap
    kattintható linkkel (74e44b49)."""
    a = await _get_asset_or_404(db, asset_id)
    old_counters = list(a.counters) if isinstance(a.counters, list) else None
    old_counter = a.counter
    cps = a.counter_prices if isinstance(a.counter_prices, list) else []
    if old_counters:
        new_counters = [
            (old_counters[i] if i < len(cps) and cps[i] == 0 else 0)
            for i in range(len(old_counters))
        ]
        a.counters = new_counters
        a.counter = sum(new_counters)
    else:
        a.counter = 0
    a.counters_reset_at = datetime.now(UTC)
    db.add(AssetMovement(
        asset_id=a.id, action="counter", partner_id=a.partner_id,
        detail=(
            f"Számlálók nullázva (kontroll kivételével): {old_counters or old_counter} → "
            f"{a.counters if old_counters else a.counter} — {actor.display_name}"
        )[:512],
        actor_user_id=actor.id,
    ))
    await record_audit(
        db, actor=actor, action="asset.counters_reset", entity_type="asset",
        entity_id=a.barcode,
        detail={"from": old_counters or old_counter,
                "to": a.counters if old_counters else 0},
        request=request,
    )
    await db.commit()
    # Telegram az adminoknak/managereknek — best effort, kattintható linkkel
    try:
        from app.core.config import get_settings as _gs
        from app.models import Employee
        from app.services.wfm.telegram import send_personal

        link = f"{_gs().frontend_origin.rstrip('/')}/gepek?q={a.barcode}"
        msg = (
            f"🔄 Számláló-nullázás: {a.name} ({a.barcode})\n"
            f"Ki: {actor.display_name} · régi állás: {old_counters or old_counter}\n"
            f"🔗 {link}"
        )
        boss_ids = (
            await db.execute(select(User.id).where(User.role.in_(("admin", "manager"))))
        ).scalars().all()
        emps = (
            await db.execute(select(Employee).where(Employee.user_id.in_(boss_ids)))
        ).scalars().all()
        for emp in emps:
            await send_personal(db, emp, msg)
    except Exception:  # pragma: no cover — értesítési hiba nem akaszt
        import logging

        logging.getLogger(__name__).warning("counter reset notify failed", exc_info=True)
    names = await _partner_names(db, {a.partner_id})
    return _asset_out(a, names.get(a.partner_id))


@assets_router.post("/{asset_id}/return", response_model=AssetOut)
async def return_asset(
    asset_id: str,
    body: ReturnBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_perm("machines")),
):
    a = await _get_asset_or_404(db, asset_id)
    if a.status != "deployed":
        raise HTTPException(status_code=422, detail={"code": "asset.not_deployed"})
    prev_partner = a.partner_id
    prev_partner_row = (
        await db.execute(select(Partner).where(Partner.id == prev_partner))
    ).scalar_one_or_none() if prev_partner else None
    a.status = "in_stock"
    a.partner_id = None
    a.deployed_at = None
    db.add(
        AssetMovement(
            asset_id=a.id, action="return", partner_id=prev_partner,
            detail=body.note, actor_user_id=actor.id,
        )
    )
    await record_audit(
        db, actor=actor, action="asset.return", entity_type="asset",
        entity_id=a.barcode, request=request,
    )
    proto = await create_protocol(
        db, kind="return", asset=a, partner=prev_partner_row, actor=actor, fields=body.protocol, note=body.note,
    )
    sent = await _maybe_send_protocol(db, proto, body.protocol)
    await db.commit()
    return _with_protocol(_asset_out(a), proto, sent)


@assets_router.post("/bulk-delete")
async def bulk_delete_assets(
    body: BulkDeleteBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_perm("delete")),
):
    """Gépek (tömeges) törlése. Kihelyezett gép nem törölhető — előbb vissza
    kell venni (blocked listában jelezzük, a többi törlődik)."""
    ids = _parse_uuid_list(body.ids)
    deleted = 0
    blocked: list[dict] = []
    for aid in ids:
        asset = (
            await db.execute(select(Asset).where(Asset.id == aid))
        ).scalar_one_or_none()
        if asset is None:
            continue
        if asset.status == "deployed":
            blocked.append({"id": str(aid), "name": asset.barcode, "code": "asset.deployed"})
            continue
        await db.execute(sa_delete(AssetMovement).where(AssetMovement.asset_id == aid))
        await db.delete(asset)
        deleted += 1
    await record_audit(
        db, actor=actor, action="asset.bulk_delete", entity_type="asset",
        detail={"deleted": deleted, "blocked": len(blocked)}, request=request,
    )
    await db.commit()
    return {"deleted": deleted, "blocked": blocked}
