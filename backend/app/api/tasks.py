"""Feladatok (kiosztás + dolgozói visszajelzés).

Manager oldal: CRUD + kiosztás (opcionális skill-követelménnyel — a későbbi
AI-alapú kiosztás előkészítése). Dolgozói oldal (me): saját feladatok,
komment írása, státusz: 'done' (befejezett) / 'needs_more_work'
(további munkát igényel).
"""

from __future__ import annotations

import logging
import re

import base64
import json
import secrets
import uuid
from datetime import UTC, date, datetime, time

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, EmailStr, Field, field_validator
from sqlalchemy import func as sa_func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import (
    get_current_user,
    get_own_employee,
    record_audit,
    require_any_perm,
    require_perm,
)
from app.db import get_db
from app.models import (
    Asset,
    AuditEvent,
    Employee,
    MachineIntake,
    Partner,
    Skill,
    Task,
    TaskComment,
    User,
    Worksheet,
    WorksheetSettings,
)
from app.services.wfm.ai_assign import suggest_assignee
from app.services.wfm.ai_service import generate_from_image
from app.services.wfm.email_service import EmailRecipientsRefused, load_smtp_config, send_email
from app.services.wfm.license import require_module
from app.services.wfm.parts_service import UsedPartOut, used_parts_as_materials, used_parts_for_worksheet
from app.services.wfm.worksheet_pdf import DEFAULT_CUSTOMER_FOOTER, build_worksheet_pdf
from app.services.wfm.worktime_service import TimerSummary

router = APIRouter()
me_router = APIRouter()  # /api/me/tasks alá kerül
quote_public_router = APIRouter()  # /api/public/worksheet-quote — auth nélkül

EMPLOYEE_STATUSES = ("done", "needs_more_work")
ALL_STATUSES = ("open", "done", "needs_more_work")


# ─── Schemas ─────────────────────────────────────────────────────────────────


class TaskCreateBody(BaseModel):
    title: str = Field(min_length=1, max_length=256)
    description: str | None = Field(default=None, max_length=4000)
    # None = az AI automatikusan jelöli ki a legalkalmasabb dolgozót
    employee_id: str | None = None
    due_date: date
    required_skill_id: int | None = None
    # Online munkalap fejléc-adatai — a feladattal együtt áll ki a munkalap.
    client_name: str | None = Field(default=None, max_length=256)
    client_location: str | None = Field(default=None, max_length=512)
    # Külső szerviznek átadott gép munkalapja (KSZ-sorszám, külön nézet;
    # a visszaigazolt nettó költségek belsők, az ügyfél a -1-es példányt
    # kapja a mi szerviz-árainkkal).
    external_service: bool = False
    # HELYSZÍNI javítás: egyszerűsített munkalap — nincs ajánlat-folyamat,
    # mindkét fél a helyszínen írja alá.
    onsite: bool = False
    # Csapatos munkavégzés (136. kör): további szerelők a feladaton
    helper_employee_ids: list[str] | None = Field(default=None, max_length=20)
    # 154. kör: visszatérő / garanciális javítás — egy korábbi munka miatt kell
    # visszamenni (opcionálisan annak a feladatnak az azonosítója)
    rework: bool = False
    rework_of_task_id: str | None = None
    # A munkalap tárgy-gépe: ebből jön a karbantartási díj alapértéke és az
    # aláírás utáni auto-számlázás partnere.
    asset_id: str | None = None
    # Átvételből (elismervényből) kiadott munkalap — az átvétel-lista ebből
    # tudja, hogy a géphez már van munkalap.
    intake_id: str | None = None


class TaskPatchBody(BaseModel):
    model_config = {"extra": "forbid"}
    title: str | None = Field(default=None, min_length=1, max_length=256)
    description: str | None = None
    employee_id: str | None = None
    due_date: date | None = None
    required_skill_id: int | None = None
    status: str | None = None  # manager bármit állíthat (pl. visszanyitás)
    visit_window: str | None = Field(default=None, max_length=64)  # időkapu a partnernél
    reschedule_note: str | None = Field(default=None, max_length=512)  # KÖTELEZŐ, ha a határidő változik
    helper_employee_ids: list[str] | None = Field(default=None, max_length=20)  # 136. kör
    rework: bool | None = None  # 154. kör
    rework_of_task_id: str | None = None
    save_window_for_partner: bool | None = None  # az időkaput a partnerhez is mentjük


class CommentBody(BaseModel):
    text: str = Field(min_length=1, max_length=1000)


class StatusBody(BaseModel):
    status: str  # done | needs_more_work
    comment: str | None = Field(default=None, max_length=1000)


class RescheduleRequestBody(BaseModel):
    """A szerelő átütemezés-kérése (113. kör): az indok KÖTELEZŐ."""

    note: str = Field(min_length=3, max_length=512)
    proposed_date: date | None = None


class RescheduleRejectBody(BaseModel):
    note: str | None = Field(default=None, max_length=512)


class CommentOut(BaseModel):
    id: str
    author_name: str | None
    text: str
    created_at: datetime


class TaskOut(BaseModel):
    id: str
    technician_name: str | None = None  # cégen belüli kiadás (87994b7c)
    title: str
    description: str | None
    employee_id: str
    employee_name: str | None
    due_date: date
    required_skill: dict | None
    status: str
    # 153. kör: automatikus átcsúsztatás nyoma
    carry_over_count: int = 0
    original_due_date: date | None = None
    # 154. kör: visszatérő / garanciális javítás
    rework: bool = False
    rework_of_task_id: str | None = None
    comments: list[CommentOut]
    created_at: datetime
    worksheet_serial: str | None = None  # ML-2026-0001, ha van munkalap
    # Csapatos munkavégzés (136. kör): segítők + a néző segítő-e (me-nézetben)
    helpers: list[dict] = []
    is_helper: bool = False
    worksheet_completed: bool = False  # kitöltötte-e már a dolgozó
    worksheet_external: bool = False  # külső szerviznek átadott gép munkalapja
    worksheet_total_loss: bool = False  # gazdasági totálkárnak jelölt gép
    worksheet_onsite: bool = False  # helyszíni munkalap
    worksheet_loaner: str | None = None  # kiadott cseregép vonalkódja
    asset: dict | None = None  # a munkalaphoz kötött gép adatai (KSZ)
    visit_window: str | None = None
    reschedule_note: str | None = None
    # Függő átütemezés-kérés a szerelőtől (113. kör) — a vezető fogadja el / utasítja el
    reschedule_request_note: str | None = None
    reschedule_request_date: date | None = None
    reschedule_requested_at: datetime | None = None
    client_name: str | None = None  # a munkalapon rögzített ügyfél
    ai_reason: str | None = None  # csak létrehozáskor, ha az AI jelölte ki
    ticket_images: list[str] = []  # szervizjegyből jött feladat csatolt képei (id-k)
    completed_at: datetime | None = None  # mikor lett kész
    completed_by_name: str | None = None  # ki zárta le
    intake_id: str | None = None  # az átvétel, amiből a feladat készült
    intake_photos: list[str] = []  # az átvételi fotók id-i (a szerelő is látja)
    worksheet_photos: list[str] = []  # a szervizes munkalap-fotóinak id-i
    # Fotó-kötelezettség (131. kör): ennyi fotó hiányzik még a lezáráshoz (0 = zárható)
    photos_needed: int = 0


MAX_SIGNATURE_BYTES = 300_000  # ~300KB data URL-enként


class MaterialItem(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    qty: str = Field(default="", max_length=32)
    unit: str = Field(default="db", max_length=16)
    # Külső szervizes munkalapon: a szerviz nettó költsége (BELSŐ adat) és a
    # mi ügyfél-áraink (ez kerül az ügyfél -1-es példányára).
    cost_net: float | None = Field(default=None, ge=0)
    price_net: float | None = Field(default=None, ge=0)


class WorkItem(BaseModel):
    """Elvégzett munka egy sora. KSZ-en a cost_net a szerviz belső díja
    (SOHA nem kerül az ügyfél elé), a price_net a MI árunk az ügyfél-példányra
    — utóbbit a képviselő állítja be az ár-szerkesztőben."""

    # Hosszabb magyarázat is elfér — az ügyfél ebből érti meg a különbséget
    # az egyes konstrukciók között.
    name: str = Field(min_length=1, max_length=1000)
    cost_net: float | None = Field(default=None, ge=0)
    price_net: float | None = Field(default=None, ge=0)


class WorksheetBody(BaseModel):
    work_description: str = Field(default="", max_length=8000)
    # Alvállalkozó cégnél: a cégen belüli szerelő neve (opcionális)
    technician_name: str | None = Field(default=None, max_length=256)
    works: list[WorkItem] = Field(default_factory=list, max_length=25)
    # Javítási konstrukciók: alternatív ajánlatok árral (nem összegződnek).
    repair_options: list[WorkItem] = Field(default_factory=list, max_length=100)  # korlátlan konstrukció (6bdaa987)
    materials: list[MaterialItem] = Field(default_factory=list, max_length=25)
    hours_spent: float | None = Field(default=None, ge=0, le=1000)
    client_name: str | None = Field(default=None, max_length=256)
    client_location: str | None = Field(default=None, max_length=512)
    # 208. kör: megrendelő / számlázási partner (utólag cég nevére kért számla);
    # csak akkor nyúlunk hozzá, ha a kérésben szerepel a kulcs ("" / None = törlés).
    billing_partner_id: str | None = None
    employee_signature: str | None = None
    client_signature: str | None = None
    # Az ügyfél-aláíráshoz KÖTELEZŐ begépelt név — új aláírás név nélkül 422.
    client_signer_name: str | None = Field(default=None, max_length=256)
    # Karbantartási díj (nettó, a gép díjából előtöltve — átírható) és a
    # kedvezmény-pipa (elengedve → nem készül automatikus számla).
    maintenance_fee: float | None = Field(default=None, ge=0)
    fee_discount: bool | None = None  # None = nem nyúlunk hozzá
    # Gazdasági totálkár: az ajánlaton az ügyfél csak a bevizsgálási díj VAGY
    # a tulajdonjog-lemondás közül választhat. None = nem nyúlunk hozzá.
    total_loss: bool | None = None
    # Az ügyfél-példány (−1) megjegyzése — None = nem nyúlunk hozzá.
    customer_note: str | None = Field(default=None, max_length=8000)
    # A szervizes ügyfélnek szánt megjegyzése (munkalapon + ajánlat-oldalon).
    public_note: str | None = Field(default=None, max_length=8000)
    # Tudástár-mezők (687f2352): hibaleírás + megoldás; a megoldás az
    # ügyfél-példányra csak print_solution-nel. None = nem nyúlunk hozzá.
    problem_text: str | None = Field(default=None, max_length=8000)
    solution_text: str | None = Field(default=None, max_length=8000)
    print_solution: bool | None = None


class WorksheetOut(BaseModel):
    serial: str
    external_service: bool = False
    onsite: bool = False  # helyszíni javítás (nincs ajánlat-folyamat)
    loaner_barcode: str | None = None  # kiadott cseregép vonalkódja
    loaner_counters: list[int] | None = None
    work_description: str
    technician_name: str | None = None
    works: list[WorkItem] = []
    repair_options: list[WorkItem] = []
    materials: list[MaterialItem]
    # Beépített alkatrészek az alkatrész-raktárból (parts modul, B fázis) —
    # csak olvasható itt; a beépítés a /api/parts/use végponton történik.
    used_parts: list[UsedPartOut] = []
    # Munkaidő-mérés összegzése (worktime modul) — CSAK a vezetői GET-en,
    # a dolgozói kép sosem kap számokat.
    timer: TimerSummary | None = None
    hours_spent: float | None
    client_name: str | None
    client_location: str | None
    billing_partner_id: str | None = None  # 208. kör
    billing_partner_name: str | None = None
    has_employee_signature: bool
    has_client_signature: bool
    client_signer_name: str | None = None
    # 186. kör: ügyfél-értékelés
    rating: int | None = None
    rating_comment: str | None = None
    rated_at: datetime | None = None
    rating_token: str | None = None
    # A mentett aláírás-képek (data URL) — újranyitáskor a felület megjeleníti
    # őket, hogy ne tűnjenek "elveszettnek".
    employee_signature: str | None
    client_signature: str | None
    maintenance_fee: float | None = None
    fee_discount: bool = False
    total_loss: bool = False  # gazdasági totálkáros gép
    invoiced: bool = False  # az auto-számla már kiment
    customer_note: str | None = None
    public_note: str | None = None
    handover_document_id: str | None = None  # a Billingó számla azonosítója (link a /handover/invoice-link-en)
    problem_text: str | None = None
    solution_text: str | None = None
    print_solution: bool = False
    # Ügyfél-árajánlat állapota (none → sent → accepted)
    quote_status: str = "none"
    quote_email: str | None = None
    # Ajánlott ügyfél-e-mail az ajánlat-küldő előtöltéséhez (átvételi
    # elismervényről vagy a gép partnerétől) — csak vezetői nézetben.
    suggested_email: str | None = None
    quote_sent_at: datetime | None = None
    quote_accepted_at: datetime | None = None
    quote_selected_name: str | None = None
    # 145. kör: hivatalos ajánlat sorszáma + az ügyfél PO-száma
    quote_serial: str | None = None
    po_number: str | None = None
    # 152. kör: csak az ajánlat kiküldésének válaszában — igaz, ha sem a kiküldő
    # saját aláírása, sem a beállításokban feltöltött aláírás nincs meg
    quote_signature_missing: bool | None = None
    picked_up_at: datetime | None = None  # a gépet elhoztuk a szerelőtől
    updated_at: datetime


def _validate_signature(value: str | None) -> str | None:
    if not value:
        return None
    if not value.startswith("data:image/png;base64,") or len(value) > MAX_SIGNATURE_BYTES:
        raise HTTPException(status_code=422, detail={"code": "worksheet.bad_signature"})
    return value


def _strip_price(rows: list[dict]) -> list[dict]:
    return [{**r, "price_net": None} for r in rows]


def _worksheet_out(
    ws: Worksheet, *, for_worker: bool = False, suggested_email: str | None = None,
    used_parts: list[UsedPartOut] | None = None, billing_partner_name: str | None = None,
) -> WorksheetOut:
    """A munkalap API-képe. ``for_worker=True`` (dolgozói/me-végpontok) esetén
    KSZ-munkalapon az ÜGYFÉLNEK szánt áraink (price_net) és az ügyfél-
    megjegyzés SOSEM kerülnek a válaszba — a külsős szerviz nem láthatja őket."""
    hide = for_worker and ws.external_service
    works = list(ws.works or [])
    repair_options = list(ws.repair_options or [])
    materials = list(ws.materials or [])
    used = list(used_parts or [])
    if hide:
        works = _strip_price(works)
        repair_options = _strip_price(repair_options)
        materials = _strip_price(materials)
        used = [u.model_copy(update={"price_net": None, "cost_net": None}) for u in used]
    return WorksheetOut(
        serial=ws.serial,
        external_service=ws.external_service,
        onsite=ws.onsite,
        loaner_barcode=ws.loaner_barcode,
        loaner_counters=ws.loaner_counters,
        work_description=ws.work_description,
        technician_name=ws.technician_name,
        works=[WorkItem(**w) for w in works],
        repair_options=[WorkItem(**w) for w in repair_options],
        materials=[MaterialItem(**m) for m in materials],
        used_parts=used,
        hours_spent=ws.hours_spent,
        client_name=ws.client_name,
        client_location=ws.client_location,
        billing_partner_id=str(ws.billing_partner_id) if ws.billing_partner_id else None,
        billing_partner_name=billing_partner_name,
        has_employee_signature=ws.employee_signature is not None,
        has_client_signature=ws.client_signature is not None,
        client_signer_name=ws.client_signer_name,
        rating=ws.rating, rating_comment=ws.rating_comment, rated_at=ws.rated_at, rating_token=ws.rating_token,
        employee_signature=ws.employee_signature,
        client_signature=ws.client_signature,
        # A karbantartási díj is a MI ügyfél-árunk — a külsős szerviz nem
        # láthatja és nem is állíthatja (csak a képviselő, az ár-szerkesztőben).
        maintenance_fee=None if hide else ws.maintenance_fee,
        fee_discount=False if hide else ws.fee_discount,
        total_loss=ws.total_loss,
        invoiced=ws.billingo_document_id is not None,
        customer_note=None if hide else ws.customer_note,
        public_note=ws.public_note,
        handover_document_id=ws.handover_document_id,
        problem_text=ws.problem_text,
        solution_text=ws.solution_text,
        print_solution=bool(ws.print_solution),
        quote_status=ws.quote_status or "none",
        quote_email=None if hide else ws.quote_email,
        suggested_email=None if hide else suggested_email,
        quote_sent_at=ws.quote_sent_at,
        quote_accepted_at=ws.quote_accepted_at,
        quote_selected_name=ws.quote_selected_name,
        quote_serial=ws.quote_serial,
        po_number=ws.po_number,
        picked_up_at=ws.picked_up_at,
        updated_at=ws.updated_at,
    )


async def _next_worksheet_serial(db: AsyncSession, external: bool = False) -> str:
    """Sima munkalap: ML-ÉÉÉÉ-NNNN; külső szervizes: KSZ-ÉÉÉÉ-NNNN — a két
    tartomány külön számozódik."""
    prefix = "KSZ" if external else "ML"
    year = datetime.now(UTC).year
    count = (
        await db.execute(
            select(sa_func.count()).select_from(Worksheet).where(
                Worksheet.serial.like(f"{prefix}-{year}-%")
            )
        )
    ).scalar_one()
    return f"{prefix}-{year}-{count + 1:04d}"


async def _next_quote_serial(db: AsyncSession) -> str:
    """Hivatalos árajánlat sorszáma: AJ-ÉÉÉÉ-NNNN (145. kör) — a kiküldéskor kapja."""
    year = datetime.now(UTC).year
    count = (
        await db.execute(
            select(sa_func.count()).select_from(Worksheet).where(
                Worksheet.quote_serial.like(f"AJ-{year}-%")
            )
        )
    ).scalar_one()
    return f"AJ-{year}-{count + 1:04d}"


def _handover_invoice_comment(ws: Worksheet) -> str | None:
    """A szerviz-számla megjegyzése: munkalap + elfogadott ajánlat + PO (7ca9c6f6)."""
    parts = [f"Munkalap: {ws.serial}"]
    if ws.quote_serial:
        parts.append(f"Elfogadott árajánlat: {ws.quote_serial}")
    if ws.po_number:
        parts.append(f"Megrendelői PO-szám: {ws.po_number}")
    return " · ".join(parts)


async def _build_quote_pdf(db: AsyncSession, ws: Worksheet, option_index: int) -> tuple[bytes, str]:
    """Hivatalos árajánlat-PDF egy konstrukcióhoz (1-től számozva). ValueError,
    ha nincs ilyen konstrukció vagy az ajánlat nincs kiküldve."""
    from app.services.wfm.quote_pdf import QUOTE_VALID_WORKING_DAYS, add_working_days, build_quote_pdf

    options = [w for w in (ws.repair_options or []) if w.get("name") and w.get("price_net") is not None]
    if not ws.quote_serial or option_index < 1 or option_index > len(options):
        raise ValueError("quote.bad_option")
    opt = options[option_index - 1]
    asset_name = None
    if ws.asset_id is not None:
        a = (await db.execute(select(Asset).where(Asset.id == ws.asset_id))).scalar_one_or_none()
        if a is not None:
            asset_name = f"{a.name} — {a.manufacturer}" if a.manufacturer else a.name
            if a.serial_number:
                asset_name += f" (gyári szám: {a.serial_number})"
    issued = (ws.quote_sent_at or datetime.now(UTC)).date()
    valid_until = add_working_days(issued, QUOTE_VALID_WORKING_DAYS)
    settings = dict(await _worksheet_pdf_settings(db) or {})
    # 152. kör (7ca9c6f6): az ajánlatot KÉSZÍTŐ aláírása — ha van elmentett
    # aláírása, az kerül a lapra a nevével; különben a beállított (ügyvezetői)
    sender_id = ws.quote_sent_by
    if sender_id is None:
        # a 152. kör ELŐTT kiküldött ajánlatnál a kiküldő nincs a munkalapon —
        # a naplóból (worksheet.quote_sent) visszakereshető, ki küldte utoljára
        sender_id = (
            await db.execute(
                select(AuditEvent.actor_user_id)
                .where(
                    AuditEvent.action == "worksheet.quote_sent",
                    AuditEvent.entity_type == "worksheet",
                    AuditEvent.entity_id == ws.serial,
                    AuditEvent.actor_user_id.is_not(None),
                )
                .order_by(AuditEvent.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
    if sender_id is not None:
        sender = (await db.execute(select(User).where(User.id == sender_id))).scalar_one_or_none()
        sender_sig = _signature_sample_bytes(sender.signature_sample if sender is not None else None)
        if sender is not None and sender_sig:
            settings["signature_bytes"] = sender_sig
            settings["signer_name"] = sender.display_name
            settings["signer_title"] = "az ajánlatot készítette"
    pdf = build_quote_pdf({
        "quote_serial": ws.quote_serial,
        "option_index": option_index,
        "option_count": len(options),
        "option_name": opt.get("name"),
        "price_net": float(opt.get("price_net") or 0),
        "issued_at": issued.isoformat(),
        "valid_until": valid_until.isoformat(),
        "worksheet_serial": ws.serial,
        "client_name": ws.client_name,
        "client_location": ws.client_location,
        "machine": asset_name,
        "po_number": ws.po_number,
        "public_note": ws.public_note,
        "accepted": ws.quote_status == "accepted" and (ws.quote_selected_name or "") == (opt.get("name") or ""),
        "accepted_by": ws.quote_accepted_by,
        "accepted_at": ws.quote_accepted_at.isoformat() if ws.quote_accepted_at else None,
        "generated_at": datetime.now(UTC).strftime("%Y-%m-%d %H:%M"),
    }, settings)
    serial = f"{ws.quote_serial}" + (f"-{option_index}" if len(options) > 1 else "")
    return pdf, serial


def _uuid_or_none(value: str | None):
    if not value:
        return None
    try:
        return uuid.UUID(str(value))
    except ValueError:
        raise HTTPException(status_code=422, detail={"code": "tasks.bad_rework_ref"})


def _signature_sample_bytes(data_url: str | None) -> bytes | None:
    """A felhasználó elmentett aláírás-mintája (PNG data URL) → képbájtok."""
    if not data_url or "," not in data_url:
        return None
    import base64

    try:
        return base64.b64decode(data_url.split(",", 1)[1]) or None
    except Exception:  # noqa: BLE001 — sérült minta: mintha nem lenne
        return None


async def _intake_client_email(db: AsyncSession, ws: Worksheet) -> str | None:
    """A gép LEGUTÓBBI átvételi elismervényén rögzített ügyfél-e-mail — az
    ügyfél-értesítőknek erre a címre MINDIG menniük kell (a3ea5d99)."""
    if ws.asset_id is None:
        return None
    return (
        await db.execute(
            select(MachineIntake.client_email)
            .where(
                MachineIntake.asset_id == ws.asset_id,
                MachineIntake.client_email.is_not(None),
                MachineIntake.client_email != "",
            )
            .order_by(MachineIntake.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()


def _refused_detail(exc: EmailRecipientsRefused) -> dict:
    """208. kör (a53cc3dd): a 'nézd meg az SMTP-t' helyett a valódi ok — a
    címzett címe hibás (pl. hmail.com) — a felületre."""
    addrs = ", ".join(exc.addresses)
    return {
        "code": "settings.email_recipient_refused",
        "message": (
            f"A levelezőszerver visszautasította a címzettet: {addrs} — a cím valószínűleg "
            "elgépelt vagy nem létezik. Javítsd az ügyfél e-mail címét (átvételi elismervény / "
            "partner), és küldd újra."
        ),
        "addresses": exc.addresses,
    }


async def _billing_partner(db: AsyncSession, ws: Worksheet) -> Partner | None:
    """208. kör (2d2aea9c): a munkalapon kézzel megadott megrendelő / számlázási
    partner — ha az ügyfél utólag cég nevére kér számlát."""
    if ws.billing_partner_id is None:
        return None
    return (
        await db.execute(select(Partner).where(Partner.id == ws.billing_partner_id))
    ).scalar_one_or_none()


def _merge_emails(*values: str | None) -> str:
    """Címlisták egyesítése duplikátum nélkül, vesszős listává (a küldő a
    vesszős listát minden címre kézbesíti)."""
    from app.services.wfm.email_service import split_addresses

    out: list[str] = []
    seen: set[str] = set()
    for v in values:
        for p in split_addresses(v):
            if p.lower() not in seen:
                seen.add(p.lower())
                out.append(p)
    return ", ".join(out)


async def _suggest_quote_email(db: AsyncSession, ws: Worksheet) -> str | None:
    """Az ajánlat-/értesítő-küldő előtöltéséhez ajánlott ügyfél-e-mail: a
    munkalapon már megadott cím, ennek híján a gép legutóbbi átvételi
    elismervényén rögzített cím, végül a gép partnerének kapcsolattartói címe."""
    if ws.quote_email:
        return ws.quote_email
    _bp = await _billing_partner(db, ws)  # 208. kör
    if _bp is not None and _bp.contact_email:
        return _bp.contact_email
    if ws.asset_id is None:
        return None
    # Tárgyi eszköz (saját) gépnél az ajánlatok a szerviz-postafiókra mennek
    # (ab1c33d7) — az ügyfél itt MI vagyunk.
    _own = (
        await db.execute(select(Asset).where(Asset.id == ws.asset_id))
    ).scalar_one_or_none()
    if _own is not None and _own.tangible and not _own.customer_owned:
        return "szerviz@x-presso.hu"
    intake_email = (
        await db.execute(
            select(MachineIntake.client_email)
            .where(
                MachineIntake.asset_id == ws.asset_id,
                MachineIntake.client_email.is_not(None),
                MachineIntake.client_email != "",
            )
            .order_by(MachineIntake.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if intake_email:
        return intake_email
    asset = (
        await db.execute(select(Asset).where(Asset.id == ws.asset_id))
    ).scalar_one_or_none()
    if asset is not None and asset.partner_id is not None:
        partner = (
            await db.execute(select(Partner).where(Partner.id == asset.partner_id))
        ).scalar_one_or_none()
        if partner is not None and partner.contact_email:
            return partner.contact_email
    return None


async def _get_worksheet(db: AsyncSession, task_id: uuid.UUID) -> Worksheet | None:
    return (
        await db.execute(select(Worksheet).where(Worksheet.task_id == task_id))
    ).scalar_one_or_none()


async def _used_parts(db: AsyncSession, ws: Worksheet) -> list[UsedPartOut]:
    """A munkalapra beépített alkatrészek — csak bekapcsolt parts modulnál."""
    from app.services.wfm.license import module_enabled

    if not await module_enabled(db, "parts"):
        return []
    return await used_parts_for_worksheet(db, ws.id)


async def _upsert_worksheet(
    db: AsyncSession, task: Task, body: WorksheetBody, actor: User, request: Request,
    preserve_prices: bool = False,
) -> Worksheet:
    ws = await _get_worksheet(db, task.id)
    created = ws is None
    had_both_signatures = (
        ws is not None and ws.employee_signature is not None and ws.client_signature is not None
    )
    had_repair_options = ws is not None and bool(ws.repair_options)
    if ws is None:
        ws = Worksheet(task_id=task.id, serial=await _next_worksheet_serial(db), created_by=actor.id)
        db.add(ws)
    # Leírás VAGY legalább egy tétel (munka, javítási konstrukció vagy anyag) kell —
    # mind üresen 422. 203. kör (hibajegy 249a4dad): a külső szervizes KSZ-munkalapon
    # tipikusan CSAK konstrukciókat visz fel (leírás nélkül), a belső munkalapból
    # átadott KSZ pedig üres leírással jön — eddig mindkettő „üres” hibát dobott,
    # a szervizes és a képviselő (Ügyfél-árak) sem tudta menteni.
    if (
        not body.work_description.strip()
        and not body.works
        and not body.repair_options
        and not body.materials
    ):
        raise HTTPException(status_code=422, detail={"code": "worksheet.empty"})
    ws.work_description = body.work_description.strip()
    # Szerelő: a mentett érték, annak hiányában a feladat-szintű kiadás
    # (87994b7c) — és a feladatra vissza is szinkronizáljuk.
    ws.technician_name = (body.technician_name or "").strip() or task.technician_name or None
    if ws.technician_name:
        task.technician_name = ws.technician_name
    # Alvállalkozó CÉGNÉL az új szerelő-név automatikusan felkerül a cég
    # névsorára (d8bde9e6) — legközelebb már választható.
    if ws.technician_name:
        _emp = (
            await db.execute(select(Employee).where(Employee.user_id == actor.id))
        ).scalars().first()
        if _emp is not None and _emp.is_company:
            _techs = list(_emp.company_technicians or [])
            if ws.technician_name not in _techs:
                _techs.append(ws.technician_name)
                _emp.company_technicians = _techs[:50]
    works = [w.model_dump() for w in body.works]
    repair_options = [w.model_dump() for w in body.repair_options]
    materials = [m.model_dump() for m in body.materials]
    if preserve_prices and ws.external_service:
        # A munkadíjak/konstrukciók ügyfél-árát a képviselő állítja — a
        # szervizes mentés nem írhatja felül/törölheti (név szerint örökítjük).
        for new_rows, old_rows in ((works, ws.works), (repair_options, ws.repair_options)):
            old_prices_by_name = {
                str(w.get("name", "")).strip().lower(): w.get("price_net")
                for w in (old_rows or [])
                if w.get("price_net") is not None
            }
            for w in new_rows:
                if w.get("price_net") is None:
                    w["price_net"] = old_prices_by_name.get(str(w.get("name", "")).strip().lower())
    if not created and (ws.quote_status or "none") in ("accepted", "declined"):
        # Az ügyfél döntése után a konstrukció-lista ZÁRT: csak a kiválasztott
        # opció maradhat — semmilyen mentés nem hozhatja vissza a többit; a
        # megmaradt sor díjai név szerint frissülhetnek.
        incoming_by_name = {
            str(w.get("name", "")).strip().lower(): w for w in repair_options
        }
        locked = []
        for old in (ws.repair_options or []):
            row = dict(old)
            upd = incoming_by_name.get(str(old.get("name", "")).strip().lower())
            if upd is not None:
                if upd.get("cost_net") is not None:
                    row["cost_net"] = upd["cost_net"]
                if upd.get("price_net") is not None:
                    row["price_net"] = upd["price_net"]
            locked.append(row)
        repair_options = locked
    ws.works = works
    ws.repair_options = repair_options
    if preserve_prices and ws.external_service:
        # Az ügyfél-árakat a KÉPVISELŐ állítja be — a dolgozói (szervizes)
        # mentés nem írhatja felül/törölheti: név szerint átörökítjük.
        old_prices = {
            str(m.get("name", "")).strip().lower(): m.get("price_net")
            for m in (ws.materials or [])
            if m.get("price_net") is not None
        }
        for m in materials:
            if m.get("price_net") is None:
                m["price_net"] = old_prices.get(str(m.get("name", "")).strip().lower())
    ws.materials = materials
    if body.problem_text is not None:
        ws.problem_text = body.problem_text.strip() or None
    if body.solution_text is not None:
        ws.solution_text = body.solution_text.strip() or None
    if body.print_solution is not None:
        ws.print_solution = bool(body.print_solution)
    ws.hours_spent = body.hours_spent
    ws.client_name = (body.client_name or "").strip() or None
    ws.client_location = (body.client_location or "").strip() or None
    # 208. kör: megrendelő / számlázási partner — csak vezetői mentésnél
    if "billing_partner_id" in body.model_fields_set and not preserve_prices:
        if body.billing_partner_id:
            try:
                _bp_id = uuid.UUID(body.billing_partner_id)
            except ValueError:
                raise HTTPException(status_code=422, detail={"code": "partner.not_found"})
            _bp = (await db.execute(select(Partner).where(Partner.id == _bp_id))).scalar_one_or_none()
            if _bp is None:
                raise HTTPException(status_code=404, detail={"code": "partner.not_found"})
            ws.billing_partner_id = _bp.id
        else:
            ws.billing_partner_id = None
    # Karbantartási díj: a MI ügyfél-árunk — KSZ-en a dolgozói (szervizes)
    # mentés nem nyúlhat hozzá, csak a képviselő állítja.
    worker_on_external = preserve_prices and ws.external_service
    if body.maintenance_fee is not None and not worker_on_external:
        ws.maintenance_fee = body.maintenance_fee
    if body.fee_discount is not None and not worker_on_external:
        ws.fee_discount = body.fee_discount
    if body.total_loss is not None:
        ws.total_loss = body.total_loss
    if body.customer_note is not None:
        ws.customer_note = body.customer_note.strip() or None
    if body.public_note is not None:
        ws.public_note = body.public_note.strip() or None
    # Csak KITÖLTÖTT aláírás ír felül — üres/None sosem törli a mentettet,
    # így az újranyitott munkalap mentése nem "tünteti el" az aláírásokat.
    if body.employee_signature:
        ws.employee_signature = _validate_signature(body.employee_signature)
    if body.client_signature:
        # ÚJ ügyfél-aláíráshoz kötelező a begépelt név (azonosítás)
        signer = (body.client_signer_name or "").strip()
        if not signer and not ws.client_signer_name:
            raise HTTPException(
                status_code=422, detail={"code": "worksheet.signer_name_required"}
            )
        ws.client_signature = _validate_signature(body.client_signature)
        if signer:
            ws.client_signer_name = signer
    elif (body.client_signer_name or "").strip():
        ws.client_signer_name = body.client_signer_name.strip()
    # 186. kör: mindkét aláírás megvan → értékelő token (az ügyfél azonnal vagy linkről értékelhet)
    if ws.client_signature is not None and ws.employee_signature is not None and not ws.rating_token:
        ws.rating_token = secrets.token_urlsafe(24)
    await db.flush()
    await record_audit(
        db, actor=actor, action="worksheet.create" if created else "worksheet.update",
        entity_type="worksheet", entity_id=ws.serial, request=request,
    )
    await _sync_worksheet_knowledge(db, task, ws, actor)
    await db.commit()
    await db.refresh(ws)  # az onupdate-es updated_at lejárt attribútum lenne

    # Automatizálás-trigger: "Munkalap aláírva" — amikor MINDKÉT aláírás
    # először kerül fel (tűz-és-felejt).
    if (
        not had_both_signatures
        and ws.employee_signature is not None
        and ws.client_signature is not None
    ):
        try:
            from app.services.wfm.automation import fire_event

            emp = (
                await db.execute(select(Employee).where(Employee.id == task.employee_id))
            ).scalar_one_or_none()
            gep_nev = ""
            if ws.asset_id is not None:
                a = (
                    await db.execute(select(Asset).where(Asset.id == ws.asset_id))
                ).scalar_one_or_none()
                gep_nev = a.name if a else ""
            fire_event("worksheet.signed", {
                "_task_id": str(ws.task_id),
                "sorszam": ws.serial,
                "cim": task.title,
                "dolgozo": f"{emp.last_name} {emp.first_name}" if emp else "",
                "ugyfel": ws.client_name or "",
                "gep_nev": gep_nev,
            })
        except Exception:
            import logging

            logging.getLogger(__name__).warning("worksheet.signed event failed", exc_info=True)

    # A szervizes kitöltötte a javítási konstrukciókat — ajánlat-fázis (ab1c33d7,
    # 123. kör: MINDEN gépnél, nem csak a saját tárgyi gépnél — x-presso jegy
    # b4838bbd). Három csatorna: személyes Telegram az admin/manager/képviselő
    # dolgozóknak, a csoport-esemény (ha be van pipálva a Beállításokban), és az
    # automatizálás-trigger. Saját gépnél belső döntés, ügyfél gépénél kiküldés.
    if (
        not had_repair_options
        and bool(ws.repair_options)
        and (ws.quote_status or "none") == "none"
    ):
        try:
            from app.core.config import get_settings as _gsq
            from app.services.wfm.automation import fire_event as _fire_q
            from app.services.wfm.telegram import notify_event, send_personal

            _a = (
                await db.execute(select(Asset).where(Asset.id == ws.asset_id))
            ).scalar_one_or_none() if ws.asset_id is not None else None
            own = bool(_a is not None and _a.tangible and not _a.customer_owned)
            link = f"{_gsq().frontend_origin.rstrip('/')}/feladatok"
            _emp = (
                await db.execute(select(Employee).where(Employee.id == task.employee_id))
            ).scalar_one_or_none()
            ctx = {
                "sorszam": ws.serial, "cim": task.title,
                "dolgozo": f"{_emp.last_name} {_emp.first_name}" if _emp else "",
                "ugyfel": ws.client_name or "",
                "gep_nev": _a.name if _a else "", "gep_vonalkod": _a.barcode if _a else "",
                "opciok": str(len(ws.repair_options or [])), "sajat_gep": "igen" if own else "nem",
                "link": link,
            }
            deciders = (
                await db.execute(
                    select(Employee)
                    .join(User, User.id == Employee.user_id)
                    .where(
                        User.is_active.is_(True),
                        User.role.in_(("admin", "manager", "uzletkoto")),
                    )
                )
            ).scalars().all()
            gep = f" — {_a.name} ({_a.barcode})" if _a else ""
            if own:
                msg = (
                    f"🔧 SAJÁT gép javítási konstrukciói elkészültek: {ws.serial}{gep}. "
                    f"Válassz és fogadd el belső döntéssel a Feladatok oldalon!\n🔗 {link}"
                )
            else:
                msg = (
                    f"🧾 Ajánlat elkészült: {ws.serial}{gep} · {len(ws.repair_options or [])} konstrukció "
                    f"({ctx['dolgozo']}). Nézd át az árakat és küldd ki az ügyfélnek a Feladatok oldalon!\n🔗 {link}"
                )
            for d_emp in deciders:
                await send_personal(db, d_emp, msg)
            await notify_event(db, "worksheet.quote_ready", ctx)
            _fire_q("worksheet.quote_ready", ctx)
        except Exception:
            import logging

            logging.getLogger(__name__).warning("internal quote notify failed", exc_info=True)

    # KSZ-karbantartás: mindkét aláírás megvan és nincs kedvezmény → a díjról
    # automatikusan számla készül és e-mailben kimegy az ügyfélnek a
    # munkalap-példánnyal együtt (best-effort, egyszer).
    await _maybe_autoinvoice_maintenance(db, task, ws, actor, request)
    return ws


async def _maybe_autoinvoice_maintenance(
    db: AsyncSession, task: Task, ws: Worksheet, actor: User, request: Request
) -> None:
    """A karbantartási díj automatikus kiszámlázása a KSZ-munkalap mindkét
    aláírása UTÁN — ha van díj, nincs kedvezmény, és még nem történt meg.
    Hibája sosem akasztja meg a munkalap mentését."""
    if not (
        ws.external_service
        and (ws.maintenance_fee or 0) > 0
        and not ws.fee_discount
        and ws.employee_signature
        and ws.client_signature
        and ws.billingo_document_id is None
        and ws.asset_id is not None
    ):
        return
    try:
        from app.models import Asset

        asset = (
            await db.execute(select(Asset).where(Asset.id == ws.asset_id))
        ).scalar_one_or_none()
        if asset is None or asset.partner_id is None:
            return
        partner = (
            await db.execute(select(Partner).where(Partner.id == asset.partner_id))
        ).scalar_one_or_none()
        if partner is None:
            return

        from app.services.wfm.invoicing import create_maintenance_invoice

        try:
            doc_id, mode, due = await create_maintenance_invoice(
                db, partner,
                serial=ws.serial,
                asset_label=f"{asset.name} ({asset.barcode})",
                amount_net=float(ws.maintenance_fee),
            )
        except ValueError:
            return  # Billingó nincs beállítva — kihagyjuk, nincs jelölés
        ws.billingo_document_id = doc_id

        # E-mail az ügyfélnek: munkalap (ügyfél-példány) + számla-értesítés.
        if partner.contact_email:
            try:
                pdf, serial = await _build_worksheet_pdf(db, task, "customer")
                smtp = await load_smtp_config(db)
                if smtp is not None:
                    sent = await send_email(
                        smtp, partner.contact_email,
                        f"Karbantartás elvégezve — {serial}",
                        (
                            "Tisztelt Partnerünk!\n\n"
                            f"A(z) {asset.name} ({asset.barcode}) gép karbantartása "
                            "elkészült; a munkalapot mellékeljük. A karbantartási "
                            f"díjról ({ws.maintenance_fee:.0f} Ft + ÁFA) "
                            f"{'díjbekérőt' if mode == 'proforma' else 'számlát'} "
                            f"állítottunk ki, fizetési határidő: {due.isoformat()}.\n\n"
                            + "".join(line + "\n" for line in _rating_lines(ws))
                            + "Üdvözlettel"
                        ),
                        attachments=[(f"{serial}.pdf", pdf, "application", "pdf")],
                    )
                    if sent:
                        ws.invoice_sent_at = datetime.now(UTC)
            except Exception:
                import logging

                logging.getLogger(__name__).warning(
                    "maintenance invoice email failed", exc_info=True
                )
        await record_audit(
            db, actor=actor, action="worksheet.autoinvoice", entity_type="worksheet",
            entity_id=ws.serial,
            detail={"document_id": doc_id, "amount_net": ws.maintenance_fee,
                    "partner": partner.name},
            request=request,
        )
        await db.commit()
    except Exception:
        import logging

        logging.getLogger(__name__).warning("maintenance autoinvoice failed", exc_info=True)


# ─── Helpers ─────────────────────────────────────────────────────────────────


async def _comments_map(
    db: AsyncSession, task_ids: list[uuid.UUID]
) -> dict[uuid.UUID, list[CommentOut]]:
    if not task_ids:
        return {}
    rows = (
        await db.execute(
            select(TaskComment, User.display_name)
            .outerjoin(User, User.id == TaskComment.author_user_id)
            .where(TaskComment.task_id.in_(task_ids))
            .order_by(TaskComment.created_at)
        )
    ).all()
    out: dict[uuid.UUID, list[CommentOut]] = {}
    for c, author in rows:
        out.setdefault(c.task_id, []).append(
            CommentOut(id=str(c.id), author_name=author, text=c.text, created_at=c.created_at)
        )
    return out


async def _photo_rule(db: AsyncSession) -> tuple[str, int]:
    """Fotó-kötelezettség szabálya a munkalap-beállításból: (policy, min)."""
    from app.models import WorksheetSettings

    row = (
        await db.execute(
            select(WorksheetSettings.photo_policy, WorksheetSettings.photo_min)
            .where(WorksheetSettings.id == 1)
        )
    ).first()
    if row is None:
        return "none", 1
    return (row[0] or "none"), int(row[1] or 1)


def _photos_needed(rule: tuple[str, int], task: Task, has_asset: bool, photo_count: int) -> int:
    """Hány fotó hiányzik még a lezáráshoz (0 = zárható). none → 0; service →
    csak gépes vagy szervizjegyből készült feladatnál; all → mindegyiknél."""
    policy, minimum = rule
    if policy == "none":
        return 0
    if policy == "service" and not (has_asset or task.service_ticket_id is not None):
        return 0
    return max(minimum - photo_count, 0)


async def _photos_needed_for_task(db: AsyncSession, task: Task) -> int:
    from app.models import WorksheetPhoto

    rule = await _photo_rule(db)
    if rule[0] == "none":
        return 0
    ws = await _get_worksheet(db, task.id)
    count = 0
    if ws is not None:
        count = (
            await db.execute(
                select(sa_func.count()).select_from(WorksheetPhoto)
                .where(WorksheetPhoto.worksheet_id == ws.id)
            )
        ).scalar_one()
    return _photos_needed(rule, task, bool(ws is not None and ws.asset_id), int(count))


async def _tasks_out(db: AsyncSession, tasks: list[Task]) -> list[TaskOut]:
    emp_rows = (
        await db.execute(
            select(Employee.id, Employee.last_name, Employee.first_name).where(
                Employee.id.in_({t.employee_id for t in tasks})
            )
        )
    ).all()
    names = {eid: f"{ln} {fn}" for eid, ln, fn in emp_rows}
    # segítők (136. kör)
    from app.models import TaskHelper as _TaskHelper

    helper_rows = (
        await db.execute(
            select(_TaskHelper.task_id, Employee.id, Employee.last_name, Employee.first_name)
            .join(Employee, Employee.id == _TaskHelper.employee_id)
            .where(_TaskHelper.task_id.in_([t.id for t in tasks]))
            .order_by(Employee.last_name, Employee.first_name)
        )
    ).all()
    helpers_by_task: dict[uuid.UUID, list[dict]] = {}
    for tid, eid, ln, fn in helper_rows:
        helpers_by_task.setdefault(tid, []).append({"employee_id": str(eid), "name": f"{ln} {fn}"})
    skill_rows = (
        await db.execute(
            select(Skill.id, Skill.name).where(
                Skill.id.in_({t.required_skill_id for t in tasks if t.required_skill_id})
            )
        )
    ).all()
    skills = {sid: name for sid, name in skill_rows}
    comments = await _comments_map(db, [t.id for t in tasks])
    ws_rows = (
        await db.execute(
            select(
                Worksheet.task_id, Worksheet.serial, Worksheet.work_description,
                Worksheet.external_service, Worksheet.asset_id,
                Worksheet.total_loss, Worksheet.onsite, Worksheet.loaner_barcode,
                Worksheet.client_name,
            ).where(Worksheet.task_id.in_([t.id for t in tasks]))
        )
    ).all()
    worksheet_serials = {r[0]: r[1] for r in ws_rows}
    worksheet_done = {r[0]: bool((r[2] or "").strip()) for r in ws_rows}
    worksheet_external = {r[0]: r[3] for r in ws_rows}
    worksheet_total_loss = {r[0]: bool(r[5]) for r in ws_rows}
    worksheet_onsite = {r[0]: bool(r[6]) for r in ws_rows}
    worksheet_loaner = {r[0]: r[7] for r in ws_rows}
    ws_clients = {r[0]: r[8] for r in ws_rows}
    ws_asset_ids = {r[0]: r[4] for r in ws_rows if r[4]}
    task_assets: dict[uuid.UUID, dict] = {}
    if ws_asset_ids:
        asset_rows = (
            await db.execute(
                select(Asset, Partner.name, Partner.visit_window)
                .outerjoin(Partner, Partner.id == Asset.partner_id)
                .where(Asset.id.in_(set(ws_asset_ids.values())))
            )
        ).all()
        by_id = {
            a.id: {
                "name": a.name,
                "barcode": a.barcode,
                "serial_number": a.serial_number,
                "category": a.category,
                "partner_name": pname,
                "partner_id": str(a.partner_id) if a.partner_id else None,
                "partner_visit_window": pwindow,
                "counter": a.counter,
                "maintenance_fee": a.maintenance_fee,
                # 168. kör: gépcsere leolvashatatlan számlálóval — a szerviz rögzíti
                "swap_counter_pending": bool(isinstance(a.swap_pending, dict) and a.swap_pending.get("counter_pending")),
            }
            for a, pname, pwindow in asset_rows
        }
        task_assets = {
            tid: by_id[aid] for tid, aid in ws_asset_ids.items() if aid in by_id
        }
    # Átvételi fotók a feladathoz (a szerelő is látja a gép állapotát) +
    # a szervizes munkalap-fotói.
    intake_photo_ids: dict[uuid.UUID, list[str]] = {}
    intake_map = {t.id: t.intake_id for t in tasks if t.intake_id}
    if intake_map:
        from app.models import IntakePhoto

        ip_rows = (
            await db.execute(
                select(IntakePhoto.id, IntakePhoto.intake_id)
                .where(IntakePhoto.intake_id.in_(set(intake_map.values())))
                .order_by(IntakePhoto.created_at)
            )
        ).all()
        by_intake: dict[uuid.UUID, list[str]] = {}
        for pid, iid in ip_rows:
            by_intake.setdefault(iid, []).append(str(pid))
        intake_photo_ids = {
            tid: by_intake.get(iid, []) for tid, iid in intake_map.items()
        }
    ws_photo_ids: dict[uuid.UUID, list[str]] = {}
    photo_rule = await _photo_rule(db)
    if ws_rows:
        from app.models import WorksheetPhoto

        ws_id_rows = (
            await db.execute(
                select(Worksheet.id, Worksheet.task_id)
                .where(Worksheet.task_id.in_([t.id for t in tasks]))
            )
        ).all()
        wsid_to_task = {wsid: tid for wsid, tid in ws_id_rows}
        wp_rows = (
            await db.execute(
                select(WorksheetPhoto.id, WorksheetPhoto.worksheet_id)
                .where(WorksheetPhoto.worksheet_id.in_(set(wsid_to_task)))
                .order_by(WorksheetPhoto.created_at)
            )
        ).all()
        for pid, wsid in wp_rows:
            tid = wsid_to_task.get(wsid)
            if tid is not None:
                ws_photo_ids.setdefault(tid, []).append(str(pid))
    # Szervizjegyből kiosztott feladatoknál a jegy képei is átjönnek — a
    # kolléga jogosultság nélkül is látja őket a saját feladat-nézetében.
    ticket_imgs: dict[uuid.UUID, list[str]] = {}
    ticket_map = {t.id: t.service_ticket_id for t in tasks if t.service_ticket_id}
    if ticket_map:
        from app.models import TicketAttachment

        att_rows = (
            await db.execute(
                select(TicketAttachment.id, TicketAttachment.ticket_id)
                .where(TicketAttachment.ticket_id.in_(set(ticket_map.values())))
                .order_by(TicketAttachment.created_at)
            )
        ).all()
        by_ticket: dict[uuid.UUID, list[str]] = {}
        for aid, tkid in att_rows:
            by_ticket.setdefault(tkid, []).append(str(aid))
        ticket_imgs = {
            tid: by_ticket.get(tkid, []) for tid, tkid in ticket_map.items()
        }
    return [
        TaskOut(
            id=str(t.id),
            title=t.title,
            description=t.description,
            employee_id=str(t.employee_id),
            employee_name=names.get(t.employee_id),
            helpers=helpers_by_task.get(t.id, []),
            due_date=t.due_date,
            required_skill=(
                {"id": t.required_skill_id, "name": skills[t.required_skill_id]}
                if t.required_skill_id and t.required_skill_id in skills
                else None
            ),
            status=t.status,
            comments=comments.get(t.id, []),
            created_at=t.created_at,
            worksheet_serial=worksheet_serials.get(t.id),
            worksheet_completed=worksheet_done.get(t.id, False),
            worksheet_external=worksheet_external.get(t.id, False),
            worksheet_total_loss=worksheet_total_loss.get(t.id, False),
            worksheet_onsite=worksheet_onsite.get(t.id, False),
            worksheet_loaner=worksheet_loaner.get(t.id),
            asset=task_assets.get(t.id),
            client_name=ws_clients.get(t.id),
            ticket_images=ticket_imgs.get(t.id, []),
            completed_at=t.completed_at,
            completed_by_name=t.completed_by_name,
            technician_name=t.technician_name,
            intake_id=str(t.intake_id) if t.intake_id else None,
        visit_window=t.visit_window,
        reschedule_note=t.reschedule_note,
            carry_over_count=t.carry_over_count or 0,
            original_due_date=t.original_due_date,
            rework=bool(t.rework),
            rework_of_task_id=str(t.rework_of_task_id) if t.rework_of_task_id else None,
            reschedule_request_note=t.reschedule_request_note,
            reschedule_request_date=t.reschedule_request_date,
            reschedule_requested_at=t.reschedule_requested_at,
            intake_photos=intake_photo_ids.get(t.id, []),
            worksheet_photos=ws_photo_ids.get(t.id, []),
            photos_needed=_photos_needed(
                photo_rule, t, bool(ws_asset_ids.get(t.id)), len(ws_photo_ids.get(t.id, []))
            ),
        )
        for t in tasks
    ]


async def _get_task_or_404(db: AsyncSession, task_id: str) -> Task:
    try:
        tid = uuid.UUID(task_id)
    except ValueError:
        raise HTTPException(status_code=404, detail={"code": "tasks.not_found"})
    task = (await db.execute(select(Task).where(Task.id == tid))).scalar_one_or_none()
    if task is None:
        raise HTTPException(status_code=404, detail={"code": "tasks.not_found"})
    return task


# ─── Manager endpoints ───────────────────────────────────────────────────────


@router.get("", response_model=list[TaskOut])
async def list_tasks(
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    status: str | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_perm("tasks")),
):
    query = select(Task).order_by(Task.due_date.desc(), Task.created_at.desc())
    if date_from:
        query = query.where(Task.due_date >= date_from)
    if date_to:
        query = query.where(Task.due_date <= date_to)
    if status:
        if status not in ALL_STATUSES:
            raise HTTPException(status_code=422, detail={"code": "tasks.bad_status"})
        query = query.where(Task.status == status)
    tasks = list((await db.execute(query.limit(500))).scalars())
    return await _tasks_out(db, tasks)


@router.post("", response_model=TaskOut, status_code=201)
async def create_task(
    body: TaskCreateBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_perm("tasks")),
):
    ai_reason: str | None = None
    employee_id_str = body.employee_id

    # Dolgozó nélkül érkező feladat: az AI jelöli ki a legalkalmasabbat
    # (skill + aznapi beosztás + szabadság + terhelés alapján).
    if employee_id_str is None:
        try:
            suggestion = await suggest_assignee(
                db,
                title=body.title.strip(),
                description=body.description,
                due_date=body.due_date,
                required_skill_id=body.required_skill_id,
            )
        except ValueError as exc:
            code = str(exc)
            if code == "ai_not_configured":
                raise HTTPException(
                    status_code=422, detail={"code": "settings.ai_not_configured"}
                )
            if code == "no_candidates":
                raise HTTPException(status_code=422, detail={"code": "tasks.no_candidates"})
            raise HTTPException(status_code=502, detail={"code": "tasks.ai_suggest_failed"})
        except Exception:
            raise HTTPException(status_code=502, detail={"code": "tasks.ai_suggest_failed"})
        employee_id_str = suggestion["employee_id"]
        ai_reason = suggestion["reason"]

    try:
        emp_id = uuid.UUID(employee_id_str)
    except ValueError:
        raise HTTPException(status_code=422, detail={"code": "tasks.bad_employee"})
    emp = (
        await db.execute(
            select(Employee).where(Employee.id == emp_id, Employee.status == "active")
        )
    ).scalar_one_or_none()
    if emp is None:
        raise HTTPException(status_code=422, detail={"code": "tasks.bad_employee"})

    intake_uuid: uuid.UUID | None = None
    if body.intake_id:
        try:
            intake_uuid = uuid.UUID(body.intake_id)
        except ValueError:
            intake_uuid = None
    # 208. kör (0c251826): egy átvételhez EGY munkalap — ha a Feladatok oldal az
    # ?intake= paraméterrel újra megnyílt (frissítés, vissza-gomb), ne készüljön
    # második KSZ ugyanarra az elismervényre.
    if intake_uuid is not None:
        _dup = (await db.execute(select(Task).where(Task.intake_id == intake_uuid))).scalars().first()
        if _dup is not None:
            _dup_ws = await _get_worksheet(db, _dup.id)
            raise HTTPException(status_code=409, detail={
                "code": "tasks.intake_has_task",
                "message": (
                    "Ehhez az átvételhez már van munkalap"
                    + (f" ({_dup_ws.serial})" if _dup_ws else "")
                    + " — nem állítható ki még egyszer."
                ),
                "task_id": str(_dup.id),
            })
    task = Task(
        title=body.title.strip(),
        description=body.description,
        employee_id=emp_id,
        due_date=body.due_date,
        required_skill_id=body.required_skill_id,
        intake_id=intake_uuid,
        created_by=actor.id,
        rework=bool(body.rework or body.rework_of_task_id),
        rework_of_task_id=_uuid_or_none(body.rework_of_task_id),
    )
    db.add(task)
    await db.flush()
    if body.helper_employee_ids:
        from app.services.wfm.task_team import parse_helper_ids, set_helpers

        await set_helpers(db, task, await parse_helper_ids(db, body.helper_employee_ids, task.employee_id) or [])

    # A munkalap tárgy-gépe (opcionális): a karbantartási díj alapértéke és
    # az auto-számlázás partnere ebből jön.
    ws_asset = None
    if body.asset_id:
        from app.models import Asset

        try:
            aid = uuid.UUID(body.asset_id)
        except ValueError:
            raise HTTPException(status_code=404, detail={"code": "asset.not_found"})
        ws_asset = (
            await db.execute(select(Asset).where(Asset.id == aid))
        ).scalar_one_or_none()
        if ws_asset is None:
            raise HTTPException(status_code=404, detail={"code": "asset.not_found"})

    # A feladattal együtt azonnal kiáll az online munkalap (ML-sorszámmal);
    # az elvégzett munkát/anyagokat/aláírást a dolgozó tölti ki később.
    # Tárgyi eszköz gépnél a "tulajdonos" MI vagyunk (ab1c33d7): az
    # ügyfél-mezők automatikusan az X-Presso adataival töltődnek.
    client_name = (body.client_name or "").strip() or None
    if client_name is None and ws_asset is not None and ws_asset.tangible and not ws_asset.customer_owned:
        client_name = "X-Presso Coffee Kft."
    ws = Worksheet(
        task_id=task.id,
        serial=await _next_worksheet_serial(db, body.external_service),
        external_service=body.external_service,
        onsite=body.onsite,
        asset_id=ws_asset.id if ws_asset else None,
        maintenance_fee=ws_asset.maintenance_fee if ws_asset else None,
        work_description="",
        materials=[],
        client_name=client_name,
        client_location=(body.client_location or "").strip() or None,
        created_by=actor.id,
    )
    db.add(ws)
    await db.flush()

    await record_audit(
        db, actor=actor, action="task.create", entity_type="task",
        entity_id=str(task.id),
        detail={"worksheet": ws.serial, "ai_assigned": ai_reason is not None},
        request=request,
    )
    await db.commit()

    # Személyes Telegram-értesítés a kiosztott dolgozónak (best-effort).
    await _notify_assignee(db, task, emp, ws.serial)

    out = (await _tasks_out(db, [task]))[0]
    out.ai_reason = ai_reason
    return out


async def _notify_assignee(db: AsyncSession, task: Task, emp: Employee, serial: str | None) -> None:
    """Privát Telegram a dolgozónak az új/átosztott feladatáról — ha
    összekapcsolta magát a bottal. Hibája sosem akasztja meg a mentést."""
    try:
        from app.services.wfm.telegram import send_personal

        parts = [f"📋 Új feladat: {task.title}"]
        if serial:
            parts.append(f"munkalap: {serial}")
        if task.due_date:
            parts.append(f"határidő: {task.due_date.isoformat()}")
        from app.core.config import get_settings as _gs

        link = f"{_gs().frontend_origin.rstrip('/')}/feladataim?task={task.id}"
        await send_personal(db, emp, " · ".join(parts) + chr(10) + f"🔗 {link}")
    except Exception:
        import logging

        logging.getLogger(__name__).warning("task assign notify failed", exc_info=True)
    # Automatizálás-trigger: "Feladat kiosztva" (tűz-és-felejt).
    try:
        from app.services.wfm.automation import fire_event

        gep_nev = gep_vonalkod = ""
        ws = await _get_worksheet(db, task.id)
        if ws is not None and ws.asset_id is not None:
            a = (
                await db.execute(select(Asset).where(Asset.id == ws.asset_id))
            ).scalar_one_or_none()
            if a is not None:
                gep_nev, gep_vonalkod = a.name, a.barcode or ""
        fire_event("task.assigned", {
            "_task_id": str(task.id),
            "cim": task.title,
            "dolgozo": f"{emp.last_name} {emp.first_name}",
            "hatarido": task.due_date.isoformat() if task.due_date else "",
            "sorszam": serial or "",
            "ugyfel": (ws.client_name if ws else None) or "",
            "gep_nev": gep_nev,
            "gep_vonalkod": gep_vonalkod,
        })
    except Exception:
        import logging

        logging.getLogger(__name__).warning("task.assigned event failed", exc_info=True)


class HandoffExternalBody(BaseModel):
    employee_id: str  # külsős szervizes vagy alvállalkozó cég (is_contractor / is_company)
    note: str | None = Field(default=None, max_length=1000)
    due_date: date | None = None
    close_original: bool = True


@router.post("/{task_id}/handoff-external", response_model=TaskOut, status_code=201)
async def handoff_external(
    task_id: str,
    body: HandoffExternalBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_perm("tasks")),
):
    """190. kör: nyitott BELSŐ munkalap átadása külső szerviznek egy gombbal —
    új KSZ-feladat a kiválasztott szervizesnek ugyanazzal a géppel, hiba-
    leírással és fotókkal; az eredeti feladat lezárul hivatkozással."""
    from app.models import WorksheetPhoto

    try:
        tid = uuid.UUID(task_id)
    except ValueError:
        raise HTTPException(status_code=404, detail={"code": "tasks.not_found"})
    task = (await db.execute(select(Task).where(Task.id == tid))).scalar_one_or_none()
    if task is None:
        raise HTTPException(status_code=404, detail={"code": "tasks.not_found"})
    ws = await _get_worksheet(db, task.id)
    if ws is None or ws.external_service:
        raise HTTPException(status_code=422, detail={"code": "tasks.handoff_not_internal"})
    if task.status == "done":
        raise HTTPException(status_code=422, detail={"code": "tasks.handoff_closed"})
    try:
        emp_id = uuid.UUID(body.employee_id)
    except ValueError:
        raise HTTPException(status_code=422, detail={"code": "tasks.bad_employee"})
    emp = (await db.execute(select(Employee).where(Employee.id == emp_id, Employee.status == "active"))).scalar_one_or_none()
    if emp is None:
        raise HTTPException(status_code=422, detail={"code": "tasks.bad_employee"})
    if not (emp.is_contractor or getattr(emp, "is_company", False)):
        raise HTTPException(status_code=422, detail={"code": "tasks.handoff_not_contractor"})

    note = (body.note or "").strip()
    desc_parts = [p for p in [task.description, ws.problem_text, note] if p and p.strip()]
    desc_parts.append(f"Belső munkalapból átadva: {ws.serial}")
    new_task = Task(
        title=task.title, description="\n\n".join(desc_parts)[:4000], employee_id=emp.id,
        due_date=body.due_date or max(task.due_date, date.today()), required_skill_id=task.required_skill_id,
        intake_id=task.intake_id, created_by=actor.id,
    )
    db.add(new_task)
    await db.flush()
    new_ws = Worksheet(
        task_id=new_task.id, serial=await _next_worksheet_serial(db, True), external_service=True, onsite=False,
        asset_id=ws.asset_id, maintenance_fee=ws.maintenance_fee, work_description="", materials=[],
        client_name=ws.client_name, client_location=ws.client_location, problem_text=ws.problem_text,
        public_note=ws.public_note, created_by=actor.id,
    )
    db.add(new_ws)
    await db.flush()
    photos = (await db.execute(select(WorksheetPhoto).where(WorksheetPhoto.worksheet_id == ws.id))).scalars().all()
    for ph in photos:
        db.add(WorksheetPhoto(worksheet_id=new_ws.id, image=ph.image, mime=ph.mime))
    if body.close_original:
        task.status = "done"
        task.completed_at = datetime.now(UTC)
        task.completed_by_name = actor.display_name
        ws.solution_text = ((ws.solution_text or "").rstrip() + f"\nÁtadva külső szerviznek: {new_ws.serial}").strip()
    await record_audit(
        db, actor=actor, action="task.handoff_external", entity_type="task", entity_id=str(task.id),
        detail={"from": ws.serial, "to": new_ws.serial, "employee": f"{emp.last_name} {emp.first_name}".strip(),
                "photos": len(photos), "closed": body.close_original}, request=request,
    )
    await db.commit()
    await _notify_assignee(db, new_task, emp, new_ws.serial)
    return (await _tasks_out(db, [new_task]))[0]


@router.patch("/{task_id}", response_model=TaskOut)
async def update_task(
    task_id: str,
    body: TaskPatchBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_perm("tasks")),
):
    task = await _get_task_or_404(db, task_id)
    data = body.model_dump(exclude_unset=True)
    if "rework_of_task_id" in data:
        data["rework_of_task_id"] = _uuid_or_none(data["rework_of_task_id"])
        if data["rework_of_task_id"] is not None:
            data["rework"] = True
    save_window = bool(data.pop("save_window_for_partner", False))
    note = (data.pop("reschedule_note", None) or "").strip()
    if "due_date" in data and data["due_date"] is not None and data["due_date"] != task.due_date:
        # Átütemezés: indok nélkül nem mehet (700ab5b2) — a naplóba és a feladatra kerül
        if len(note) < 3:
            raise HTTPException(status_code=422, detail={"code": "tasks.reschedule_note_required"})
        data["reschedule_note"] = f"{task.due_date.isoformat()} → {data['due_date'].isoformat()}: {note}"[:512]
        # Az új határidő a szerelő függő kérését is lezárja (elfogadás)
        if task.reschedule_request_note:
            db.add(TaskComment(
                task_id=task.id, author_user_id=actor.id,
                text=f"✅ Átütemezés elfogadva: {data['due_date'].isoformat()}",
            ))
            data["reschedule_request_note"] = None
            data["reschedule_request_date"] = None
            data["reschedule_requested_at"] = None
    if "visit_window" in data:
        data["visit_window"] = (data["visit_window"] or "").strip() or None
        if save_window:
            _ws_w = await _get_worksheet(db, task.id)
            if _ws_w is not None and _ws_w.asset_id is not None:
                _asset_w = (await db.execute(select(Asset).where(Asset.id == _ws_w.asset_id))).scalar_one_or_none()
                if _asset_w is not None and _asset_w.partner_id is not None:
                    _p = (await db.execute(select(Partner).where(Partner.id == _asset_w.partner_id))).scalar_one_or_none()
                    if _p is not None:
                        _p.visit_window = data["visit_window"]
    if "status" in data and data["status"] not in ALL_STATUSES:
        raise HTTPException(status_code=422, detail={"code": "tasks.bad_status"})
    helper_raw = data.pop("helper_employee_ids", None)
    if "employee_id" in data:
        try:
            data["employee_id"] = uuid.UUID(data["employee_id"])
        except ValueError:
            raise HTTPException(status_code=422, detail={"code": "tasks.bad_employee"})
    reassigned_to = (
        data["employee_id"]
        if "employee_id" in data and data["employee_id"] != task.employee_id
        else None
    )
    for key, value in data.items():
        setattr(task, key, value)
    if helper_raw is not None or reassigned_to is not None:
        from app.services.wfm.task_team import helper_ids as _helper_ids, parse_helper_ids, set_helpers

        new_ids = await parse_helper_ids(db, helper_raw, task.employee_id)
        if new_ids is None:
            new_ids = await _helper_ids(db, task.id)  # átosztásnál az új felelős kikerül a segítők közül
        await set_helpers(db, task, new_ids)
        data["helper_employee_ids"] = [str(i) for i in new_ids]
    # Elvegzes pillanatkepe: ki es mikor zarta le (ujranyitasnal torlodik).
    if data.get("status") == "done" and task.completed_at is None:
        task.completed_at = datetime.now(UTC)
    if data.get("status") == "done":
        await _release_asset_after_service(db, task, actor, request)
        task.completed_by_name = actor.display_name
        from app.api.worktime import stop_timers_for_task
        await stop_timers_for_task(db, task.id)
    elif data.get("status") in ("open", "needs_more_work"):
        task.completed_at = None
        task.completed_by_name = None
    await record_audit(
        db, actor=actor, action="task.update", entity_type="task",
        entity_id=str(task.id), detail={"fields": sorted(data)}, request=request,
    )
    await db.commit()

    if reassigned_to is not None:
        new_emp = (
            await db.execute(select(Employee).where(Employee.id == reassigned_to))
        ).scalar_one_or_none()
        if new_emp is not None:
            ws = (
                await db.execute(select(Worksheet).where(Worksheet.task_id == task.id))
            ).scalar_one_or_none()
            await _notify_assignee(db, task, new_emp, ws.serial if ws else None)
    return (await _tasks_out(db, [task]))[0]


@router.delete("/{task_id}")
async def delete_task(
    task_id: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_perm("tasks")),
):
    task = await _get_task_or_404(db, task_id)
    await db.delete(task)
    await record_audit(
        db, actor=actor, action="task.delete", entity_type="task",
        entity_id=str(task.id), request=request,
    )
    await db.commit()
    return {"ok": True}


STATUS_LABELS_HU = {
    "open": "Nyitott",
    "done": "Befejezett",
    "needs_more_work": "További munkát igényel",
}


@router.get("/{task_id}/worksheet", response_model=WorksheetOut)
async def get_task_worksheet(
    task_id: str,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_perm("tasks")),
):
    task = await _get_task_or_404(db, task_id)
    ws = await _get_worksheet(db, task.id)
    if ws is None:
        raise HTTPException(status_code=404, detail={"code": "worksheet.not_found"})
    _bp = await _billing_partner(db, ws)
    out = _worksheet_out(
        ws, suggested_email=await _suggest_quote_email(db, ws), used_parts=await _used_parts(db, ws),
        billing_partner_name=_bp.name if _bp else None,
    )
    from app.services.wfm.license import module_enabled

    if await module_enabled(db, "worktime"):
        from app.api.worktime import timer_summary_for_worksheet

        out.timer = await timer_summary_for_worksheet(db, ws.id)
    return out


@router.put("/{task_id}/worksheet", response_model=WorksheetOut)
async def manager_upsert_worksheet(
    task_id: str,
    body: WorksheetBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_perm("tasks")),
):
    """Vezetői kitöltés/javítás — ugyanaz a folyamat, mint a dolgozói."""
    task = await _get_task_or_404(db, task_id)
    ws = await _upsert_worksheet(db, task, body, actor, request)
    return _worksheet_out(ws, used_parts=await _used_parts(db, ws))


async def _sync_worksheet_knowledge(db: AsyncSession, task: Task, ws: Worksheet, actor: User) -> None:
    """Tudástár a munkalapból (687f2352): ha van megoldás, a hibaleírás +
    megoldás + munkák + cserélt alkatrészek egy KnowledgeEntry-be kerülnek a
    géptípushoz (frissítés ugyanarra a munkalapra, nem duplikál)."""
    if not (ws.solution_text or "").strip():
        return
    from app.models import Asset, KnowledgeEntry
    from app.services.wfm.kb_auto import machine_label as _ml

    label = ""
    if ws.asset_id is not None:
        a = (await db.execute(select(Asset).where(Asset.id == ws.asset_id))).scalar_one_or_none()
        if a is not None:
            label = _ml(a.manufacturer, a.name)
    if not label:
        label = (task.title or "Általános")[:120]
    marker = f"[Munkalap {ws.serial}]"
    problem = (ws.problem_text or "").strip()
    title = (problem.splitlines()[0] if problem else task.title or ws.serial)[:120]
    parts_lines = []
    try:
        for u in await _used_parts(db, ws):
            parts_lines.append(f"- {u.name} ({u.sku}) × {u.quantity:g} {u.unit}" + (f", gy.sz. {u.serial_no}" if u.serial_no else ""))
    except Exception:  # pragma: no cover
        parts_lines = []
    for m in (ws.materials or []):
        if m.get("name"):
            parts_lines.append(f"- {m['name']} × {m.get('qty', '')} {m.get('unit', '')}".rstrip())
    works_lines = [f"- {w.get('name')}" for w in (ws.works or []) if w.get("name")]
    content = marker + "\n"
    if problem:
        content += f"Hiba leírása: {problem}\n"
    content += f"Megoldás: {ws.solution_text.strip()}\n"
    if works_lines:
        content += "Elvégzett munkák:\n" + "\n".join(works_lines) + "\n"
    if parts_lines:
        content += "Cserélt / felhasznált alkatrészek:\n" + "\n".join(parts_lines) + "\n"
    existing = (
        await db.execute(select(KnowledgeEntry).where(KnowledgeEntry.content.like(f"{marker}%")))
    ).scalars().first()
    if existing is None:
        db.add(KnowledgeEntry(
            machine_label=label[:256], title=title, content=content[:20000], source="manual",
            created_by=actor.id, created_by_name=actor.display_name,
        ))
    else:
        existing.machine_label = label[:256]
        existing.title = title
        existing.content = content[:20000]


async def _build_worksheet_pdf(
    db: AsyncSession, task: Task, variant: str = "internal"
) -> tuple[bytes, str]:
    """A munkalap PDF-jét állítja elő — (pdf_bytes, sorszám). 404, ha nincs ML.

    Külső szervizes (KSZ) munkalapnál két példány van:
    - internal: a szerviz visszaigazolása a NETTÓ költségekkel — csak belső;
    - customer: a "-1"-es ügyfél-példány a MI szerviz-árainkkal (a költségek
      nem szerepelnek rajta)."""
    ws = await _get_worksheet(db, task.id)
    if ws is None:
        raise HTTPException(status_code=404, detail={"code": "worksheet.not_found"})

    emp = (
        await db.execute(select(Employee).where(Employee.id == task.employee_id))
    ).scalar_one_or_none()
    comments = (await _comments_map(db, [task.id])).get(task.id, [])

    serial = ws.serial
    title = "HELYSZÍNI MUNKALAP" if ws.onsite and not ws.external_service else None
    price_column = None
    materials = list(ws.materials or [])
    # Beépített alkatrészek (alkatrész-raktár): tételként, árral — sima
    # munkalapon emiatt megjelenik az ár-oszlop (a mi ügyfél-árunk).
    used_parts = used_parts_as_materials(await _used_parts(db, ws))
    materials += used_parts
    if used_parts and not ws.external_service and any(u.get("price_net") is not None for u in used_parts):
        price_column = {"field": "price_net", "label": "Ár (Ft, nettó)"}
    # Tételes munkadíjak: belső példányon a szerviz költsége (cost_net),
    # ügyfél-példányon KIZÁRÓLAG a mi áraink (price_net) — a cost_net-et
    # lehúzzuk, hogy véletlenül se kerülhessen az ügyfél elé.
    works = list(ws.works or [])
    repair_options = list(ws.repair_options or [])
    works_price_field = "price_net"
    works_price_label = "Munkadíj (Ft, nettó)"
    if ws.external_service:
        if variant == "customer":
            works = [
                {k: v for k, v in w.items() if k != "cost_net"} for w in works
            ]
            repair_options = [
                {k: v for k, v in w.items() if k != "cost_net"} for w in repair_options
            ]
        else:
            works_price_field = "cost_net"
            works_price_label = "Munkadíj — nettó költség (Ft)"
    if ws.external_service:
        if variant == "customer":
            serial = f"{ws.serial}-1"
            title = "SZERVIZ MUNKALAP"
            price_column = {"field": "price_net", "label": "Ár (Ft, nettó)"}
            # az ügyfél-példányra a belső költség SOSEM kerülhet rá
            materials = [
                {k: v for k, v in m.items() if k != "cost_net"} for m in materials
            ]
        else:
            title = "KÜLSŐ SZERVIZ MUNKALAP (belső példány)"
            price_column = {"field": "cost_net", "label": "Nettó költség (Ft)"}
        # Karbantartási díj sora (mindkét példányon): kedvezménynél elengedve.
        if ws.fee_discount:
            materials.append({"name": "Karbantartási díj — Kedvezmény",
                              "qty": "1", "unit": "alkalom"})
        elif (ws.maintenance_fee or 0) > 0:
            fee_row = {"name": "Karbantartási díj", "qty": "1", "unit": "alkalom"}
            if variant == "customer":
                fee_row["price_net"] = ws.maintenance_fee
            elif variant == "worker":
                pass  # a szervizes példányán az összeg (a mi árunk) nem szerepel
            else:
                fee_row["name"] = f"Karbantartási díj — {ws.maintenance_fee:.0f} Ft (nettó)"
            materials.append(fee_row)

    # Az ügyfél-példányra a szervizes BELSŐ leírása és a belső kommentek nem
    # kerülnek rá — helyettük a képviselő ügyfél-megjegyzése (ha van).
    work_description = ws.work_description
    hours_spent = ws.hours_spent
    # Tudástár-mezők: belső és szervizes példányon mindig; ügyfél-példányon a
    # megoldás csak a kapcsolóval (687f2352)
    problem_text = ws.problem_text if variant != "customer" else None
    solution_text = ws.solution_text if (variant != "customer" or ws.print_solution) else None
    # Költség-összesítő a BELSŐ példányra: mibe került a cégnek (0589e92e)
    cost_summary = None
    if variant == "internal":
        def _num(v):
            try:
                return float(v or 0)
            except (TypeError, ValueError):
                return 0.0
        work_cost = sum(_num(w.get("cost_net")) for w in (ws.works or []))
        selected = None
        if (ws.quote_status or "none") == "accepted" and ws.quote_selected_name:
            selected = next((r for r in (ws.repair_options or []) if r.get("name") == ws.quote_selected_name), None)
        option_cost = _num(selected.get("cost_net")) if selected else 0.0
        option_price = _num(selected.get("price_net")) if selected else 0.0
        mat_cost = sum(_num(m.get("cost_net")) * (_num(m.get("qty")) or 1.0) for m in (ws.materials or []))
        parts_cost = sum(_num(u.get("cost_net")) * (_num(u.get("qty")) or 1.0) for u in used_parts)
        work_price = sum(_num(w.get("price_net")) for w in (ws.works or []))
        parts_price = sum(_num(u.get("price_net")) * (_num(u.get("qty")) or 1.0) for u in used_parts)
        mat_price = sum(_num(m.get("price_net")) * (_num(m.get("qty")) or 1.0) for m in (ws.materials or []))
        cost_summary = {
            "work_cost": work_cost, "option_cost": option_cost, "option_name": selected.get("name") if selected else None,
            "mat_cost": mat_cost, "parts_cost": parts_cost,
            "total_cost": work_cost + option_cost + mat_cost + parts_cost,
            "total_price": (option_price if selected else work_price) + parts_price + mat_price + (ws.maintenance_fee or 0 if not ws.fee_discount else 0),
            "hours": hours_spent,
        }
    pdf_comments = [{"author": c.author_name, "text": c.text} for c in comments]
    pdf_settings = await _worksheet_pdf_settings(db)
    extra_footer = None
    handover_url = None
    customer_remark = None
    public_remark = None
    if ws.external_service and variant == "customer":
        # Elvégzett munka = a szervizes publikus összefoglalója; a képviselő
        # megjegyzése KÜLÖN "Megjegyzés" szakaszba kerül (b83391bc).
        # „Elvégzett munka” alá NEM a szervizes megjegyzése kerül (06b87417): az a
        # saját „Szervizes megjegyzése az ügyfélnek” szakaszba megy; az elvégzett
        # javítás a megoldás-szövegből jön, ha az ügyfél-példányra engedett.
        work_description = ""
        public_remark = ws.public_note
        customer_remark = ws.customer_note
        pdf_comments = []
        # Elfogadott (vagy lezárt) árajánlatnál a KIVÁLASZTOTT konstrukció a
        # fizetendő tétel — az ára mindent tartalmaz, ezért az anyagok és a
        # tételes munkadíjak ügyfél-árai lekerülnek (nem duplázódhat a végösszeg).
        if (ws.quote_status or "none") in ("accepted", "declined"):
            accepted_lines = [
                {"name": w.get("name"), "price_net": w.get("price_net")}
                for w in repair_options
                if w.get("price_net") is not None
            ]
            if accepted_lines:
                works = [
                    {k: v for k, v in w.items() if k != "price_net"} for w in works
                ]
                # A karbantartási díj külön tétel — annak az ára marad.
                materials = [
                    m if m.get("name") == "Karbantartási díj"
                    else {k: v for k, v in m.items() if k != "price_net"}
                    for m in materials
                ]
                works = works + accepted_lines
        # Az el nem fogadott ajánlat-konstrukciók és a ráfordított idő nem
        # kerülnek az ügyfél-példányra.
        repair_options = []
        hours_spent = None
        # Garanciális feltételek — MINDIG rákerül az ügyfél-példány aljára
        # (a Beállításokban átírható, üresen a beépített alapszöveg).
        extra_footer = (pdf_settings or {}).get("customer_footer_text") or DEFAULT_CUSTOMER_FOOTER
        # Átadás-QR: a boltban beolvasva az Átadás menü nyílik ezzel a
        # munkalappal (fizetendő összeg, fizetési mód, számla).
        from app.core.config import get_settings

        handover_url = (
            f"{get_settings().frontend_origin.rstrip('/')}/atadas?task={task.id}"
        )

    # Cseregép-sor: minden példányon látszik, hogy a javítás idejére milyen
    # gépet adtunk ki (vonalkód + kiadáskori számláló-állások).
    if ws.loaner_barcode:
        counters_txt = (
            " · számlálók: " + " + ".join(str(c) for c in ws.loaner_counters)
            if ws.loaner_counters else ""
        )
        loaner_line = f"Cseregép a javítás idejére: {ws.loaner_barcode}{counters_txt}"
        work_description = (
            f"{work_description}\n{loaner_line}" if work_description else loaner_line
        )

    # Ajánlat-előzmény a BELSŐ példányon: mik voltak az opciók, ki/mikor
    # melyiket fogadta el (d925d451) — az ügyfél-példányra nem kerül rá.
    quote_history = None
    if variant != "customer":
        quote_history = await _quote_history(db, ws)

    pdf = build_worksheet_pdf(
        {
            "quote_history": quote_history,
            "quote_serial": ws.quote_serial,
            "po_number": ws.po_number,
            "extra_footer": extra_footer,
            "handover_url": handover_url,
            "serial": serial,
            "title": title,
            "price_column": price_column,
            "task_title": task.title,
            "task_description": task.description,
            "due_date": task.due_date.isoformat(),
            "status_label": STATUS_LABELS_HU.get(task.status, task.status),
            "employee_name": f"{emp.last_name} {emp.first_name}" if emp else "—",
            "employee_code": emp.employee_code if emp else None,
            "job_title": emp.job_title if emp else None,
            "work_description": work_description,
            "problem_text": problem_text,
            "public_remark": public_remark,
            "solution_text": solution_text,
            "cost_summary": cost_summary,
            "remark": customer_remark,
            "works": works,
            "repair_options": repair_options,
            "works_price_field": works_price_field,
            "works_price_label": works_price_label,
            "materials": materials,
            "hours_spent": hours_spent,
            "client_name": ws.client_name,
            "client_location": ws.client_location,
            "employee_signature": ws.employee_signature,
            "client_signature": ws.client_signature,
            "client_signer_name": ws.client_signer_name,
            "comments": pdf_comments,
            "generated_at": datetime.now(UTC).strftime("%Y-%m-%d %H:%M"),
        },
        pdf_settings,
    )
    return pdf, serial


async def _worksheet_pdf_settings(db: AsyncSession) -> dict | None:
    """A munkalap-PDF testreszabási beállításai (logó, fejléc, szín, kapcsolók)."""
    row = (
        await db.execute(select(WorksheetSettings).where(WorksheetSettings.id == 1))
    ).scalar_one_or_none()
    if row is None:
        return None
    return {
        "company_name": row.company_name,
        "company_address": row.company_address,
        "footer_text": row.footer_text,
        "accent_color": row.accent_color,
        "logo_bytes": bytes(row.logo_data) if row.logo_data else None,
        "customer_footer_text": row.customer_footer_text,
        "intake_footer_text": row.intake_footer_text,
        "show_materials": row.show_materials,
        "show_hours": row.show_hours,
        "show_client_signature": row.show_client_signature,
        "show_comments": row.show_comments,
        # 145. kör: árajánlat-PDF aláírás/bélyegző
        "signature_bytes": bytes(row.signature_data) if row.signature_data else None,
        "stamp_bytes": bytes(row.stamp_data) if row.stamp_data else None,
        "signer_name": row.signer_name,
        "signer_title": row.signer_title,
    }


def _pdf_response(pdf: bytes, serial: str) -> Response:
    return Response(
        content=pdf,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{serial}.pdf"'},
    )


def _rating_lines(ws: Worksheet) -> list[str]:
    """186. kör: értékelő link az ügyfél-e-mailbe (token igény szerint; a hívó commitol)."""
    if ws.rating is not None:
        return []
    if not ws.rating_token:
        ws.rating_token = secrets.token_urlsafe(24)
    from app.services.wfm.links import frontend_url

    return ["Kérjük, egy kattintással értékelje a munkánkat: " + frontend_url(f"/ertekeles/{ws.rating_token}"), ""]


async def _email_worksheet_pdf(db: AsyncSession, to: str, pdf: bytes, serial: str) -> None:
    """A munkalap PDF-jének elküldése emailben (csatolmányként). 422/502 hibakód."""
    smtp = await load_smtp_config(db)
    if smtp is None:
        raise HTTPException(status_code=422, detail={"code": "settings.email_not_configured"})
    ok = await send_email(
        smtp,
        to,
        f"Iwfm — munkalap {serial}",
        f"Mellékelve a(z) {serial} sorszámú munkalap PDF formátumban.\n\nIwfm",
        attachments=[(f"{serial}.pdf", pdf, "application", "pdf")],
    )
    if not ok:
        raise HTTPException(status_code=502, detail={"code": "settings.email_send_failed"})


class WorksheetEmailBody(BaseModel):
    to: EmailStr


@router.get("/{task_id}/worksheet/pdf")
async def worksheet_pdf(
    task_id: str,
    request: Request,
    variant: str = "internal",  # internal | customer (KSZ-nél a -1-es példány)
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_perm("tasks")),
):
    task = await _get_task_or_404(db, task_id)
    pdf, serial = await _build_worksheet_pdf(
        db, task, "customer" if variant == "customer" else "internal"
    )
    await record_audit(
        db, actor=actor, action="worksheet.pdf", entity_type="worksheet",
        entity_id=serial, request=request,
    )
    await db.commit()
    return _pdf_response(pdf, serial)


async def _enqueue_pdf_print(
    db: AsyncSession, *, label: str, pdf: bytes, actor: User
) -> str:
    """PDF a nyomtatási sorba — a helyi nyomtató-ügynök az irodai nyomtatón
    kinyomtatja, így telefonról is lehet nyomtatni."""
    import base64

    from app.models import PrintJob

    job = PrintJob(
        kind="pdf",
        label=label,
        payload=base64.b64encode(pdf).decode("ascii"),
        created_by=actor.id,
    )
    db.add(job)
    await db.flush()
    return str(job.id)


@router.post("/{task_id}/worksheet/print")
async def print_worksheet(
    task_id: str,
    request: Request,
    variant: str = "internal",  # internal | customer
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_perm("tasks")),
):
    """Munkalap az irodai nyomtatóra (nyomtató-ügynökön át)."""
    task = await _get_task_or_404(db, task_id)
    pdf, serial = await _build_worksheet_pdf(
        db, task, "customer" if variant == "customer" else "internal"
    )
    job_id = await _enqueue_pdf_print(db, label=f"Munkalap {serial}", pdf=pdf, actor=actor)
    await record_audit(
        db, actor=actor, action="worksheet.print", entity_type="worksheet",
        entity_id=serial, request=request,
    )
    await db.commit()
    return {"ok": True, "job_id": job_id}


@me_router.post("/{task_id}/worksheet/print")
async def my_print_worksheet(
    task_id: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
    emp: Employee = Depends(get_own_employee),
    user: User = Depends(get_current_user),
):
    """A dolgozó a saját munkalapját az irodai nyomtatóra küldi telefonról."""
    task = await _own_task_or_404(db, emp, task_id)
    pdf, serial = await _build_worksheet_pdf(db, task, "internal")
    job_id = await _enqueue_pdf_print(db, label=f"Munkalap {serial}", pdf=pdf, actor=user)
    await record_audit(
        db, actor=user, action="worksheet.print_self", entity_type="worksheet",
        entity_id=serial, request=request,
    )
    await db.commit()
    return {"ok": True, "job_id": job_id}


@router.post("/{task_id}/worksheet/email")
async def email_worksheet(
    task_id: str,
    body: WorksheetEmailBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_perm("tasks")),
):
    task = await _get_task_or_404(db, task_id)
    # Emailben az ügyfél felé KSZ-munkalapnál mindig a -1-es (ügyfél-áras)
    # példány megy — a belső költségek nem hagyhatják el a céget.
    pdf, serial = await _build_worksheet_pdf(db, task, "customer")
    await _email_worksheet_pdf(db, body.to, pdf, serial)
    await record_audit(
        db, actor=actor, action="worksheet.email", entity_type="worksheet",
        entity_id=serial, detail={"to": body.to}, request=request,
    )
    await db.commit()
    return {"ok": True}


# ─── AI: munkalap-előkitöltés fotóból ───────────────────────────────────────

_PHOTO_MIME = {"image/png", "image/jpeg", "image/jpg"}
_MAX_PHOTO_BYTES = 8 * 1024 * 1024  # 8 MB

WORKSHEET_PHOTO_PROMPT = (
    "Egy szerelési/karbantartási munkalap vagy kézzel írt jegyzet fotóját kapod. "
    "Olvasd ki a tartalmát és add vissza KIZÁRÓLAG érvényes JSON-ként, magyarul, "
    "pontosan ezzel a sémával:\n"
    '{"work_description": "az elvégzett munka összefoglalója szövegként", '
    '"materials": [{"name": "anyag neve", "qty": "mennyiség", "unit": "egység pl. db/m/kg"}], '
    '"hours_spent": ráfordított órák száma vagy null}\n'
    "Amit nem tudsz kiolvasni, azt hagyd üresen vagy null. Csak a JSON-t add vissza."
)


class PhotoFillBody(BaseModel):
    image: str  # data URL (image/png|jpeg)


class PhotoFillOut(BaseModel):
    work_description: str | None = None
    materials: list[dict] = []
    hours_spent: float | None = None


def _parse_json_object(text: str) -> dict | None:
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        parsed = json.loads(text[start : end + 1])
        return parsed if isinstance(parsed, dict) else None
    except (json.JSONDecodeError, ValueError):
        return None


async def _extract_worksheet_from_photo(db: AsyncSession, image_data_url: str) -> PhotoFillOut:
    if not image_data_url.startswith("data:"):
        raise HTTPException(status_code=422, detail={"code": "tasks.bad_photo"})
    try:
        header, b64 = image_data_url.split(",", 1)
        mime = header.split(";")[0].removeprefix("data:").lower()
        raw = base64.b64decode(b64)
    except Exception:
        raise HTTPException(status_code=422, detail={"code": "tasks.bad_photo"})
    if mime not in _PHOTO_MIME:
        raise HTTPException(status_code=422, detail={"code": "tasks.bad_photo"})
    if len(raw) > _MAX_PHOTO_BYTES:
        raise HTTPException(status_code=422, detail={"code": "tasks.photo_too_large"})
    norm_mime = "image/jpeg" if mime in ("image/jpg", "image/jpeg") else "image/png"

    try:
        text = await generate_from_image(
            db, WORKSHEET_PHOTO_PROMPT, image_b64=b64, mime=norm_mime
        )
    except ValueError:
        raise HTTPException(status_code=422, detail={"code": "settings.ai_not_configured"})
    except Exception:
        raise HTTPException(status_code=502, detail={"code": "tasks.ai_photo_failed"})

    parsed = _parse_json_object(text or "")
    if parsed is None:
        raise HTTPException(status_code=502, detail={"code": "tasks.ai_photo_failed"})

    materials: list[dict] = []
    for item in (parsed.get("materials") or [])[:30]:
        if isinstance(item, dict) and item.get("name"):
            materials.append(
                {
                    "name": str(item.get("name"))[:120],
                    "qty": str(item.get("qty") or ""),
                    "unit": str(item.get("unit") or ""),
                }
            )
    hours = parsed.get("hours_spent")
    try:
        hours = float(hours) if hours is not None else None
    except (TypeError, ValueError):
        hours = None
    return PhotoFillOut(
        work_description=(str(parsed.get("work_description") or "").strip() or None),
        materials=materials,
        hours_spent=hours,
    )


@router.post("/{task_id}/worksheet/from-photo", response_model=PhotoFillOut)
async def worksheet_from_photo(
    task_id: str,
    body: PhotoFillBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_perm("tasks")),
):
    task = await _get_task_or_404(db, task_id)
    result = await _extract_worksheet_from_photo(db, body.image)
    await record_audit(
        db, actor=actor, action="worksheet.photo_fill", entity_type="task",
        entity_id=str(task.id), request=request,
    )
    await db.commit()
    return result


class SuggestBody(BaseModel):
    title: str = Field(min_length=1, max_length=256)
    description: str | None = Field(default=None, max_length=4000)
    due_date: date
    required_skill_id: int | None = None


@router.post("/suggest-assignee")
async def ai_suggest_assignee(
    body: SuggestBody,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_perm("tasks")),
):
    """AI-javaslat a legalkalmasabb dolgozóra (skill + szabadság + terhelés)."""
    try:
        return await suggest_assignee(
            db,
            title=body.title.strip(),
            description=body.description,
            due_date=body.due_date,
            required_skill_id=body.required_skill_id,
        )
    except ValueError as exc:
        code = str(exc)
        if code == "ai_not_configured":
            raise HTTPException(status_code=422, detail={"code": "settings.ai_not_configured"})
        if code == "no_candidates":
            raise HTTPException(status_code=422, detail={"code": "tasks.no_candidates"})
        raise HTTPException(status_code=502, detail={"code": "tasks.ai_suggest_failed"})
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=502, detail={"code": "tasks.ai_suggest_failed"})


# ─── Employee (self-service) endpoints — /api/me/tasks ──────────────────────


@me_router.get("", response_model=list[TaskOut])
async def my_tasks(
    db: AsyncSession = Depends(get_db),
    emp: Employee = Depends(get_own_employee),
):
    from app.services.wfm.task_team import helper_task_ids

    tasks = list(
        (
            await db.execute(
                select(Task)
                .where((Task.employee_id == emp.id) | Task.id.in_(helper_task_ids(emp.id)))
                .order_by(Task.status == "done", Task.due_date.desc())
                .limit(100)
            )
        ).scalars()
    )
    out = await _tasks_out(db, tasks)
    for o, t in zip(out, tasks, strict=True):
        o.is_helper = t.employee_id != emp.id
    return out


async def _release_asset_after_service(db: AsyncSession, task: Task, actor: User, request: Request) -> None:
    """207. kör (jegyek 57380b49/5ac1f6e0): a szervizes (gépcserés) munkalap lezárásakor a
    hozzá tartozó, SZERVIZEN lévő gép magától visszakerül raktárra — így azonnal kihelyezhető
    cseregépként. Naplózva; a mozgástörténetbe is bekerül."""
    ws = await _get_worksheet(db, task.id)
    if ws is None or ws.asset_id is None:
        return
    asset = (await db.execute(select(Asset).where(Asset.id == ws.asset_id))).scalar_one_or_none()
    if asset is None or asset.status != "maintenance":
        return
    asset.status = "in_stock"
    asset.partner_id = None
    from app.models import AssetMovement

    db.add(AssetMovement(
        asset_id=asset.id, action="status", actor_user_id=actor.id,
        detail=f"Szerviz kész ({ws.serial}) — vissza raktárba",
    ))
    await record_audit(
        db, actor=actor, action="asset.service_done", entity_type="asset", entity_id=asset.barcode,
        detail={"worksheet": ws.serial, "task": str(task.id)}, request=request,
    )


async def _own_task_or_404(db: AsyncSession, emp: Employee, task_id: str) -> Task:
    """A feladat gazdája VAGY segítője (136. kör) — más: 404, mintha nem létezne."""
    from app.services.wfm.task_team import is_member

    task = await _get_task_or_404(db, task_id)
    if not await is_member(db, task, emp.id):  # idegen feladat: nem látható, 404
        raise HTTPException(status_code=404, detail={"code": "tasks.not_found"})
    return task


@me_router.get("/{task_id}/ticket-image/{attachment_id}")
async def my_ticket_image(
    task_id: str,
    attachment_id: str,
    db: AsyncSession = Depends(get_db),
    emp: Employee = Depends(get_own_employee),
):
    """Szervizjegyből kiosztott feladat csatolt képe — csak a feladat gazdája
    éri el, szerviz-jogosultság nélkül is (ezért nem a /api/service útvonalon)."""
    task = await _own_task_or_404(db, emp, task_id)
    if task.service_ticket_id is None:
        raise HTTPException(status_code=404, detail={"code": "tasks.not_found"})
    from app.models import TicketAttachment

    try:
        aid = uuid.UUID(attachment_id)
    except ValueError:
        raise HTTPException(status_code=404, detail={"code": "tasks.not_found"})
    att = (
        await db.execute(
            select(TicketAttachment).where(
                TicketAttachment.id == aid,
                TicketAttachment.ticket_id == task.service_ticket_id,
            )
        )
    ).scalar_one_or_none()
    if att is None:
        raise HTTPException(status_code=404, detail={"code": "tasks.not_found"})
    return Response(content=att.data, media_type=att.mime)


class TechnicianBody(BaseModel):
    name: str | None = Field(default=None, max_length=256)  # üres = kiosztás törlése


class SwapCounterBody(BaseModel):
    counters: list[int] | None = Field(default=None, max_length=99)
    counter: int | None = Field(default=None, ge=0)


@me_router.post("/{task_id}/swap-counter", response_model=TaskOut)
async def my_record_swap_counter(
    task_id: str,
    body: SwapCounterBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
    emp: Employee = Depends(get_own_employee),
    user: User = Depends(get_current_user),
):
    """A szerelő a munkalapról rögzíti a kicserélt (zárlatos) gép záró
    számlálóját (168. kör) — az elszámolás ezzel számol."""
    from app.models import Asset, AssetMovement
    from app.services.wfm.swap_counter import apply_swap_counter

    task = await _own_task_or_404(db, emp, task_id)
    ws = (await db.execute(select(Worksheet).where(Worksheet.task_id == task.id))).scalar_one_or_none()
    asset = (await db.execute(select(Asset).where(Asset.id == ws.asset_id))).scalar_one_or_none() if ws and ws.asset_id else None
    if asset is None:
        raise HTTPException(status_code=422, detail={"code": "asset.no_pending_swap_counter"})
    final = apply_swap_counter(asset, body.counters, body.counter)
    db.add(AssetMovement(
        asset_id=asset.id, action="counter", partner_id=None,
        detail=f"Gépcsere záró állás a szervizben rögzítve: {final}", actor_user_id=user.id,
    ))
    await record_audit(
        db, actor=user, action="asset.swap_counter", entity_type="asset", entity_id=asset.barcode,
        detail={"counter": final, "counters": body.counters, "task": str(task.id)}, request=request,
    )
    await db.commit()
    return (await _tasks_out(db, [task]))[0]


@me_router.post("/{task_id}/technician", response_model=TaskOut)
async def my_assign_technician(
    task_id: str,
    body: TechnicianBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
    emp: Employee = Depends(get_own_employee),
    user: User = Depends(get_current_user),
):
    """Alvállalkozó CÉG: a feladat kiadása a cég egyik szerelőjének
    (87994b7c). Az új név automatikusan felkerül a cég névsorára; a
    munkalap Szerelő mezője ebből töltődik elő."""
    task = await _own_task_or_404(db, emp, task_id)
    name = (body.name or "").strip()[:256] or None
    task.technician_name = name
    if name and emp.is_company:
        techs = list(emp.company_technicians or [])
        if name not in techs:
            techs.append(name)
            emp.company_technicians = techs[:50]
    await record_audit(
        db, actor=user, action="task.technician_assigned", entity_type="task",
        entity_id=str(task.id), detail={"technician": name}, request=request,
    )
    await db.commit()
    return (await _tasks_out(db, [task]))[0]


@me_router.post("/{task_id}/comment", response_model=TaskOut)
async def my_comment(
    task_id: str,
    body: CommentBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
    emp: Employee = Depends(get_own_employee),
    user: User = Depends(get_current_user),
):
    task = await _own_task_or_404(db, emp, task_id)
    db.add(TaskComment(task_id=task.id, author_user_id=user.id, text=body.text.strip()))
    await record_audit(
        db, actor=user, action="task.self_comment", entity_type="task",
        entity_id=str(task.id), request=request,
    )
    await db.commit()
    return (await _tasks_out(db, [task]))[0]


@me_router.get("/{task_id}/worksheet", response_model=WorksheetOut)
async def my_worksheet(
    task_id: str,
    db: AsyncSession = Depends(get_db),
    emp: Employee = Depends(get_own_employee),
):
    task = await _own_task_or_404(db, emp, task_id)
    ws = await _get_worksheet(db, task.id)
    if ws is None:
        raise HTTPException(status_code=404, detail={"code": "worksheet.not_found"})
    return _worksheet_out(ws, for_worker=True, used_parts=await _used_parts(db, ws))


@me_router.put("/{task_id}/worksheet", response_model=WorksheetOut)
async def my_upsert_worksheet(
    task_id: str,
    body: WorksheetBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
    emp: Employee = Depends(get_own_employee),
    user: User = Depends(get_current_user),
):
    """A dolgozó kitölti (vagy frissíti) a saját feladatának munkalapját.
    KSZ-munkalapon az ügyfél-árakat a képviselő kezeli — a dolgozói mentés
    nem írja felül őket (preserve_prices)."""
    task = await _own_task_or_404(db, emp, task_id)
    ws = await _upsert_worksheet(db, task, body, user, request, preserve_prices=True)
    return _worksheet_out(ws, for_worker=True, used_parts=await _used_parts(db, ws))


class LoanerBody(BaseModel):
    """Cseregép kiadása a javítás idejére — vonalkód vagy QR-token alapján;
    None/üres = a cseregép visszavétele a munkalapról."""

    code: str | None = Field(default=None, max_length=256)


@router.post("/{task_id}/loaner", response_model=WorksheetOut)
async def set_loaner(
    task_id: str,
    body: LoanerBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_perm("tasks")),
):
    """Cseregép rögzítése a munkalapon: a kód (vonalkód / QR-token / QR-URL)
    alapján a gép adatai — vonalkód, számláló-állások — automatikusan
    kitöltődnek pillanatképként."""
    task = await _get_task_or_404(db, task_id)
    ws = await _get_worksheet(db, task.id)
    if ws is None:
        raise HTTPException(status_code=404, detail={"code": "worksheet.not_found"})
    if not (body.code or "").strip():
        ws.loaner_asset_id = None
        ws.loaner_barcode = None
        ws.loaner_counters = None
        detail = {"cleared": True}
    else:
        raw = body.code.strip()
        lookup = raw.split("?")[0].rstrip("/").split("/")[-1] if "/" in raw else raw
        asset = (
            await db.execute(select(Asset).where(Asset.barcode == lookup))
        ).scalar_one_or_none()
        if asset is None:
            asset = (
                await db.execute(select(Asset).where(Asset.qr_token == lookup))
            ).scalar_one_or_none()
        if asset is None:
            raise HTTPException(status_code=404, detail={"code": "asset.barcode_not_found"})
        ws.loaner_asset_id = asset.id
        ws.loaner_barcode = asset.barcode
        # Számláló-pillanatkép kiadáskor (több számlálós gépnél állásonként)
        ws.loaner_counters = (
            asset.counters if isinstance(asset.counters, list) and asset.counters
            else ([asset.counter] if asset.counter is not None else None)
        )
        detail = {"barcode": asset.barcode, "counters": ws.loaner_counters}
    await record_audit(
        db, actor=actor, action="worksheet.loaner", entity_type="worksheet",
        entity_id=ws.serial, detail=detail, request=request,
    )
    await db.commit()
    await db.refresh(ws)
    return _worksheet_out(ws)


class InternalAcceptBody(BaseModel):
    option_name: str = Field(min_length=1, max_length=1000)


@router.post("/{task_id}/quote/accept-internal", response_model=WorksheetOut)
async def quote_accept_internal(
    task_id: str,
    body: InternalAcceptBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_perm("tasks")),
):
    """Konstrukció BELSŐ elfogadása (saját tárgyi eszköz gépnél): a
    képviselő/admin dönt a szervizes konstrukciói közül — nem megy ki
    ügyfél-ajánlat, nem kell külsős ár. Az elfogadás után a szervizes
    azonnal kezdheti a munkát (Telegram-értesítést kap)."""
    task = await _get_task_or_404(db, task_id)
    ws = await _get_worksheet(db, task.id)
    if ws is None:
        raise HTTPException(status_code=404, detail={"code": "worksheet.not_found"})
    options = list(ws.repair_options or [])
    override = (ws.quote_status or "none") in ("accepted", "declined")
    if override:
        # Döntés után CSAK az admin írhatja felül (ab1c33d7) — a korábbi
        # teljes opció-lista az audit-naplóból áll vissza.
        if actor.role != "admin":
            raise HTTPException(status_code=403, detail={"code": "quote.decided_admin_only"})
        prev = (
            await db.execute(
                select(AuditEvent)
                .where(
                    AuditEvent.action.in_(
                        ("worksheet.quote_accept_internal", "worksheet.quote_accepted")
                    ),
                    AuditEvent.entity_id == ws.serial,
                )
                .order_by(AuditEvent.created_at.desc())
                .limit(1)
            )
        ).scalars().first()
        saved = (prev.detail or {}).get("all_options") if prev else None
        if saved:
            names = {(w.get("name") or "").strip() for w in options}
            options += [w for w in saved if (w.get("name") or "").strip() not in names]
    chosen = next(
        (
            w for w in options
            if (w.get("name") or "").strip() == body.option_name.strip()
        ),
        None,
    )
    if chosen is None:
        raise HTTPException(status_code=422, detail={"code": "quote.bad_option"})
    all_options = [
        {"name": w.get("name"), "price_net": w.get("price_net")}
        for w in options
    ]
    ws.repair_options = [chosen]
    ws.quote_status = "accepted"
    ws.quote_selected_name = chosen.get("name")
    ws.quote_accepted_by = f"{actor.display_name} (belső döntés)"
    ws.quote_accepted_at = datetime.now(UTC)
    await record_audit(
        db, actor=actor, action="worksheet.quote_accept_internal",
        entity_type="worksheet", entity_id=ws.serial,
        detail={"option": chosen.get("name"), "all_options": all_options},
        request=request,
    )
    await db.commit()
    # Szervizes értesítése (ár nélkül) — kattintható linkkel
    try:
        from app.core.config import get_settings as _gs3
        from app.services.wfm.telegram import send_personal

        emp = (
            await db.execute(select(Employee).where(Employee.id == task.employee_id))
        ).scalar_one_or_none()
        if emp is not None:
            link = f"{_gs3().frontend_origin.rstrip('/')}/feladataim?task={task.id}"
            msg = (
                f"🟢 Konstrukció elfogadva (belső döntés): {ws.serial} — a munka kezdhető!\n"
                f"Kiválasztva: {chosen.get('name')}\n"
                f"🔗 {link}"
            )
            await send_personal(db, emp, msg)
    except Exception:
        import logging

        logging.getLogger(__name__).warning("internal accept notify failed", exc_info=True)
    await db.refresh(ws)
    return _worksheet_out(ws)


class WsPhotosBody(BaseModel):
    photos: list[str] = Field(min_length=1, max_length=8)


@me_router.post("/{task_id}/worksheet/photos", response_model=TaskOut)
async def my_worksheet_photos(
    task_id: str,
    body: WsPhotosBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
    emp: Employee = Depends(get_own_employee),
    user: User = Depends(get_current_user),
):
    """A szervizes fotókat csatol a munkalaphoz (javítás közbeni állapot) —
    telefonról, kamerával is. Az admin a Feladatoknál látja őket."""
    from app.api.intake import _decode_photo
    from app.models import WorksheetPhoto

    task = await _own_task_or_404(db, emp, task_id)
    ws = await _get_worksheet(db, task.id)
    if ws is None:
        raise HTTPException(status_code=404, detail={"code": "worksheet.not_found"})
    existing = (
        await db.execute(
            select(sa_func.count()).select_from(WorksheetPhoto)
            .where(WorksheetPhoto.worksheet_id == ws.id)
        )
    ).scalar_one()
    if existing + len(body.photos) > 16:
        raise HTTPException(status_code=422, detail={"code": "worksheet.too_many_photos"})
    for data_url in body.photos:
        raw, mime = _decode_photo(data_url)
        db.add(WorksheetPhoto(worksheet_id=ws.id, image=raw, mime=mime))
    await record_audit(
        db, actor=user, action="worksheet.photos", entity_type="worksheet",
        entity_id=ws.serial, detail={"count": len(body.photos)}, request=request,
    )
    await db.commit()
    return (await _tasks_out(db, [task]))[0]


async def _ws_photo_or_404(db: AsyncSession, task: Task, photo_id: str):
    from app.models import WorksheetPhoto

    ws = await _get_worksheet(db, task.id)
    if ws is None:
        raise HTTPException(status_code=404, detail={"code": "worksheet.not_found"})
    try:
        pid = uuid.UUID(photo_id)
    except ValueError:
        raise HTTPException(status_code=404, detail={"code": "worksheet.photo_not_found"})
    photo = (
        await db.execute(
            select(WorksheetPhoto).where(
                WorksheetPhoto.id == pid, WorksheetPhoto.worksheet_id == ws.id
            )
        )
    ).scalar_one_or_none()
    if photo is None:
        raise HTTPException(status_code=404, detail={"code": "worksheet.photo_not_found"})
    return photo


@me_router.get("/{task_id}/worksheet/photos/{photo_id}")
async def my_worksheet_photo(
    task_id: str,
    photo_id: str,
    db: AsyncSession = Depends(get_db),
    emp: Employee = Depends(get_own_employee),
):
    task = await _own_task_or_404(db, emp, task_id)
    photo = await _ws_photo_or_404(db, task, photo_id)
    return Response(content=photo.image, media_type=photo.mime)


@router.get("/{task_id}/worksheet/photos/{photo_id}")
async def worksheet_photo(
    task_id: str,
    photo_id: str,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_perm("tasks")),
):
    task = await _get_task_or_404(db, task_id)
    photo = await _ws_photo_or_404(db, task, photo_id)
    return Response(content=photo.image, media_type=photo.mime)


@router.post("/{task_id}/reschedule-request/reject", response_model=TaskOut)
async def reject_reschedule_request(
    task_id: str,
    body: RescheduleRejectBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_perm("tasks")),
):
    """A vezető elutasítja a szerelő átütemezés-kérését (113. kör): a kérés
    törlődik, a feladat marad az eredeti napon; a szerelő kommentben látja."""
    task = await _get_task_or_404(db, task_id)
    if not task.reschedule_request_note:
        raise HTTPException(status_code=404, detail={"code": "tasks.no_reschedule_request"})
    reason = (body.note or "").strip()
    db.add(TaskComment(
        task_id=task.id, author_user_id=actor.id,
        text=("❌ Átütemezés elutasítva" + (f": {reason}" if reason else "") + f" (marad: {task.due_date.isoformat()})")[:1000],
    ))
    task.reschedule_request_note = None
    task.reschedule_request_date = None
    task.reschedule_requested_at = None
    await record_audit(
        db, actor=actor, action="task.reschedule_rejected", entity_type="task",
        entity_id=str(task.id), detail={"note": reason[:200]}, request=request,
    )
    await db.commit()
    return (await _tasks_out(db, [task]))[0]


@me_router.post("/{task_id}/reschedule-request", response_model=TaskOut)
async def my_reschedule_request(
    task_id: str,
    body: RescheduleRequestBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
    emp: Employee = Depends(get_own_employee),
    user: User = Depends(get_current_user),
):
    """A szerelő átütemezést kér a saját feladatára (113. kör, e283f5b5):
    kötelező indokkal, opcionális javasolt nappal. A feladat NEM mozdul — a
    vezető a naptárban fogadja el (új határidő) vagy utasítja el. Értesítés:
    "task.reschedule_requested" automatizálás-esemény (Telegram/e-mail)."""
    task = await _own_task_or_404(db, emp, task_id)
    if task.status == "done":
        raise HTTPException(status_code=422, detail={"code": "tasks.already_done"})
    note = body.note.strip()
    if len(note) < 3:
        raise HTTPException(status_code=422, detail={"code": "tasks.reschedule_note_required"})
    task.reschedule_request_note = note[:512]
    task.reschedule_request_date = body.proposed_date
    task.reschedule_requested_at = datetime.now(UTC)
    proposed = body.proposed_date.isoformat() if body.proposed_date else ""
    db.add(TaskComment(
        task_id=task.id, author_user_id=user.id,
        text=("🔁 Átütemezést kérek" + (f" ({proposed})" if proposed else "") + f": {note}")[:1000],
    ))
    await record_audit(
        db, actor=user, action="task.reschedule_requested", entity_type="task",
        entity_id=str(task.id), detail={"note": note[:200], "proposed_date": proposed}, request=request,
    )
    await db.commit()
    try:
        from app.services.wfm.automation import fire_event

        fire_event("task.reschedule_requested", {
            "_task_id": str(task.id),
            "cim": task.title,
            "dolgozo": f"{emp.last_name} {emp.first_name}",
            "hatarido": task.due_date.isoformat() if task.due_date else "",
            "javasolt_datum": proposed,
            "indok": note,
        })
    except Exception:
        logging.getLogger(__name__).warning("task.reschedule_requested event failed", exc_info=True)
    return (await _tasks_out(db, [task]))[0]


@me_router.delete("/{task_id}/reschedule-request", response_model=TaskOut)
async def my_reschedule_request_withdraw(
    task_id: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
    emp: Employee = Depends(get_own_employee),
    user: User = Depends(get_current_user),
):
    """A szerelő visszavonja a saját átütemezés-kérését."""
    task = await _own_task_or_404(db, emp, task_id)
    task.reschedule_request_note = None
    task.reschedule_request_date = None
    task.reschedule_requested_at = None
    await record_audit(
        db, actor=user, action="task.reschedule_withdrawn", entity_type="task",
        entity_id=str(task.id), request=request,
    )
    await db.commit()
    return (await _tasks_out(db, [task]))[0]


@me_router.post("/{task_id}/status", response_model=TaskOut)
async def my_status(
    task_id: str,
    body: StatusBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
    emp: Employee = Depends(get_own_employee),
    user: User = Depends(get_current_user),
):
    if body.status not in EMPLOYEE_STATUSES:
        raise HTTPException(status_code=422, detail={"code": "tasks.bad_status"})
    task = await _own_task_or_404(db, emp, task_id)
    if body.status == "done":
        # Fotó-kötelezettség (131. kör): a beállított minimum alatt nem zárható
        missing = await _photos_needed_for_task(db, task)
        if missing > 0:
            raise HTTPException(
                status_code=422, detail={"code": "worksheet.photo_required", "missing": missing}
            )
    task.status = body.status
    if body.status == "done":
        task.completed_at = datetime.now(UTC)
        task.completed_by_name = user.display_name
        from app.api.worktime import stop_timers_for_task
        await stop_timers_for_task(db, task.id)
        await _release_asset_after_service(db, task, user, request)
    else:
        task.completed_at = None
        task.completed_by_name = None
    if body.comment:
        db.add(TaskComment(task_id=task.id, author_user_id=user.id, text=body.comment.strip()))
    await record_audit(
        db, actor=user, action=f"task.self_{body.status}", entity_type="task",
        entity_id=str(task.id), request=request,
    )
    await db.commit()
    return (await _tasks_out(db, [task]))[0]


# ---------------------------------------------------------------------------
# 132. kör: alkatrész-ajánló hibakódból
# ---------------------------------------------------------------------------

_CODE_RE = re.compile(r"(?<![A-Za-z0-9])([A-Za-z]{1,3})[ -]?(\d{1,4})(?![A-Za-z0-9])")


def _extract_codes(text: str | None) -> list[str]:
    """Hibakód-szerű tokenek ("E8", "ERR 12", "F-03") normalizálva: E8, ERR12, F03."""
    if not text:
        return []
    out: list[str] = []
    for letters, digits in _CODE_RE.findall(text):
        code = f"{letters.upper()}{digits}"
        if code not in out:
            out.append(code)
    return out[:6]


def _text_has_code(text: str | None, codes: list[str]) -> bool:
    return bool(codes) and any(c in _extract_codes(text) for c in codes)


class PartSuggestionOut(BaseModel):
    part_id: str
    sku: str
    name: str
    unit: str
    times: int = 0  # hány korábbi munkalapon építették be
    last_used: datetime | None = None
    on_vehicle: float = 0.0  # ennyi van belőle a szerelő autóján
    price_net: float | None = None


class KnowledgeHitOut(BaseModel):
    title: str
    content: str
    machine_label: str


class PartSuggestionsOut(BaseModel):
    machine_label: str | None
    codes: list[str]
    history: list[PartSuggestionOut]  # ugyanazon típus + ugyanazon kód korábbi beépítései
    compatible: list[PartSuggestionOut]  # a típushoz kompatibilisnek jelölt cikkek
    knowledge: list[KnowledgeHitOut]


@me_router.get("/{task_id}/part-suggestions", response_model=PartSuggestionsOut)
async def my_part_suggestions(
    task_id: str,
    q: str | None = Query(default=None, max_length=200),
    db: AsyncSession = Depends(get_db),
    emp: Employee = Depends(get_own_employee),
    user: User = Depends(get_current_user),
):
    """Alkatrész-javaslat a munkalaphoz a hibakód + géptípus alapján (132. kör).
    Forrás: ugyanazon típus korábbi munkalapjai, amelyeken ugyanaz a hibakód
    szerepelt → ott beépített alkatrészek gyakoriság szerint; a cikktörzs
    compatible_models mezője; a tudástár. Jelzi, mi van a szerelő autóján."""
    from app.models import KnowledgeEntry, Part, PartsMovement, PartsStock, PartsWarehouse
    from app.services.wfm.kb_auto import machine_label

    task = await _own_task_or_404(db, emp, task_id)
    ws = await _get_worksheet(db, task.id)
    asset = None
    if ws is not None and ws.asset_id:
        asset = (await db.execute(select(Asset).where(Asset.id == ws.asset_id))).scalar_one_or_none()
    label = machine_label(asset.manufacturer, asset.name) if asset else None
    codes = _extract_codes(q) or _extract_codes(ws.problem_text if ws else None)

    # a szerelő autója → mi van kéznél
    on_vehicle: dict[uuid.UUID, float] = {}
    van = (
        await db.execute(
            select(PartsWarehouse).where(
                PartsWarehouse.kind == "vehicle", PartsWarehouse.owner_user_id == user.id
            )
        )
    ).scalars().first()
    if van is not None:
        for pid, qty in (
            await db.execute(
                select(PartsStock.part_id, sa_func.sum(PartsStock.quantity))
                .where(PartsStock.warehouse_id == van.id)
                .group_by(PartsStock.part_id)
            )
        ).all():
            on_vehicle[pid] = float(qty or 0)

    def _out(p: Part, times: int = 0, last: datetime | None = None) -> PartSuggestionOut:
        return PartSuggestionOut(
            part_id=str(p.id), sku=p.sku, name=p.name, unit=p.unit, times=times, last_used=last,
            on_vehicle=on_vehicle.get(p.id, 0.0), price_net=p.price_net,
        )

    # 1) előzmény: ugyanazon típus (gyártó+név vagy modell) korábbi munkalapjai
    history: list[PartSuggestionOut] = []
    if asset is not None and codes:
        same_type = select(Asset.id).where(Asset.name == asset.name)
        if asset.model:
            same_type = select(Asset.id).where((Asset.name == asset.name) | (Asset.model == asset.model))
        ws_rows = (
            await db.execute(
                select(Worksheet.id, Worksheet.problem_text, Worksheet.solution_text, Worksheet.work_description)
                .where(Worksheet.asset_id.in_(same_type), Worksheet.id != ws.id)
            )
        ).all()
        hit_ws = [
            r[0] for r in ws_rows
            if _text_has_code(r[1], codes) or _text_has_code(r[2], codes) or _text_has_code(r[3], codes)
        ]
        if hit_ws:
            rows = (
                await db.execute(
                    select(Part, sa_func.count(sa_func.distinct(PartsMovement.worksheet_id)), sa_func.max(PartsMovement.created_at))
                    .join(PartsMovement, PartsMovement.part_id == Part.id)
                    .where(
                        PartsMovement.worksheet_id.in_(hit_ws),
                        PartsMovement.kind == "use",
                        PartsMovement.quantity_delta < 0,
                    )
                    .group_by(Part.id)
                )
            ).all()
            history = sorted(
                (_out(p, int(times), last) for p, times, last in rows),
                key=lambda s: (-s.times, s.name),
            )[:10]

    # 2) kompatibilis cikkek a cikktörzsből (compatible_models JSON-lista)
    compatible: list[PartSuggestionOut] = []
    if label:
        needles = {label.lower(), asset.name.lower()} if asset else {label.lower()}
        if asset and asset.model:
            needles.add(asset.model.lower())
        seen = {s.part_id for s in history}
        parts = (
            await db.execute(select(Part).where(Part.is_active.is_(True), Part.compatible_models.is_not(None)))
        ).scalars().all()
        for p in parts:
            models = [str(m).lower() for m in (p.compatible_models or [])]
            if str(p.id) in seen or not models:
                continue
            if any(n and (n in m or m in n) for m in models for n in needles):
                compatible.append(_out(p))
        compatible.sort(key=lambda s: (-s.on_vehicle, s.name))
        compatible = compatible[:10]

    # 3) tudástár: a típushoz tartozó bejegyzések, amelyekben a kód szerepel
    knowledge: list[KnowledgeHitOut] = []
    if label:
        entries = (
            await db.execute(
                select(KnowledgeEntry)
                .where(KnowledgeEntry.machine_label.ilike(f"%{label}%"))
                .order_by(KnowledgeEntry.updated_at.desc())
                .limit(50)
            )
        ).scalars().all()
        for e in entries:
            if not codes or _text_has_code(e.title, codes) or _text_has_code(e.content, codes):
                knowledge.append(KnowledgeHitOut(title=e.title, content=e.content[:600], machine_label=e.machine_label))
            if len(knowledge) >= 5:
                break

    return PartSuggestionsOut(machine_label=label, codes=codes, history=history, compatible=compatible, knowledge=knowledge)


@me_router.get("/{task_id}/worksheet/pdf")
async def my_worksheet_pdf(
    task_id: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
    emp: Employee = Depends(get_own_employee),
    user: User = Depends(get_current_user),
):
    """A dolgozó letöltheti/megoszthatja a saját munkalapja PDF-jét (telefonon).
    KSZ-munkalapnál a BELSŐ példányt kapja (a saját költségeivel) — az ügyfél
    −1-es példányát (a mi árainkkal) a képviselő küldi, a külsős szerviz a mi
    árainkat sosem láthatja."""
    task = await _own_task_or_404(db, emp, task_id)
    pdf, serial = await _build_worksheet_pdf(db, task, "worker")
    await record_audit(
        db, actor=user, action="worksheet.pdf_self", entity_type="worksheet",
        entity_id=serial, request=request,
    )
    await db.commit()
    return _pdf_response(pdf, serial)


@me_router.post("/{task_id}/worksheet/email")
async def my_email_worksheet(
    task_id: str,
    body: WorksheetEmailBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
    emp: Employee = Depends(get_own_employee),
    user: User = Depends(get_current_user),
):
    """A dolgozó elküldi a saját munkalapja PDF-jét emailben (pl. az ügyfélnek)."""
    task = await _own_task_or_404(db, emp, task_id)
    pdf, serial = await _build_worksheet_pdf(db, task)
    await _email_worksheet_pdf(db, body.to, pdf, serial)
    await record_audit(
        db, actor=user, action="worksheet.email_self", entity_type="worksheet",
        entity_id=serial, detail={"to": body.to}, request=request,
    )
    await db.commit()
    return {"ok": True}


@me_router.post("/{task_id}/worksheet/from-photo", response_model=PhotoFillOut)
async def my_worksheet_from_photo(
    task_id: str,
    body: PhotoFillBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
    emp: Employee = Depends(get_own_employee),
    user: User = Depends(get_current_user),
):
    """A dolgozó lefotózza a papír munkalapot/jegyzetet → az AI előkitölti a
    munkaleírást, anyagokat, órákat (a dolgozó ellenőrzi és menti)."""
    task = await _own_task_or_404(db, emp, task_id)
    result = await _extract_worksheet_from_photo(db, body.image)
    await record_audit(
        db, actor=user, action="worksheet.photo_fill_self", entity_type="task",
        entity_id=str(task.id), request=request,
    )
    await db.commit()
    return result


# ─── Ügyfél-árajánlat a javítási konstrukciókból (publikus link) ─────────────


class QuoteSendBody(BaseModel):
    # Több cím vesszővel/pontosvesszővel (db347fbd) — minden címre megy a link
    to: str = Field(min_length=3, max_length=512)

    @field_validator("to")
    @classmethod
    def _emails(cls, v: str) -> str:
        from app.services.wfm.email_service import split_addresses

        items = split_addresses(v)
        if not items or any(not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", e) for e in items):
            raise ValueError("tasks.bad_quote_email")
        return ", ".join(items)


@router.post("/{task_id}/worksheet/send-quote", response_model=WorksheetOut)
async def send_worksheet_quote(
    task_id: str,
    body: QuoteSendBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_perm("tasks")),
):
    """A felülvizsgált (ügyfél-árakkal ellátott) javítási konstrukciók
    kiküldése árajánlatként: az ügyfél a linken választ és hagy jóvá."""
    import secrets

    from app.core.config import get_settings

    task = await _get_task_or_404(db, task_id)
    ws = await _get_worksheet(db, task.id)
    if ws is None:
        raise HTTPException(status_code=404, detail={"code": "worksheet.not_found"})
    options = [
        w for w in (ws.repair_options or [])
        if w.get("name") and w.get("price_net") is not None
    ]
    if not options:
        raise HTTPException(status_code=422, detail={"code": "worksheet.quote_no_options"})
    if ws.quote_status in ("accepted", "declined"):
        raise HTTPException(status_code=422, detail={"code": "worksheet.quote_already_accepted"})

    if not ws.quote_token:
        ws.quote_token = secrets.token_urlsafe(32)
    ws.quote_status = "sent"
    ws.quote_email = str(body.to)
    ws.quote_sent_at = datetime.now(UTC)
    ws.quote_sent_by = actor.id  # 152. kör: az ő aláírása kerül a hivatalos PDF-re
    if not ws.quote_serial:  # 145. kör: hivatalos ajánlat-sorszám a kiküldéskor
        ws.quote_serial = await _next_quote_serial(db)
    link = f"{get_settings().frontend_origin.rstrip('/')}/munkalap-ajanlat/{ws.quote_token}"

    smtp = await load_smtp_config(db)
    if smtp is None:
        raise HTTPException(status_code=422, detail={"code": "settings.email_not_configured"})
    lines = [
        "Tisztelt Ügyfelünk!",
        "",
        f"A(z) {ws.serial} munkalaphoz javítási árajánlatot készítettünk.",
        "Az alábbi linken megtekintheti a választható javítási konstrukciókat,",
        "és kiválaszthatja az Önnek megfelelőt:",
        "",
        link,
        "",
        "A kiválasztás után szervizünk azonnal megkezdi a javítást.",
        "",
        "Üdvözlettel,",
        "X-Presso szerviz",
    ]
    # Az árajánlat is megy az átvételi lapon rögzített címre is (a3ea5d99).
    quote_to = _merge_emails(str(body.to), await _intake_client_email(db, ws))
    try:
        ok = await send_email(
            smtp, quote_to, f"Javítási árajánlat — {ws.serial}", "\n".join(lines), raise_refused=True,
        )
    except EmailRecipientsRefused as exc:
        raise HTTPException(status_code=502, detail=_refused_detail(exc))
    if not ok:
        raise HTTPException(status_code=502, detail={"code": "settings.email_send_failed"})
    await record_audit(
        db, actor=actor, action="worksheet.quote_sent", entity_type="worksheet",
        entity_id=ws.serial, detail={"to": quote_to, "options": len(options)},
        request=request,
    )
    # aláírás nélkül a hivatalos PDF-en üres az aláírás helye — jelezzük a kiküldőnek
    pdf_settings = await _worksheet_pdf_settings(db) or {}
    signature_missing = not (
        _signature_sample_bytes(actor.signature_sample) or pdf_settings.get("signature_bytes")
    )
    await db.commit()
    await db.refresh(ws)
    out = _worksheet_out(ws)
    out.quote_signature_missing = signature_missing
    return out


async def _ws_by_quote_token(db: AsyncSession, token: str) -> Worksheet:
    if not token or len(token) < 16:
        raise HTTPException(status_code=404, detail={"code": "quote.not_found"})
    ws = (
        await db.execute(select(Worksheet).where(Worksheet.quote_token == token))
    ).scalar_one_or_none()
    if ws is None or ws.quote_status == "none":
        raise HTTPException(status_code=404, detail={"code": "quote.not_found"})
    return ws


@quote_public_router.get("/{token}")
async def public_worksheet_quote(token: str, db: AsyncSession = Depends(get_db)):
    """Publikus árajánlat-nézet — KIZÁRÓLAG az ügyfél-árakkal (cost_net soha)."""
    ws = await _ws_by_quote_token(db, token)
    asset_name = None
    if ws.asset_id is not None:
        a = (
            await db.execute(select(Asset).where(Asset.id == ws.asset_id))
        ).scalar_one_or_none()
        if a is not None:
            asset_name = f"{a.name} — {a.manufacturer}" if a.manufacturer else a.name
    row = (
        await db.execute(select(WorksheetSettings).where(WorksheetSettings.id == 1))
    ).scalar_one_or_none()
    from app.services.wfm.worksheet_pdf import DEFAULT_SURVEY_FEE

    survey_fee = (row.survey_fee if row and row.survey_fee is not None else DEFAULT_SURVEY_FEE)
    return {
        "serial": ws.serial,
        "status": ws.quote_status,
        "machine": asset_name,
        "client_name": ws.client_name,
        "company_name": row.company_name if row else None,
        "selected_name": ws.quote_selected_name,
        "accepted_at": ws.quote_accepted_at,
        # Gazdasági totálkár: csak két opció — bevizsgálási díj VAGY lemondás.
        "total_loss": ws.total_loss,
        # A szervizes ügyfélnek szánt megjegyzése — az ajánlat-oldalon is látszik
        "public_note": ws.public_note,
        # 145. kör: hivatalos ajánlat — sorszám, érvényesség (10 munkanap), PO-szám
        "quote_serial": ws.quote_serial,
        "quote_sent_at": ws.quote_sent_at,
        "valid_until": (
            __import__("app.services.wfm.quote_pdf", fromlist=["add_working_days"]).add_working_days(
                ws.quote_sent_at.date(), 10
            ).isoformat() if ws.quote_sent_at else None
        ),
        "po_number": ws.po_number,
        # Mindig felkínált opció: "nem kérem a javítást" — felmérési díjjal.
        "survey_fee_net": survey_fee,
        "survey_fee_gross": round(survey_fee * 1.27, 0),
        "options": [
            {
                "name": w.get("name"),
                "price_net": w.get("price_net"),
                "price_gross": round(float(w["price_net"]) * 1.27, 0) if w.get("price_net") is not None else None,
            }
            for w in (ws.repair_options or [])
            if w.get("name") and w.get("price_net") is not None
        ],
    }


class QuoteAcceptBody(BaseModel):
    # decline=True: az ügyfél NEM kéri a javítást — a felmérési díjat vállalja.
    # renounce=True (csak totálkárnál): lemond a gép tulajdonjogáról — díjmentes.
    option_name: str | None = Field(default=None, max_length=256)
    accepted_by: str = Field(min_length=2, max_length=256)
    decline: bool = False
    renounce: bool = False
    # 145. kör: az ügyfél megrendelői PO-száma (opcionális; utólag a cég szerkeszti)
    po_number: str | None = Field(default=None, max_length=64)


@quote_public_router.post("/{token}/accept")
async def public_worksheet_quote_accept(
    token: str,
    body: QuoteAcceptBody,
    db: AsyncSession = Depends(get_db),
):
    """Az ügyfél kiválasztja és jóváhagyja az egyik konstrukciót — VAGY a
    javítást nem kéri (decline), és a felmérési díjat vállalja. Elfogadásnál
    a munkalapon már csak a kiválasztott opció szerepel; a szervizes
    értesítést kap (ár nélkül!)."""
    ws = await _ws_by_quote_token(db, token)
    if ws.quote_status in ("accepted", "declined"):
        raise HTTPException(status_code=422, detail={"code": "quote.already_accepted"})
    all_options = list(ws.repair_options or [])

    if body.renounce:
        # Csak totálkáros gépnél: az ügyfél lemond a gép tulajdonjogáról —
        # díjmentes, semmilyen tétel nem kerül a munkalapra.
        if not ws.total_loss:
            raise HTTPException(status_code=422, detail={"code": "quote.bad_option"})
        selected_label = "Lemondott a gép tulajdonjogáról (díjmentes)"
        ws.repair_options = []
        ws.works = list(ws.works or []) + [
            {"name": "Az ügyfél lemondott a gép tulajdonjogáról — díjmentes",
             "cost_net": None, "price_net": 0}
        ]
        ws.quote_status = "declined"
        ws.quote_selected_name = selected_label
    elif body.decline:
        # "Nem kérem a javítást" — a felmérési díj fizetendő.
        from app.services.wfm.worksheet_pdf import DEFAULT_SURVEY_FEE

        row = (
            await db.execute(select(WorksheetSettings).where(WorksheetSettings.id == 1))
        ).scalar_one_or_none()
        survey_fee = row.survey_fee if row and row.survey_fee is not None else DEFAULT_SURVEY_FEE
        selected_label = "Nem kéri a javítást — felmérési díj"
        ws.repair_options = []
        ws.works = list(ws.works or []) + [
            {"name": "Felmérési díj (a javítást az ügyfél nem kérte)",
             "cost_net": None, "price_net": survey_fee}
        ]
        ws.quote_status = "declined"
        ws.quote_selected_name = selected_label
    else:
        if not (body.option_name or "").strip():
            raise HTTPException(status_code=422, detail={"code": "quote.bad_option"})
        chosen = next(
            (
                w for w in all_options
                if (w.get("name") or "").strip() == body.option_name.strip()
                and w.get("price_net") is not None
            ),
            None,
        )
        if chosen is None:
            raise HTTPException(status_code=422, detail={"code": "quote.bad_option"})
        ws.repair_options = [chosen]  # a rendszerben már csak a kiválasztott él
        ws.quote_status = "accepted"
        ws.quote_selected_name = chosen.get("name")
        selected_label = chosen.get("name") or ""

    ws.quote_accepted_by = body.accepted_by.strip()
    ws.quote_accepted_at = datetime.now(UTC)
    if body.po_number is not None and body.po_number.strip():
        ws.po_number = body.po_number.strip()[:64]
    task = (
        await db.execute(select(Task).where(Task.id == ws.task_id))
    ).scalar_one_or_none()
    db.add(AuditEvent(
        action="worksheet.quote_declined" if (body.decline or body.renounce) else "worksheet.quote_accepted",
        entity_type="worksheet",
        entity_id=ws.serial,
        detail={
            "selected": selected_label,
            "accepted_by": ws.quote_accepted_by,
            "all_options": [
                {"name": w.get("name"), "price_net": w.get("price_net")} for w in all_options
            ],
        },
    ))
    await db.commit()

    # Szervizes értesítése (ár NÉLKÜL).
    if task is not None:
        try:
            from app.services.wfm.telegram import send_personal

            emp = (
                await db.execute(select(Employee).where(Employee.id == task.employee_id))
            ).scalar_one_or_none()
            if emp is not None:
                if body.renounce:
                    msg = (
                        f"⚫ Az ügyfél LEMONDOTT a gép tulajdonjogáról: {ws.serial}.\n"
                        "A gép nálunk marad — javítani nem kell."
                    )
                elif body.decline:
                    msg = (
                        f"🔴 Az ügyfél NEM kéri a javítást: {ws.serial}.\n"
                        "A gépet ne javítsd — összeszerelés után visszaadandó."
                    )
                else:
                    msg = (
                        f"🟢 Árajánlat elfogadva: {ws.serial} — a munka kezdhető!\n"
                        f"Kiválasztott konstrukció: {selected_label}"
                    )
                # Kattintható link egyenesen a feladatra
                from app.core.config import get_settings as _gs2

                link = (
                    f"{_gs2().frontend_origin.rstrip('/')}/feladataim?task={task.id}"
                )
                await send_personal(db, emp, f"{msg}\n🔗 {link}")
        except Exception:
            import logging

            logging.getLogger(__name__).warning("quote accept notify failed", exc_info=True)
        try:
            from app.services.wfm.automation import fire_event

            fire_event("worksheet.quote_accepted", {
                "_task_id": str(ws.task_id),
                "sorszam": ws.serial,
                "cim": task.title,
                "ugyfel": ws.client_name or "",
                "opcio": selected_label,
                "elfogado": ws.quote_accepted_by or "",
            })
        except Exception:
            pass
    return {"ok": True, "selected": selected_label, "declined": body.decline}


@quote_public_router.get("/{token}/pdf")
async def public_worksheet_quote_pdf(
    token: str,
    option: int = Query(default=1, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
):
    """Hivatalos javítási árajánlat PDF egy konstrukcióhoz (145. kör) — az
    ügyfél a linkről letölti/kinyomtatja; aláírás + bélyegző a beállításokból."""
    ws = await _ws_by_quote_token(db, token)
    try:
        pdf, serial = await _build_quote_pdf(db, ws, option)
    except ValueError:
        raise HTTPException(status_code=404, detail={"code": "quote.not_found"})
    return Response(content=pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="arajanlat_{serial}.pdf"'})


class PoBody(BaseModel):
    po_number: str | None = Field(default=None, max_length=64)


@router.patch("/{task_id}/worksheet/po", response_model=WorksheetOut)
async def set_worksheet_po(
    task_id: str,
    body: PoBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_perm("tasks")),
):
    """Az ügyfél PO-számának utólagos szerkesztése (elgépelés / később kapott PO)."""
    task = await _get_task_or_404(db, task_id)
    ws = await _get_worksheet(db, task.id)
    if ws is None:
        raise HTTPException(status_code=404, detail={"code": "worksheet.not_found"})
    ws.po_number = (body.po_number or "").strip()[:64] or None
    await record_audit(
        db, actor=actor, action="worksheet.po_update", entity_type="worksheet",
        entity_id=ws.serial, detail={"po_number": ws.po_number}, request=request,
    )
    await db.commit()
    await db.refresh(ws)
    return _worksheet_out(ws)


@router.get("/{task_id}/worksheet/quote-pdf")
async def worksheet_quote_pdf(
    task_id: str,
    option: int = Query(default=1, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_perm("tasks")),
):
    """A hivatalos árajánlat-PDF belülről (ugyanaz, mint az ügyfél linkje)."""
    task = await _get_task_or_404(db, task_id)
    ws = await _get_worksheet(db, task.id)
    if ws is None:
        raise HTTPException(status_code=404, detail={"code": "worksheet.not_found"})
    try:
        pdf, serial = await _build_quote_pdf(db, ws, option)
    except ValueError:
        raise HTTPException(status_code=422, detail={"code": "quote.bad_option"})
    return Response(content=pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="arajanlat_{serial}.pdf"'})


# ─── Gép elhozva a szerelőtől → az ügyfél értesítése (átvehető) ──────────────


class PickupBody(BaseModel):
    to: EmailStr | None = None  # None → a munkalapon tárolt ajánlat-email


@router.get("/{task_id}/worksheet/quote-history")
async def worksheet_quote_history(
    task_id: str,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_perm("tasks")),
):
    """Az ajánlat teljes előzménye: felkínált konstrukciók + ki/mikor/melyiket
    fogadta el (d925d451). 404, ha még nincs döntés."""
    task = await _get_task_or_404(db, task_id)
    ws = await _get_worksheet(db, task.id)
    if ws is None:
        raise HTTPException(status_code=404, detail={"code": "worksheet.not_found"})
    history = await _quote_history(db, ws)
    if history is None:
        raise HTTPException(status_code=404, detail={"code": "quote.no_history"})
    return history


@router.post("/{task_id}/worksheet/picked-up", response_model=WorksheetOut)
async def worksheet_picked_up(
    task_id: str,
    body: PickupBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_perm("tasks")),
):
    """Megjelöljük, hogy a kész gépet elhoztuk a külsős szerelőtől, és az
    ügyfélnek e-mail megy: a javítás elkészült, a gép átvehető."""
    task = await _get_task_or_404(db, task_id)
    ws = await _get_worksheet(db, task.id)
    if ws is None:
        raise HTTPException(status_code=404, detail={"code": "worksheet.not_found"})
    if ws.picked_up_at is not None:
        raise HTTPException(status_code=422, detail={"code": "worksheet.already_picked_up"})
    # Az átvételi lapon rögzített címre MINDIG megy az értesítő — a kézzel
    # megadott / korábbi ajánlat-cím mellett (a3ea5d99).
    to = _merge_emails(
        (str(body.to) if body.to else None) or ws.quote_email,
        await _intake_client_email(db, ws),
    )
    if not to:
        raise HTTPException(status_code=422, detail={"code": "worksheet.pickup_no_email"})

    smtp = await load_smtp_config(db)
    if smtp is None:
        raise HTTPException(status_code=422, detail={"code": "settings.email_not_configured"})
    machine = ""
    if ws.asset_id is not None:
        a = (
            await db.execute(select(Asset).where(Asset.id == ws.asset_id))
        ).scalar_one_or_none()
        if a is not None:
            machine = f"{a.name} — {a.manufacturer}" if a.manufacturer else a.name
    row = (
        await db.execute(select(WorksheetSettings).where(WorksheetSettings.id == 1))
    ).scalar_one_or_none()
    company = (row.company_name if row else None) or "X-Presso"
    lines = [
        "Tisztelt Ügyfelünk!",
        "",
        f"Örömmel értesítjük, hogy a(z) {ws.serial} munkalapon szereplő"
        + (f" készülék ({machine})" if machine else " készülék")
        + " javítása elkészült.",
        "",
        "A gép átvehető üzletünkben, nyitvatartási időben.",
        "",
    ] + _pickup_phone_lines(row) + _rating_lines(ws) + [
        "Üdvözlettel,",
        company,
    ]
    try:
        ok = await send_email(
            smtp, to, f"A javítás elkészült — a gép átvehető ({ws.serial})", "\n".join(lines),
            raise_refused=True,
        )
    except EmailRecipientsRefused as exc:
        raise HTTPException(status_code=502, detail=_refused_detail(exc))
    if not ok:
        raise HTTPException(status_code=502, detail={"code": "settings.email_send_failed"})

    ws.picked_up_at = datetime.now(UTC)
    await record_audit(
        db, actor=actor, action="worksheet.picked_up", entity_type="worksheet",
        entity_id=ws.serial, detail={"to": to}, request=request,
    )
    await db.commit()
    await db.refresh(ws)
    try:
        from app.services.wfm.automation import fire_event

        fire_event("worksheet.picked_up", {
            "_task_id": str(ws.task_id),
            "sorszam": ws.serial,
            "ugyfel": ws.client_name or "",
            "gep_nev": machine,
        })
    except Exception:
        pass
    return _worksheet_out(ws)


# ─── Átadás az ügyfélnek (kész gép a boltban, fizetés + számla + lezárás) ────


def _handover_items(ws: Worksheet) -> list[dict]:
    """A vevő által fizetendő tételek — KIZÁRÓLAG a mi áraink (price_net).

    Elfogadott (vagy lezárt) árajánlatnál a kiválasztott konstrukció ára
    MINDENT tartalmaz: ilyenkor csak az + a karbantartási díj fizetendő, a
    tételes munkadíjak és az alkatrészek ára nem duplázódhat rá."""
    accepted = [
        {"name": w.get("name") or "Javítás", "amount_net": float(w["price_net"])}
        for w in (ws.repair_options or [])
        if w.get("price_net") is not None
    ]
    items: list[dict] = []
    if (ws.quote_status or "none") in ("accepted", "declined") and accepted:
        items.extend(accepted)
    else:
        for w in ws.works or []:
            if w.get("price_net") is not None:
                items.append({"name": w.get("name") or "Munkadíj", "amount_net": float(w["price_net"])})
        items.extend(accepted)
        for m in ws.materials or []:
            if m.get("price_net") is not None:
                try:
                    qty = float(str(m.get("qty", "1")).replace(",", "."))
                except ValueError:
                    qty = 1.0
                items.append({
                    "name": m.get("name") or "Anyag",
                    "amount_net": float(m["price_net"]) * (qty if qty > 0 else 1.0),
                })
    if (ws.maintenance_fee or 0) > 0 and not ws.fee_discount:
        items.append({"name": "Karbantartási díj", "amount_net": float(ws.maintenance_fee)})
    return items


def _pickup_phone_lines(row) -> list[str]:
    """Az elkészült-gép értesítő időpont-egyeztető mondata (155. kör, c15e4a82):
    a telefonszám a Beállítások → munkalap „értesítő telefonszám” mezőjéből;
    üresen a mondat elmarad (nincs beégetett szám)."""
    phone = ((getattr(row, "pickup_phone", None) or "") if row is not None else "").strip()
    if not phone:
        return []
    return [
        f"Kérjük, időpont-egyeztetéshez hívja kollégánkat a {phone} telefonszámon,",
        "hogy mikor tudjuk átadni az elkészült készüléket.",
        "",
    ]


async def _handover_row(db: AsyncSession, task: Task, ws: Worksheet) -> dict:
    from app.services.wfm.counter_reading import reading_text

    machine = None
    a = None
    if ws.asset_id is not None:
        a = (
            await db.execute(select(Asset).where(Asset.id == ws.asset_id))
        ).scalar_one_or_none()
        if a is not None:
            machine = f"{a.name} — {a.manufacturer}" if a.manufacturer else a.name
    items = _handover_items(ws)
    total = round(sum(i["amount_net"] for i in items), 2)
    # 173. kör: átvételkori számláló (az átvételi elismervényről) + átadáskori + lefőzött adag
    intake_counter = None
    intake_counters = None
    if task.intake_id is not None:
        from app.models import MachineIntake

        it = (await db.execute(select(MachineIntake).where(MachineIntake.id == task.intake_id))).scalar_one_or_none()
        if it is not None:
            intake_counter, intake_counters = it.counter, it.counters
    brewed = (
        ws.handover_counter - intake_counter
        if ws.handover_counter is not None and intake_counter is not None and ws.handover_counter >= intake_counter
        else None
    )
    return {
        "task_id": str(task.id),
        "serial": ws.serial,
        "counter_count": int(getattr(a, "counter_count", 1) or 1) if a is not None else 1,
        "counter_names": list(getattr(a, "counter_names", None) or []) if a is not None else [],
        "intake_counter": intake_counter,
        "intake_counters": intake_counters,
        "intake_counter_text": reading_text(a, intake_counter, intake_counters),
        "handover_counter": ws.handover_counter,
        "handover_counters": ws.handover_counters,
        "handover_counter_text": reading_text(a, ws.handover_counter, ws.handover_counters),
        "brewed_portions": brewed,
        "title": task.title,
        "machine": machine,
        "client_name": ws.client_name,
        "client_location": ws.client_location,
        "quote_email": ws.quote_email,
        "quote_status": ws.quote_status,
        "picked_up_at": ws.picked_up_at,
        "handed_over_at": ws.handed_over_at,
        "handover_discount": ws.handover_discount,
        "handover_payment_method": ws.handover_payment_method,
        "handover_document_id": ws.handover_document_id,
        "items": items,
        "total_net": total,
        "total_gross": round(total * 1.27, 0),
    }


async def _quote_history(db: AsyncSession, ws: Worksheet) -> dict | None:
    """Ajánlat-előzmény (d925d451): az ÖSSZES felkínált konstrukció + ki,
    mikor, melyiket fogadta el. A publikus elfogadás után a munkalapon már
    csak a kiválasztott opció marad — a teljes lista az audit-eseményből."""
    if (ws.quote_status or "none") not in ("accepted", "declined"):
        return None
    ev = (
        await db.execute(
            select(AuditEvent)
            .where(
                AuditEvent.entity_type == "worksheet",
                AuditEvent.entity_id == ws.serial,
                AuditEvent.action.in_((
                    "worksheet.quote_accepted",
                    "worksheet.quote_declined",
                    "worksheet.quote_accept_internal",
                )),
            )
            .order_by(AuditEvent.created_at.desc())
            .limit(1)
        )
    ).scalars().first()
    options = None
    if ev is not None and isinstance(ev.detail, dict):
        options = ev.detail.get("all_options")
    if not options:  # belső elfogadásnál a munkalapon megvan az összes opció
        options = [
            {"name": w.get("name"), "price_net": w.get("price_net")}
            for w in (ws.repair_options or [])
        ]
    return {
        "status": ws.quote_status,
        "selected": ws.quote_selected_name,
        "accepted_by": ws.quote_accepted_by,
        "accepted_at": ws.quote_accepted_at.isoformat() if ws.quote_accepted_at else None,
        "options": options,
    }


def _emp_display(e: Employee) -> str:
    """Dolgozó megjelenítési neve: alvállalkozó cégnél a CÉG neve."""
    if e.is_company and (e.company_name or "").strip():
        return e.company_name.strip()
    return f"{e.last_name} {e.first_name}"


def _service_fee_total(ws: Worksheet) -> float:
    """A külsős szerelőnek járó javítási díj egy munkalapon (nettó).

    Elfogadott árajánlatnál az ELFOGADOTT konstrukció költsége (cost_net) a
    mérvadó — a tételes munkadíjak annak bontásai, NEM adódnak hozzá
    (különben duplázódna a díj, ce3a0ae4). El nem fogadott konstrukció csak
    ajánlat, az sem fizetendő. Anyagköltség mindig hozzáadódik."""
    opts_cost = sum(
        float(w["cost_net"]) for w in (ws.repair_options or [])
        if w.get("cost_net") is not None
    )
    total = 0.0
    if (ws.quote_status or "none") == "accepted" and opts_cost:
        total += opts_cost
    else:
        for w in ws.works or []:
            if w.get("cost_net") is not None:
                total += float(w["cost_net"])
    for m in ws.materials or []:
        if m.get("cost_net") is not None:
            try:
                qty = float(str(m.get("qty", "1")).replace(",", "."))
            except ValueError:
                qty = 1.0
            total += float(m["cost_net"]) * (qty if qty > 0 else 1.0)
    return round(total, 2)


@router.get("/my-technicians")
async def my_company_technicians(
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(get_current_user),
):
    """A bejelentkezett alvállalkozó CÉG szerelő-névsora — a munkalap
    Szerelő mezőjének javaslataihoz (d8bde9e6). Nem cégnél üres lista."""
    emp = (
        await db.execute(select(Employee).where(Employee.user_id == actor.id))
    ).scalars().first()
    if emp is None or not emp.is_company:
        return []
    return emp.company_technicians or []


@router.get("/service-handover/list", dependencies=[Depends(require_module("pickup"))])
async def service_handover_list(
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_perm("pickup")),
):
    """A külsős szerelőnél lévő (még el nem hozott) KSZ-gépek, szerelőnként
    csoportosítható: munkalap + gép + ügyfél + a szerelőnek járó díj."""
    rows = (
        await db.execute(
            select(Worksheet, Task)
            .join(Task, Task.id == Worksheet.task_id)
            .where(
                Worksheet.external_service.is_(True),
                Worksheet.picked_up_at.is_(None),
            )
            .order_by(Worksheet.created_at)
            .limit(300)
        )
    ).all()
    emp_ids = {t.employee_id for _, t in rows}
    emp_names: dict = {}
    if emp_ids:
        for e in (
            await db.execute(select(Employee).where(Employee.id.in_(emp_ids)))
        ).scalars():
            emp_names[e.id] = _emp_display(e)
    out = []
    for ws, task in rows:
        out.append({
            "task_id": str(task.id),
            "serial": ws.serial,
            "title": task.title,
            "client_name": ws.client_name,
            "employee_id": str(task.employee_id),
            "employee_name": emp_names.get(task.employee_id),
            "quote_status": ws.quote_status or "none",
            "technician": ws.technician_name,
            "completed": bool((ws.work_description or "").strip()),
            "fee_total": _service_fee_total(ws),
            "quote_email": ws.quote_email,
        })
    return out


class ServicePickupBody(BaseModel):
    task_ids: list[str] = Field(min_length=1, max_length=100)
    notify: bool = True  # ügyfél-email: a készülék átvehető
    # Átadáskor készpénzben kifizetett összeg a szerelőnek — levonódik a
    # kitöltő dolgozó kasszájából ÉS a szerelő folyószámlájáról. Lehet
    # kevesebb vagy több is, mint a járandóság (az egyenleg +/−/0).
    paid_amount: float | None = Field(default=None, ge=0, le=10_000_000)
    # átutalás: a szerelő folyószámlájára könyveljük, de készpénz-mozgás NINCS (92ed8779)
    payment_method: str = Field(default="cash", pattern="^(cash|transfer)$")


@router.post("/service-handover/pickup", dependencies=[Depends(require_module("pickup"))])
async def service_handover_pickup(
    body: ServicePickupBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_perm("pickup")),
):
    """A szerelő átadja nekünk a nála lévő kész gépeket (tömegesen): a
    munkalapok elhozottá válnak, az ügyfelek (best-effort) emailt kapnak,
    és összesítjük, mennyi javítási díj jár a szerelőnek."""
    from app.services.wfm.email_service import load_smtp_config, send_email

    smtp = await load_smtp_config(db) if body.notify else None
    picked = 0
    fee_total = 0.0
    fees_by_emp: dict = {}
    serials = []
    for tid in body.task_ids:
        try:
            task = await _get_task_or_404(db, tid)
        except HTTPException:
            continue
        ws = await _get_worksheet(db, task.id)
        if ws is None or not ws.external_service or ws.picked_up_at is not None:
            continue
        ws.picked_up_at = datetime.now(UTC)
        picked += 1
        serials.append(ws.serial)
        fee = _service_fee_total(ws)
        fee_total += fee
        fees_by_emp[str(task.employee_id)] = fees_by_emp.get(str(task.employee_id), 0.0) + fee
        if smtp is not None and ws.quote_email:
            try:
                ws_row = (
                    await db.execute(select(WorksheetSettings).where(WorksheetSettings.id == 1))
                ).scalar_one_or_none()
                body_lines = [
                    "Tisztelt Ügyfelünk!",
                    "",
                    f"A(z) {ws.serial} munkalapon szereplő készülék javítása"
                    " elkészült, a gép átvehető üzletünkben.",
                    "",
                ] + _pickup_phone_lines(ws_row) + _rating_lines(ws) + [
                    "Üdvözlettel,",
                    (ws_row.company_name if ws_row else None) or "Szerviz",
                ]
                await send_email(
                    smtp, ws.quote_email,
                    f"A javítás elkészült — a gép átvehető ({ws.serial})",
                    "\n".join(body_lines),
                )
            except Exception:
                import logging

                logging.getLogger(__name__).warning("pickup notify failed", exc_info=True)
    # Készpénz-kifizetés a szerelőnek: a kitöltő kasszájából költségként
    # levonódik, a szerelő folyószámláján payout-ként csökkenti a tartozást.
    if body.paid_amount and picked > 0:
        from app.models import AgentExpense, TechLedger

        # az első érintett szerelő (tipikusan egy szerelőtől veszünk át)
        first_emp = next(iter(fees_by_emp)) if fees_by_emp else None
        emp_name = ""
        if first_emp:
            e = (
                await db.execute(
                    select(Employee).where(Employee.id == uuid.UUID(first_emp))
                )
            ).scalar_one_or_none()
            emp_name = _emp_display(e) if e else ""
            db.add(TechLedger(
                employee_id=uuid.UUID(first_emp), kind="payout",
                amount=float(round(body.paid_amount)),
                note=(f"Átadáskori kifizetés ({', '.join(serials)[:200]})" if body.payment_method == "cash"
                      else f"Átadáskori kifizetés — ÁTUTALÁS, a szerelő számlázza ({', '.join(serials)[:180]})"),
                created_by=actor.id,
            ))
        if body.payment_method == "cash":
            db.add(AgentExpense(
                user_id=actor.id,
                expense_date=date.today(),
                amount_gross=float(round(body.paid_amount)),
                note=f"Szerelő-kifizetés — {emp_name}"[:512],
                entry_type="expense",
                created_by=actor.id,
            ))
    await record_audit(
        db, actor=actor, action="worksheet.service_pickup", entity_type="worksheet",
        entity_id=",".join(serials)[:256],
        detail={"count": picked, "fee_total": round(fee_total, 2),
                "paid_amount": body.paid_amount}, request=request,
    )
    await db.commit()
    return {"picked": picked, "fee_total": round(fee_total, 2), "fees_by_employee": fees_by_emp}


@router.get("/service-handover/fees", dependencies=[Depends(require_module("pickup"))])
async def service_fees(
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_perm("pickup")),
):
    """Szerelőnkénti díj-összesítés: az időszakban elhozott KSZ-munkalapok
    visszaigazolt költségei — ennyi javítási díj jár a szerelőnek."""
    q = (
        select(Worksheet, Task)
        .join(Task, Task.id == Worksheet.task_id)
        .where(
            Worksheet.external_service.is_(True),
            Worksheet.picked_up_at.is_not(None),
        )
    )
    if date_from:
        q = q.where(Worksheet.picked_up_at >= datetime.combine(date_from, time.min))
    if date_to:
        q = q.where(Worksheet.picked_up_at <= datetime.combine(date_to, time.max))
    rows = (await db.execute(q)).all()
    emp_ids = {t.employee_id for _, t in rows}
    emp_names: dict = {}
    if emp_ids:
        for e in (
            await db.execute(select(Employee).where(Employee.id.in_(emp_ids)))
        ).scalars():
            emp_names[e.id] = _emp_display(e)
    agg: dict = {}
    for ws, task in rows:
        key = str(task.employee_id)
        row = agg.setdefault(key, {
            "employee_id": key,
            "employee_name": emp_names.get(task.employee_id),
            "fee_total": 0.0, "count": 0, "serials": [],
            "costs": 0.0, "payouts": 0.0, "balance": 0.0,
            "technicians": {},
        })
        fee = _service_fee_total(ws)
        row["fee_total"] = round(row["fee_total"] + fee, 2)
        row["count"] += 1
        if len(row["serials"]) < 50:
            row["serials"].append(ws.serial)
        # Alvállalkozó CÉG bontása: melyik szerelőjük mit és mennyiért
        # csinált — a díj a cég közös folyószámláján marad (c7ef9ce9).
        tech = (ws.technician_name or "").strip()
        if tech:
            trow = row["technicians"].setdefault(
                tech, {"name": tech, "fee_total": 0.0, "count": 0, "serials": []}
            )
            trow["fee_total"] = round(trow["fee_total"] + fee, 2)
            trow["count"] += 1
            if len(trow["serials"]) < 30:
                trow["serials"].append(ws.serial)
    # Szerelő-folyószámla: a saját pénzéből vett alkatrész (+) és a
    # kifizetések (−) — az egyenleg a díjakkal együtt áll össze.
    from app.models import TechLedger

    tq = select(
        TechLedger.employee_id, TechLedger.kind,
        sa_func.coalesce(sa_func.sum(TechLedger.amount), 0.0),
    ).group_by(TechLedger.employee_id, TechLedger.kind)
    if date_from:
        tq = tq.where(TechLedger.created_at >= datetime.combine(date_from, time.min))
    if date_to:
        tq = tq.where(TechLedger.created_at <= datetime.combine(date_to, time.max))
    extra_names: set = set()
    for emp_id, kind, total in (await db.execute(tq)).all():
        key = str(emp_id)
        if key not in agg:
            agg[key] = {
                "employee_id": key, "employee_name": None,
                "fee_total": 0.0, "count": 0, "serials": [],
                "costs": 0.0, "payouts": 0.0, "balance": 0.0,
                "technicians": {},
            }
            extra_names.add(emp_id)
        if kind == "cost":
            agg[key]["costs"] = round(float(total or 0.0))
        elif kind == "payout":
            agg[key]["payouts"] = round(float(total or 0.0))
    if extra_names:
        for e in (
            await db.execute(select(Employee).where(Employee.id.in_(extra_names)))
        ).scalars():
            agg[str(e.id)]["employee_name"] = _emp_display(e)
    for row in agg.values():
        row["balance"] = round(row["fee_total"] + row["costs"] - row["payouts"])
        row["technicians"] = sorted(
            row["technicians"].values(), key=lambda tr: -tr["fee_total"]
        )
    return sorted(agg.values(), key=lambda r: -r["balance"])


class TechLedgerBody(BaseModel):
    employee_id: str
    kind: str = Field(pattern="^(cost|payout)$")
    amount: float = Field(gt=0, le=10_000_000)
    note: str | None = Field(default=None, max_length=512)
    supplier: str | None = Field(default=None, max_length=256)
    receipt_no: str | None = Field(default=None, max_length=64)


@router.post("/service-handover/ledger", dependencies=[Depends(require_module("pickup"))])
async def add_tech_ledger(
    body: TechLedgerBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_perm("pickup")),
):
    """Szerelő-folyószámla tétel: cost = a szerelő saját pénzéből vett
    alkatrész (a tartozásunkat NÖVELI), payout = készpénz-kifizetés
    (csökkenti)."""
    from app.models import TechLedger

    try:
        emp_id = uuid.UUID(body.employee_id)
    except ValueError:
        raise HTTPException(status_code=404, detail={"code": "employee.not_found"})
    emp = (
        await db.execute(select(Employee).where(Employee.id == emp_id))
    ).scalar_one_or_none()
    if emp is None:
        raise HTTPException(status_code=404, detail={"code": "employee.not_found"})
    db.add(TechLedger(
        employee_id=emp_id, kind=body.kind, amount=float(round(body.amount)),
        note=(body.note or "").strip() or None,
        supplier=(body.supplier or "").strip() or None,
        receipt_no=(body.receipt_no or "").strip() or None,
        created_by=actor.id,
    ))
    await record_audit(
        db, actor=actor, action="tech_ledger.add", entity_type="employee",
        entity_id=str(emp_id),
        detail={"kind": body.kind, "amount": body.amount, "note": body.note},
        request=request,
    )
    await db.commit()
    return {"ok": True}


@router.get("/handovers/list", dependencies=[Depends(require_module("handover"))])
async def list_handovers(
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_perm("invoicing")),
):
    """Átadásra váró (megjavított, elhozott, de még át nem adott) gépek."""
    rows = (
        await db.execute(
            select(Worksheet, Task)
            .join(Task, Task.id == Worksheet.task_id)
            .where(
                Worksheet.external_service.is_(True),
                Worksheet.picked_up_at.is_not(None),
                Worksheet.handed_over_at.is_(None),
            )
            .order_by(Worksheet.picked_up_at.desc())
            .limit(200)
        )
    ).all()
    return [await _handover_row(db, task, ws) for ws, task in rows]


@router.get("/{task_id}/handover", dependencies=[Depends(require_module("handover"))])
async def handover_detail(
    task_id: str,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_perm("invoicing")),
):
    task = await _get_task_or_404(db, task_id)
    ws = await _get_worksheet(db, task.id)
    if ws is None:
        raise HTTPException(status_code=404, detail={"code": "worksheet.not_found"})
    return await _handover_row(db, task, ws)


PAY_LABEL = {"cash": "készpénz", "card": "kártya", "transfer": "átutalás"}


class HandoverBody(BaseModel):
    payment_method: str = Field(pattern="^(cash|card|transfer)$")
    discount: bool = False  # kedvezmény → NEM készül számla
    # Átutalásnál a fizetési határidő napokban (alapból 8, átírható) — 12a07799
    due_days: int | None = Field(default=None, ge=1, le=120)
    # 173. kör (8fb91fca): számláló-állás átadáskor — KÖTELEZŐ, nem nulla
    counter: int | None = Field(default=None, ge=0)
    counters: list[int] | None = Field(default=None, max_length=99)


@router.post("/{task_id}/handover", dependencies=[Depends(require_module("handover"))])
async def do_handover(
    task_id: str,
    body: HandoverBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_perm("invoicing")),
):
    """Átadás: (opcionális) Billingó-számla készpénz/kártya fizetéssel, a gép
    átadott státuszt kap, a munkalap lezárul (a feladat done lesz)."""
    task = await _get_task_or_404(db, task_id)
    ws = await _get_worksheet(db, task.id)
    if ws is None:
        raise HTTPException(status_code=404, detail={"code": "worksheet.not_found"})
    if ws.handed_over_at is not None:
        raise HTTPException(status_code=422, detail={"code": "handover.already_done"})
    # 173. kör: számláló-állás kötelező az átadáskor (az elismervényre kerül)
    from app.services.wfm.counter_reading import validate_reading

    ho_asset = (
        await db.execute(select(Asset).where(Asset.id == ws.asset_id))
    ).scalar_one_or_none() if ws.asset_id is not None else None
    ws.handover_counter, ws.handover_counters = validate_reading(
        ho_asset, body.counter, body.counters, code="handover.counter_required"
    )
    items = _handover_items(ws)
    total = round(sum(i["amount_net"] for i in items), 2)

    document_id = None
    if not body.discount:
        if not items:
            raise HTTPException(status_code=422, detail={"code": "handover.no_items"})
        asset = None
        if ws.asset_id is not None:
            asset = (
                await db.execute(select(Asset).where(Asset.id == ws.asset_id))
            ).scalar_one_or_none()
        # 208. kör: a munkalapon megadott számlázási partner mindent felülír
        partner = await _billing_partner(db, ws)
        if partner is None and asset is not None and asset.partner_id is not None:
            partner = (
                await db.execute(select(Partner).where(Partner.id == asset.partner_id))
            ).scalar_one_or_none()
        if partner is None:
            # Ügyfél-tulajdonú gép: nincs partner-törzs — a számla az átvételi
            # elismervény (intake) ügfél-adataival készül. A Partner objektum
            # csak átmeneti váz a számlázónak, NEM kerül az adatbázisba.
            intake = None
            if task.intake_id is not None:
                from app.models import MachineIntake

                intake = (
                    await db.execute(
                        select(MachineIntake).where(MachineIntake.id == task.intake_id)
                    )
                ).scalar_one_or_none()
            client_name = (
                (intake.client_company if intake else None)
                or (intake.client_name if intake else None)
                or ws.client_name
            )
            if not client_name:
                raise HTTPException(status_code=422, detail={"code": "handover.no_partner"})
            partner = Partner(
                name=client_name,
                contact_email=(intake.client_email if intake else None),
                address=(intake.client_address if intake else None) or ws.client_location,
            )
        from app.services.wfm import invoicing

        # A számlázandó tétel MINDEN javításnál egy sor (3fe1fdcb): „Kávéfőző
        # gép javítás”, 1 db, egységár = a javítás nettó értéke, a munkalap
        # számával — a részletezés a munkalapon van.
        invoice_items = [{"name": f"Kávéfőző gép javítás (Munkalap: {ws.serial})", "amount_net": total}]
        try:
            document_id, _mode = await invoicing.create_handover_invoice(
                db, partner, serial=ws.serial, items=invoice_items,
                comment=_handover_invoice_comment(ws),
                payment_method=body.payment_method,
                due_days=(body.due_days or 8) if body.payment_method == "transfer" else None,
            )
        except ValueError:
            raise HTTPException(status_code=422, detail={"code": "settings.billingo_not_configured"})
        except Exception as exc:
            # A számlázó konkrét hibaszövege a felületre is (3fe1fdcb): pl. a
            # Billingó 422-je a partner adatainál — ne csak „Szerverhiba (502)”.
            from app.services.wfm.billingo_service import BillingoApiError

            msg = exc.message() if isinstance(exc, BillingoApiError) else str(exc)[:300]
            logging.getLogger(__name__).warning("handover invoice failed: %s", msg)
            raise HTTPException(status_code=502, detail={"code": "billingo.request_failed", "message": msg})

    # MINDEN számlát a Billingó küld ki (3fe1fdcb): nyomon követhető, ki
    # mikor nyitotta meg — a címzett a partner e-mailje / az átvételi e-mail.
    invoice_sent_to: list[str] = []
    if document_id and partner is not None:
        from app.services.wfm.email_service import split_addresses as _split

        emails = [e for e in _split(partner.contact_email) if "@" in e]
        if emails:
            try:
                await invoicing.send_invoice_email(db, document_id, emails, partner.invoicing_company)
                invoice_sent_to = emails
            except Exception:  # best-effort: a számla megvan, a küldés pótolható
                logging.getLogger(__name__).warning("handover invoice send failed", exc_info=True)
    ws.handed_over_at = datetime.now(UTC)
    ws.handover_payment_method = body.payment_method
    ws.handover_due_days = (body.due_days or 8) if body.payment_method == "transfer" else None
    ws.handover_discount = body.discount
    ws.handover_total_net = 0.0 if body.discount else total
    ws.handover_document_id = document_id
    task.status = "done"
    from app.api.worktime import stop_timers_for_task
    await stop_timers_for_task(db, task.id)
    # Kassza (12a07799): CSAK a készpénzes átadás kerül az átadó kasszájába;
    # átutalás/kártya nem; a saját tárgyi gép átadásakor mindig 0 Ft.
    own_tangible = False
    if ws.asset_id is not None:
        _a = (await db.execute(select(Asset).where(Asset.id == ws.asset_id))).scalar_one_or_none()
        own_tangible = bool(_a and _a.tangible and not _a.customer_owned)
    if body.payment_method == "cash" and not body.discount and total > 0 and not own_tangible:
        from app.models import AgentExpense

        db.add(AgentExpense(
            user_id=actor.id, expense_date=date.today(), amount_gross=float(round(total * 1.27)),
            note=f"Átadás {ws.serial} — készpénz"[:512], entry_type="deposit", created_by=actor.id,
        ))
    # A gép átadott státuszt kap
    if ws.asset_id is not None:
        asset = (
            await db.execute(select(Asset).where(Asset.id == ws.asset_id))
        ).scalar_one_or_none()
        if asset is not None:
            asset.status = "handed_over"
            from app.models import AssetMovement

            db.add(AssetMovement(
                asset_id=asset.id, action="handover",
                actor_user_id=actor.id,
                detail=f"Átadva az ügyfélnek ({ws.serial})"
                + (" — kedvezmény, számla nélkül" if body.discount
                   else f" — {PAY_LABEL.get(body.payment_method, body.payment_method)}, {total:.0f} Ft nettó"),
            ))
    await record_audit(
        db, actor=actor, action="worksheet.handed_over", entity_type="worksheet",
        entity_id=ws.serial,
        detail={"payment_method": body.payment_method, "discount": body.discount,
                "total_net": total, "document_id": document_id},
        request=request,
    )
    await db.commit()
    try:
        from app.services.wfm.automation import fire_event

        fire_event("worksheet.handed_over", {
            "_task_id": str(ws.task_id),
            "sorszam": ws.serial,
            "ugyfel": ws.client_name or "",
            "osszeg_netto": f"{total:.0f}" if not body.discount else "0",
            "fizetes_mod": PAY_LABEL.get(body.payment_method, body.payment_method),
            "kedvezmeny": "igen" if body.discount else "nem",
        })
    except Exception:
        pass
    return {"ok": True, "document_id": document_id, "total_net": total,
            "discount": body.discount, "invoice_sent_to": invoice_sent_to}


@router.get("/{task_id}/handover/receipt.pdf", dependencies=[Depends(require_module("handover"))])
async def handover_receipt_pdf(
    task_id: str,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_perm("invoicing")),
):
    """Átadás-átvételi elismervény (155. kör, bbbede05): a megjavított gép
    ügyfélnek átadásáról nyomtatható, aláírandó lap — átadás előtt és után is."""
    from zoneinfo import ZoneInfo

    from app.services.wfm.handover_receipt_pdf import build_handover_receipt_pdf

    task = await _get_task_or_404(db, task_id)
    ws = await _get_worksheet(db, task.id)
    if ws is None:
        raise HTTPException(status_code=404, detail={"code": "worksheet.not_found"})
    row = await _handover_row(db, task, ws)
    settings = await _worksheet_pdf_settings(db) or {}
    when = ws.handed_over_at or datetime.now(UTC)
    pdf = build_handover_receipt_pdf(
        {
            **row,
            "created_at": when.astimezone(ZoneInfo("Europe/Budapest")).strftime("%Y-%m-%d %H:%M"),
            "pay_label": PAY_LABEL.get(ws.handover_payment_method or "", None),
            "handed_over": ws.handed_over_at is not None,
        },
        settings,
    )
    return Response(
        content=pdf, media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="atadas-{ws.serial}.pdf"'},
    )


@router.get("/{task_id}/handover/invoice-link", dependencies=[Depends(require_module("handover"))])
async def handover_invoice_link(
    task_id: str,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_any_perm("tasks", "invoicing")),
):
    """A munkalaphoz tartozó Billingó-számla kattintható linkje (3fe1fdcb)."""
    task = await _get_task_or_404(db, task_id)
    ws = await _get_worksheet(db, task.id)
    if ws is None or not ws.handover_document_id:
        raise HTTPException(status_code=404, detail={"code": "handover.no_invoice"})
    company = None
    _bp = await _billing_partner(db, ws)
    if _bp is not None:
        company = _bp.invoicing_company
    elif ws.asset_id is not None:
        a = (await db.execute(select(Asset).where(Asset.id == ws.asset_id))).scalar_one_or_none()
        if a is not None and a.partner_id is not None:
            p = (await db.execute(select(Partner).where(Partner.id == a.partner_id))).scalar_one_or_none()
            company = p.invoicing_company if p else None
    from app.services.wfm import invoicing

    try:
        url = await invoicing.get_invoice_public_url(db, ws.handover_document_id, company)
    except ValueError:
        raise HTTPException(status_code=422, detail={"code": "settings.billingo_not_configured"})
    except Exception as exc:
        from app.services.wfm.billingo_service import BillingoApiError

        msg = exc.message() if isinstance(exc, BillingoApiError) else str(exc)[:200]
        raise HTTPException(status_code=502, detail={"code": "billingo.request_failed", "message": msg})
    if not url:
        raise HTTPException(status_code=404, detail={"code": "handover.no_invoice"})
    return {"document_id": ws.handover_document_id, "url": url}
