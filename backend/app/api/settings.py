"""Beállítások: SMTP email-fiók (értesítésekhez) és skillek kezelése. Admin only."""

from __future__ import annotations

from datetime import time

import base64

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, EmailStr, Field, field_validator
from sqlalchemy import delete, func as sa_func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import (
    ACTIONS,
    FEATURES,
    get_action_matrix,
    get_current_user,
    get_permission_matrix,
    get_role_levels,
    get_roles,
    invalidate_role_cache,
    record_audit,
    require_role,
)
from app.core.crypto import encrypt_pii
from app.db import get_db
from app.models import (
    BillingoSettings,
    GlsSettings,
    EmailSettings,
    EmployeeSkill,
    LicenseSettings,
    PermissionSettings,
    Role,
    Skill,
    User,
    WorksheetSettings,
    WorkRulesSettings,
)
from app.services.wfm import license as license_service
from app.services.wfm.ai_assign import DEFAULT_ASSIGN_PROMPT
from app.services.wfm.ai_service import (
    PROVIDERS as AI_PROVIDERS,
    get_or_create_settings as get_ai_settings_row,
    test_provider,
)
from app.services.wfm.email_service import load_smtp_config, send_email

router = APIRouter()


# ─── Email (SMTP) ────────────────────────────────────────────────────────────


class EmailSettingsBody(BaseModel):
    enabled: bool = False
    host: str | None = Field(default=None, max_length=256)
    port: int = Field(default=587, ge=1, le=65535)
    username: str | None = Field(default=None, max_length=256)
    password: str | None = Field(default=None, max_length=256)  # üresen: marad a régi
    from_address: EmailStr | None = None
    use_tls: bool = True


class EmailSettingsOut(BaseModel):
    enabled: bool
    host: str | None
    port: int
    username: str | None
    has_password: bool
    from_address: str | None
    use_tls: bool


async def _get_or_create_settings(db: AsyncSession) -> EmailSettings:
    row = (
        await db.execute(select(EmailSettings).where(EmailSettings.id == 1))
    ).scalar_one_or_none()
    if row is None:
        row = EmailSettings(id=1)
        db.add(row)
        await db.flush()
    return row


def _settings_out(row: EmailSettings) -> EmailSettingsOut:
    return EmailSettingsOut(
        enabled=row.enabled,
        host=row.host,
        port=row.port,
        username=row.username,
        has_password=row.password_encrypted is not None,
        from_address=row.from_address,
        use_tls=row.use_tls,
    )


@router.get("/email", response_model=EmailSettingsOut)
async def get_email_settings(
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_role("admin")),
):
    return _settings_out(await _get_or_create_settings(db))


@router.put("/email", response_model=EmailSettingsOut)
async def update_email_settings(
    body: EmailSettingsBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_role("admin")),
):
    row = await _get_or_create_settings(db)
    row.enabled = body.enabled
    row.host = body.host
    row.port = body.port
    row.username = body.username
    row.from_address = body.from_address
    row.use_tls = body.use_tls
    if body.password:  # üres jelszó = nem változik
        row.password_encrypted = encrypt_pii(body.password)
    await record_audit(
        db, actor=actor, action="settings.email_update", entity_type="settings",
        entity_id="email", request=request,
    )
    await db.commit()
    return _settings_out(row)


class TestEmailBody(BaseModel):
    to: EmailStr


@router.post("/email/test")
async def test_email(
    body: TestEmailBody,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_role("admin")),
):
    config = await load_smtp_config(db)
    if config is None:
        raise HTTPException(status_code=422, detail={"code": "settings.email_not_configured"})
    ok = await send_email(
        config,
        body.to,
        "Iwfm — teszt email",
        "Ez egy teszt üzenet az Iwfm munkaerő-kezelő rendszerből.\n"
        "Ha ezt látod, az email-értesítések működnek. ✓",
    )
    if not ok:
        raise HTTPException(status_code=502, detail={"code": "settings.email_send_failed"})
    return {"ok": True}


# ─── AI szolgáltatók (Anthropic Claude / Google Gemini) ─────────────────────


class AISettingsBody(BaseModel):
    active_provider: str = "none"  # none | anthropic | gemini
    anthropic_key: str | None = Field(default=None, max_length=256)  # üresen: marad
    anthropic_model: str = Field(default="claude-opus-4-8", max_length=64)
    gemini_key: str | None = Field(default=None, max_length=256)  # üresen: marad
    gemini_model: str = Field(default="gemini-3.5-flash", max_length=64)
    # None vagy üres = beépített alapértelmezett sablon
    assign_prompt: str | None = Field(default=None, max_length=8000)


class AISettingsOut(BaseModel):
    active_provider: str
    has_anthropic_key: bool
    anthropic_model: str
    has_gemini_key: bool
    gemini_model: str
    assign_prompt: str  # a ténylegesen használt sablon (egyedi vagy default)
    assign_prompt_is_custom: bool
    default_assign_prompt: str  # a "visszaállítás" gombhoz


def _ai_out(row) -> AISettingsOut:
    return AISettingsOut(
        active_provider=row.active_provider,
        has_anthropic_key=row.anthropic_key_encrypted is not None,
        anthropic_model=row.anthropic_model,
        has_gemini_key=row.gemini_key_encrypted is not None,
        gemini_model=row.gemini_model,
        assign_prompt=row.assign_prompt or DEFAULT_ASSIGN_PROMPT,
        assign_prompt_is_custom=bool(row.assign_prompt),
        default_assign_prompt=DEFAULT_ASSIGN_PROMPT,
    )


@router.get("/ai", response_model=AISettingsOut)
async def get_ai_settings(
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_role("admin")),
):
    return _ai_out(await get_ai_settings_row(db))


@router.put("/ai", response_model=AISettingsOut)
async def update_ai_settings(
    body: AISettingsBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_role("admin")),
):
    if body.active_provider not in ("none", *AI_PROVIDERS):
        raise HTTPException(status_code=422, detail={"code": "settings.ai_bad_provider"})
    row = await get_ai_settings_row(db)
    row.active_provider = body.active_provider
    row.anthropic_model = body.anthropic_model.strip() or "claude-opus-4-8"
    row.gemini_model = body.gemini_model.strip() or "gemini-3.5-flash"
    if body.anthropic_key:  # üres = nem változik
        row.anthropic_key_encrypted = encrypt_pii(body.anthropic_key.strip())
    if body.gemini_key:
        row.gemini_key_encrypted = encrypt_pii(body.gemini_key.strip())
    # Prompt-sablon: üres vagy a defaulttal azonos → beépített sablon (None)
    prompt = (body.assign_prompt or "").strip()
    row.assign_prompt = prompt if prompt and prompt != DEFAULT_ASSIGN_PROMPT else None
    await record_audit(
        db, actor=actor, action="settings.ai_update", entity_type="settings",
        entity_id="ai", detail={"active_provider": body.active_provider}, request=request,
    )
    await db.commit()
    return _ai_out(row)


class AITestBody(BaseModel):
    provider: str  # anthropic | gemini


@router.post("/ai/test")
async def test_ai_provider(
    body: AITestBody,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_role("admin")),
):
    if body.provider not in AI_PROVIDERS:
        raise HTTPException(status_code=422, detail={"code": "settings.ai_bad_provider"})
    try:
        reply = await test_provider(db, body.provider)
    except ValueError:
        raise HTTPException(status_code=422, detail={"code": "settings.ai_not_configured"})
    except Exception:
        raise HTTPException(status_code=502, detail={"code": "settings.ai_test_failed"})
    return {"ok": True, "reply": reply[:200]}


# ─── Skillek ─────────────────────────────────────────────────────────────────


class SkillBody(BaseModel):
    name: str = Field(min_length=1, max_length=64)


class SkillOut(BaseModel):
    id: int
    name: str


@router.get("/skills", response_model=list[SkillOut])
async def list_skills(
    db: AsyncSession = Depends(get_db),
    _: User = Depends(get_current_user),  # ártalmatlan metaadat — bármely belépettnek
):
    rows = (await db.execute(select(Skill).order_by(Skill.name))).scalars()
    return [SkillOut(id=s.id, name=s.name) for s in rows]


@router.post("/skills", response_model=SkillOut, status_code=201)
async def create_skill(
    body: SkillBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_role("admin")),
):
    existing = (
        await db.execute(select(Skill).where(Skill.name == body.name.strip()))
    ).scalar_one_or_none()
    if existing is not None:
        raise HTTPException(status_code=409, detail={"code": "skills.name_taken"})
    skill = Skill(name=body.name.strip())
    db.add(skill)
    await db.flush()
    await record_audit(
        db, actor=actor, action="skills.create", entity_type="skill",
        entity_id=str(skill.id), request=request,
    )
    await db.commit()
    return SkillOut(id=skill.id, name=skill.name)


@router.delete("/skills/{skill_id}")
async def delete_skill(
    skill_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_role("admin")),
):
    skill = (await db.execute(select(Skill).where(Skill.id == skill_id))).scalar_one_or_none()
    if skill is None:
        raise HTTPException(status_code=404, detail={"code": "skills.not_found"})
    await db.execute(delete(EmployeeSkill).where(EmployeeSkill.skill_id == skill_id))
    await db.delete(skill)
    await record_audit(
        db, actor=actor, action="skills.delete", entity_type="skill",
        entity_id=str(skill_id), request=request,
    )
    await db.commit()
    return {"ok": True}


# ─── Munkalap-PDF testreszabás ───────────────────────────────────────────────


_MAX_LOGO_BYTES = 2 * 1024 * 1024  # 2 MB
_LOGO_MIME = {"image/png", "image/jpeg", "image/jpg"}


class WorksheetSettingsBody(BaseModel):
    company_name: str | None = Field(default=None, max_length=256)
    company_address: str | None = Field(default=None, max_length=512)
    footer_text: str | None = Field(default=None, max_length=512)
    # Ügyfél-munkalap garanciális feltételei és az átvételi elismervény
    # záradéka — üresen a beépített alapszöveg érvényesül.
    customer_footer_text: str | None = Field(default=None, max_length=2000)
    intake_footer_text: str | None = Field(default=None, max_length=2000)
    # Felmérési díj (nettó Ft) — az árajánlat "nem kérem a javítást" opciója.
    survey_fee: float | None = Field(default=None, ge=0, le=10_000_000)
    # 178. kör: szerelői munkaóra önköltsége (Ft/óra, nettó) — a gép-jövedelmezőséghez
    labor_cost_per_hour: float | None = Field(default=None, ge=0, le=1_000_000)
    # 185. kör: céges alap SLA (óra, munkanapokon) szerződés nélküli partnerek jegyeire
    sla_response_hours: int | None = Field(default=None, ge=1, le=720)
    sla_resolve_hours: int | None = Field(default=None, ge=1, le=2000)
    # 155. kör: elkészült-gép értesítő telefonszáma; Godex-címke ügyeleti száma
    pickup_phone: str | None = Field(default=None, max_length=32)
    label_phone: str | None = Field(default=None, max_length=32)
    label_size: str = Field(default="70x40", pattern="^(51x25|70x40)$")  # 200. kör
    # 157. kör: fizetési útmutató a számlák megjegyzésének elejére („-” = ki)
    invoice_payment_note: str | None = Field(default=None, max_length=1000)
    accent_color: str = Field(default="#1e40af")
    show_materials: bool = True
    show_hours: bool = True
    show_client_signature: bool = True
    show_comments: bool = True
    # Fotó-kötelezettség a lezáráshoz (131. kör)
    photo_policy: str = Field(default="none", pattern="^(none|service|all)$")
    photo_min: int = Field(default=1, ge=1, le=8)
    logo: str | None = None  # data URL (image/png|jpeg); ha üres, marad a régi
    remove_logo: bool = False
    # 145. kör: árajánlat-PDF aláírója + aláírás- és bélyegző-kép (data URL)
    signer_name: str | None = Field(default=None, max_length=128)
    signer_title: str | None = Field(default=None, max_length=128)
    signature: str | None = None
    remove_signature: bool = False
    stamp: str | None = None
    remove_stamp: bool = False

    @field_validator("accent_color")
    @classmethod
    def _check_color(cls, v: str) -> str:
        v = v.strip()
        if len(v) != 7 or not v.startswith("#") or any(ch not in "0123456789abcdefABCDEF" for ch in v[1:]):
            raise ValueError("settings.bad_color")
        return v.lower()


class WorksheetSettingsOut(BaseModel):
    company_name: str | None
    company_address: str | None
    footer_text: str | None
    customer_footer_text: str | None
    intake_footer_text: str | None
    # A beépített alapszövegek — a felület placeholderként mutatja őket.
    customer_footer_default: str
    intake_footer_default: str
    survey_fee: float | None
    labor_cost_per_hour: float | None = None
    sla_response_hours: int | None = None
    sla_resolve_hours: int | None = None
    survey_fee_default: float
    pickup_phone: str | None
    label_phone: str | None
    label_size: str = "70x40"
    invoice_payment_note: str | None
    invoice_payment_note_default: str
    accent_color: str
    show_materials: bool
    show_hours: bool
    show_client_signature: bool
    show_comments: bool
    photo_policy: str = "none"
    photo_min: int = 1
    has_logo: bool
    has_signature: bool = False
    has_stamp: bool = False
    signer_name: str | None = None
    signer_title: str | None = None


async def _get_or_create_worksheet(db: AsyncSession) -> WorksheetSettings:
    row = (
        await db.execute(select(WorksheetSettings).where(WorksheetSettings.id == 1))
    ).scalar_one_or_none()
    if row is None:
        row = WorksheetSettings(id=1)
        db.add(row)
        await db.flush()
    return row


def _worksheet_out(row: WorksheetSettings) -> WorksheetSettingsOut:
    from app.services.wfm.worksheet_pdf import (
        DEFAULT_CUSTOMER_FOOTER,
        DEFAULT_INTAKE_FOOTER,
        DEFAULT_SURVEY_FEE,
    )

    from app.services.wfm.invoice_note import DEFAULT_PAYMENT_NOTE

    return WorksheetSettingsOut(
        company_name=row.company_name,
        company_address=row.company_address,
        footer_text=row.footer_text,
        customer_footer_text=row.customer_footer_text,
        intake_footer_text=row.intake_footer_text,
        customer_footer_default=DEFAULT_CUSTOMER_FOOTER,
        intake_footer_default=DEFAULT_INTAKE_FOOTER,
        survey_fee=row.survey_fee,
        labor_cost_per_hour=row.labor_cost_per_hour,
        sla_response_hours=row.sla_response_hours,
        sla_resolve_hours=row.sla_resolve_hours,
        survey_fee_default=DEFAULT_SURVEY_FEE,
        pickup_phone=row.pickup_phone,
        label_phone=row.label_phone,
        label_size=row.label_size or "70x40",
        invoice_payment_note=row.invoice_payment_note,
        invoice_payment_note_default=DEFAULT_PAYMENT_NOTE,
        accent_color=row.accent_color,
        show_materials=row.show_materials,
        show_hours=row.show_hours,
        show_client_signature=row.show_client_signature,
        show_comments=row.show_comments,
        photo_policy=row.photo_policy or "none",
        photo_min=int(row.photo_min or 1),
        has_logo=row.logo_data is not None,
        has_signature=row.signature_data is not None,
        has_stamp=row.stamp_data is not None,
        signer_name=row.signer_name,
        signer_title=row.signer_title,
    )


@router.get("/worksheet", response_model=WorksheetSettingsOut)
async def get_worksheet_settings(
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_role("admin")),
):
    return _worksheet_out(await _get_or_create_worksheet(db))


class Login2faBody(BaseModel):
    mode: str = Field(pattern="^(off|linked|required)$")


async def _login_2fa_payload(db: AsyncSession) -> dict:
    from app.services.wfm import login_2fa as twofa

    return {"mode": await twofa.get_mode(db), **(await twofa.stats(db))}


@router.get("/login-2fa")
async def get_login_2fa(
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_role("admin")),
):
    """Kétlépcsős belépés (147. kör): mód + hány fiók kaphat kódot."""
    return await _login_2fa_payload(db)


@router.put("/login-2fa")
async def put_login_2fa(
    body: Login2faBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_role("admin")),
):
    """Mód váltása. Bekapcsolni csak működő csatornával lehet; kötelező módban
    a beállító adminnak magának is kell csatorna, hogy ne zárja ki magát."""
    from app.services.wfm import login_2fa as twofa

    if body.mode != "off":
        st = await twofa.stats(db)
        if not st["telegram_configured"] and not (body.mode == "required" and st["smtp_configured"]):
            raise HTTPException(status_code=422, detail={"code": "settings.twofa_no_channel"})
        if body.mode == "required" and await twofa.available_channel(db, actor, "required") is None:
            raise HTTPException(status_code=422, detail={"code": "settings.twofa_admin_no_channel"})
    await twofa.set_mode(db, body.mode)
    await record_audit(
        db, actor=actor, action="settings.login_2fa", entity_type="settings",
        entity_id="login_2fa", detail={"mode": body.mode}, request=request,
    )
    await db.commit()
    return await _login_2fa_payload(db)


@router.get("/branding")
async def get_branding(db: AsyncSession = Depends(get_db)):
    """Publikus arculat a felületnek (fejléc, belépő-oldal): cégnév, szín és
    hogy van-e logó. Érzékeny adat nincs benne — bérelt példányon így lesz
    az ügyfél márkája a felületen is."""
    row = (
        await db.execute(select(WorksheetSettings).where(WorksheetSettings.id == 1))
    ).scalar_one_or_none()
    from app.core.config import get_settings as _gs

    return {
        "company_name": row.company_name if row else None,
        "accent_color": row.accent_color if row else "#1e40af",
        "has_logo": bool(row and row.logo_data is not None),
        # Adatkezelési tájékoztató (WFM_PRIVACY_URL): a belépő-oldal lábléce linkeli
        "privacy_url": _gs().privacy_url or None,
    }


@router.get("/branding/logo")
async def get_branding_logo(db: AsyncSession = Depends(get_db)):
    """A céglogó publikusan — a belépő-oldal és a fejléc is mutathatja."""
    row = (
        await db.execute(select(WorksheetSettings).where(WorksheetSettings.id == 1))
    ).scalar_one_or_none()
    if row is None or row.logo_data is None:
        raise HTTPException(status_code=404, detail={"code": "settings.no_logo"})
    return Response(content=bytes(row.logo_data), media_type=row.logo_mime or "image/png")


@router.get("/worksheet/logo")
async def get_worksheet_logo(
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_role("manager")),
):
    row = (
        await db.execute(select(WorksheetSettings).where(WorksheetSettings.id == 1))
    ).scalar_one_or_none()
    if row is None or row.logo_data is None:
        raise HTTPException(status_code=404, detail={"code": "settings.no_logo"})
    return Response(content=bytes(row.logo_data), media_type=row.logo_mime or "image/png")


def _decode_settings_image(data_url: str, code: str) -> tuple[bytes, str]:
    """data URL → (bájtok, mime) a logó szabályaival (png/jpeg, max 2 MB)."""
    if not data_url.startswith("data:"):
        raise HTTPException(status_code=422, detail={"code": code})
    try:
        header, b64 = data_url.split(",", 1)
        mime = header.split(";")[0].removeprefix("data:").lower()
        raw = base64.b64decode(b64)
    except Exception:
        raise HTTPException(status_code=422, detail={"code": code})
    if mime not in _LOGO_MIME:
        raise HTTPException(status_code=422, detail={"code": code})
    if len(raw) > _MAX_LOGO_BYTES:
        raise HTTPException(status_code=422, detail={"code": "settings.logo_too_large"})
    return raw, ("image/jpeg" if mime in ("image/jpg", "image/jpeg") else "image/png")


@router.get("/worksheet/signature")
async def get_worksheet_signature(
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_role("manager")),
):
    row = (await db.execute(select(WorksheetSettings).where(WorksheetSettings.id == 1))).scalar_one_or_none()
    if row is None or row.signature_data is None:
        raise HTTPException(status_code=404, detail={"code": "settings.no_logo"})
    return Response(content=bytes(row.signature_data), media_type=row.signature_mime or "image/png")


@router.get("/worksheet/stamp")
async def get_worksheet_stamp(
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_role("manager")),
):
    row = (await db.execute(select(WorksheetSettings).where(WorksheetSettings.id == 1))).scalar_one_or_none()
    if row is None or row.stamp_data is None:
        raise HTTPException(status_code=404, detail={"code": "settings.no_logo"})
    return Response(content=bytes(row.stamp_data), media_type=row.stamp_mime or "image/png")


@router.put("/worksheet", response_model=WorksheetSettingsOut)
async def update_worksheet_settings(
    body: WorksheetSettingsBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_role("admin")),
):
    row = await _get_or_create_worksheet(db)
    row.company_name = body.company_name
    row.company_address = body.company_address
    row.footer_text = body.footer_text
    row.customer_footer_text = (body.customer_footer_text or "").strip() or None
    row.intake_footer_text = (body.intake_footer_text or "").strip() or None
    row.survey_fee = body.survey_fee
    row.labor_cost_per_hour = body.labor_cost_per_hour
    row.sla_response_hours = body.sla_response_hours
    row.sla_resolve_hours = body.sla_resolve_hours
    row.pickup_phone = (body.pickup_phone or "").strip() or None
    row.label_phone = (body.label_phone or "").strip() or None
    row.label_size = body.label_size
    row.invoice_payment_note = (body.invoice_payment_note or "").strip() or None
    row.accent_color = body.accent_color
    row.show_materials = body.show_materials
    row.show_hours = body.show_hours
    row.show_client_signature = body.show_client_signature
    row.show_comments = body.show_comments
    row.photo_policy = body.photo_policy
    row.photo_min = body.photo_min

    if body.remove_logo:
        row.logo_data = None
        row.logo_mime = None
    elif body.logo:
        if not body.logo.startswith("data:"):
            raise HTTPException(status_code=422, detail={"code": "settings.bad_logo"})
        try:
            header, b64 = body.logo.split(",", 1)
            mime = header.split(";")[0].removeprefix("data:").lower()
            raw = base64.b64decode(b64)
        except Exception:
            raise HTTPException(status_code=422, detail={"code": "settings.bad_logo"})
        if mime not in _LOGO_MIME:
            raise HTTPException(status_code=422, detail={"code": "settings.bad_logo"})
        if len(raw) > _MAX_LOGO_BYTES:
            raise HTTPException(status_code=422, detail={"code": "settings.logo_too_large"})
        row.logo_data = raw
        row.logo_mime = "image/jpeg" if mime in ("image/jpg", "image/jpeg") else "image/png"

    # 145. kör: aláíró + aláírás/bélyegző kép az árajánlat-PDF-hez
    row.signer_name = (body.signer_name or "").strip() or None
    row.signer_title = (body.signer_title or "").strip() or None
    if body.remove_signature:
        row.signature_data = None
        row.signature_mime = None
    elif body.signature:
        row.signature_data, row.signature_mime = _decode_settings_image(body.signature, "settings.bad_logo")
    if body.remove_stamp:
        row.stamp_data = None
        row.stamp_mime = None
    elif body.stamp:
        row.stamp_data, row.stamp_mime = _decode_settings_image(body.stamp, "settings.bad_logo")

    await record_audit(
        db, actor=actor, action="settings.worksheet_update", entity_type="settings",
        entity_id="worksheet", request=request,
    )
    await db.commit()
    return _worksheet_out(row)


# ─── Billingó számlázó integráció ────────────────────────────────────────────


class BillingoSettingsBody(BaseModel):
    enabled: bool = False
    # Szolgáltató: billingo | szamlazz — a bizonylatok ezzel a fiókkal mennek.
    provider: str = Field(default="billingo", pattern="^(billingo|szamlazz)$")
    # 1. fiók — X-Presso Coffee Kft.
    api_key: str | None = Field(default=None, max_length=256)  # üresen: marad a régi
    block_id: int | None = Field(default=None, ge=1)
    test_mode: bool = True
    szamlazz_agent_key: str | None = Field(default=None, max_length=256)  # "-" = törlés
    szamlazz_prefix: str | None = Field(default=None, max_length=32)
    # 2. fiók — Premium Caffe Kft.
    pc_api_key: str | None = Field(default=None, max_length=256)
    pc_block_id: int | None = Field(default=None, ge=1)
    pc_test_mode: bool = True
    pc_szamlazz_agent_key: str | None = Field(default=None, max_length=256)
    pc_szamlazz_prefix: str | None = Field(default=None, max_length=32)


class BillingoSettingsOut(BaseModel):
    enabled: bool
    provider: str = "billingo"
    has_api_key: bool
    block_id: int | None
    test_mode: bool
    has_szamlazz_key: bool = False
    szamlazz_prefix: str | None = None
    pc_has_api_key: bool = False
    pc_block_id: int | None = None
    pc_test_mode: bool = True
    pc_has_szamlazz_key: bool = False
    pc_szamlazz_prefix: str | None = None


async def _get_or_create_billingo(db: AsyncSession) -> BillingoSettings:
    row = (
        await db.execute(select(BillingoSettings).where(BillingoSettings.id == 1))
    ).scalar_one_or_none()
    if row is None:
        row = BillingoSettings(id=1)
        db.add(row)
        await db.flush()
    return row


def _billingo_out(row: BillingoSettings) -> BillingoSettingsOut:
    return BillingoSettingsOut(
        enabled=row.enabled,
        provider=row.provider or "billingo",
        has_api_key=row.api_key_encrypted is not None,
        block_id=row.block_id,
        test_mode=row.test_mode,
        has_szamlazz_key=row.szamlazz_agent_key_encrypted is not None,
        szamlazz_prefix=row.szamlazz_prefix,
        pc_has_api_key=row.pc_api_key_encrypted is not None,
        pc_block_id=row.pc_block_id,
        pc_test_mode=row.pc_test_mode,
        pc_has_szamlazz_key=row.pc_szamlazz_agent_key_encrypted is not None,
        pc_szamlazz_prefix=row.pc_szamlazz_prefix,
    )


async def _require_any_invoicer(db: AsyncSession = Depends(get_db)) -> None:
    """A Számlázás beállítás-fül kapuja: elég, ha a Billingó (billing) VAGY a
    Számlázz.hu (szamlazz) modul be van kapcsolva — külön-külön kapcsolhatók."""
    modules = license_service.effective_modules(await license_service.get_license_row(db))
    if modules is not None and "billing" not in modules and "szamlazz" not in modules:
        raise HTTPException(
            status_code=403,
            detail={"code": "license.module_disabled", "module": "billing"},
        )


def _provider_module(provider: str) -> str:
    return "szamlazz" if provider == "szamlazz" else "billing"


@router.get(
    "/billingo", response_model=BillingoSettingsOut,
    dependencies=[Depends(_require_any_invoicer)],
)
async def get_billingo_settings(
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_role("admin")),
):
    return _billingo_out(await _get_or_create_billingo(db))


@router.put(
    "/billingo", response_model=BillingoSettingsOut,
    dependencies=[Depends(_require_any_invoicer)],
)
async def update_billingo_settings(
    body: BillingoSettingsBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_role("admin")),
):
    # A kiválasztott szolgáltató saját modulja is legyen bekapcsolva.
    modules = license_service.effective_modules(await license_service.get_license_row(db))
    needed = _provider_module(body.provider)
    if modules is not None and needed not in modules:
        raise HTTPException(
            status_code=403,
            detail={"code": "license.module_disabled", "module": needed},
        )
    row = await _get_or_create_billingo(db)
    row.enabled = body.enabled
    row.provider = body.provider
    row.block_id = body.block_id
    row.test_mode = body.test_mode
    if body.api_key:  # üres = nem változik; "-" = törlés
        row.api_key_encrypted = (
            None if body.api_key.strip() == "-" else encrypt_pii(body.api_key.strip())
        )
    if body.szamlazz_agent_key:
        row.szamlazz_agent_key_encrypted = (
            None if body.szamlazz_agent_key.strip() == "-"
            else encrypt_pii(body.szamlazz_agent_key.strip())
        )
    row.szamlazz_prefix = (body.szamlazz_prefix or "").strip() or None
    row.pc_block_id = body.pc_block_id
    row.pc_test_mode = body.pc_test_mode
    if body.pc_api_key:  # üres = nem változik
        row.pc_api_key_encrypted = (
            None if body.pc_api_key.strip() == "-" else encrypt_pii(body.pc_api_key.strip())
        )
    if body.pc_szamlazz_agent_key:
        row.pc_szamlazz_agent_key_encrypted = (
            None if body.pc_szamlazz_agent_key.strip() == "-"
            else encrypt_pii(body.pc_szamlazz_agent_key.strip())
        )
    row.pc_szamlazz_prefix = (body.pc_szamlazz_prefix or "").strip() or None
    await record_audit(
        db, actor=actor, action="settings.billingo_update", entity_type="settings",
        entity_id="billingo",
        detail={"test_mode": body.test_mode, "provider": body.provider}, request=request,
    )
    await db.commit()
    return _billingo_out(row)


# ─── CashBook könyvelési feladás ────────────────────────────────────────────


class CashbookSettingsBody(BaseModel):
    enabled: bool = False
    api_key: str | None = Field(default=None, max_length=256)  # üres: marad; "-": törlés
    test_mode: bool = True  # True: sandbox (cashbook.io), False: éles (cashbook.hu)
    supplier_name: str | None = Field(default=None, max_length=256)
    supplier_tax_number: str | None = Field(default=None, max_length=32)
    supplier_zip: str | None = Field(default=None, max_length=16)
    supplier_city: str | None = Field(default=None, max_length=128)
    supplier_street: str | None = Field(default=None, max_length=256)
    ledger_cash: str = Field(default="381", max_length=50)
    ledger_bank: str = Field(default="384", max_length=50)


class CashbookSettingsOut(BaseModel):
    enabled: bool
    has_api_key: bool
    test_mode: bool
    supplier_name: str | None
    supplier_tax_number: str | None
    supplier_zip: str | None
    supplier_city: str | None
    supplier_street: str | None
    ledger_cash: str
    ledger_bank: str


def _cashbook_out(row) -> CashbookSettingsOut:
    return CashbookSettingsOut(
        enabled=row.enabled,
        has_api_key=row.api_key_encrypted is not None,
        test_mode=row.test_mode,
        supplier_name=row.supplier_name,
        supplier_tax_number=row.supplier_tax_number,
        supplier_zip=row.supplier_zip,
        supplier_city=row.supplier_city,
        supplier_street=row.supplier_street,
        ledger_cash=row.ledger_cash,
        ledger_bank=row.ledger_bank,
    )


@router.get(
    "/cashbook", response_model=CashbookSettingsOut,
    dependencies=[Depends(license_service.require_module("cashbook"))],
)
async def get_cashbook_settings(
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_role("admin")),
):
    from app.services.wfm.cashbook_service import get_or_create_settings

    return _cashbook_out(await get_or_create_settings(db))


@router.put(
    "/cashbook", response_model=CashbookSettingsOut,
    dependencies=[Depends(license_service.require_module("cashbook"))],
)
async def update_cashbook_settings(
    body: CashbookSettingsBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_role("admin")),
):
    from app.services.wfm.cashbook_service import get_or_create_settings

    row = await get_or_create_settings(db)
    row.enabled = body.enabled
    row.test_mode = body.test_mode
    if body.api_key:  # üres = nem változik; "-" = törlés
        row.api_key_encrypted = (
            None if body.api_key.strip() == "-" else encrypt_pii(body.api_key.strip())
        )
    row.supplier_name = (body.supplier_name or "").strip() or None
    row.supplier_tax_number = (body.supplier_tax_number or "").strip() or None
    row.supplier_zip = (body.supplier_zip or "").strip() or None
    row.supplier_city = (body.supplier_city or "").strip() or None
    row.supplier_street = (body.supplier_street or "").strip() or None
    row.ledger_cash = body.ledger_cash.strip() or "381"
    row.ledger_bank = body.ledger_bank.strip() or "384"
    await record_audit(
        db, actor=actor, action="settings.cashbook_update", entity_type="settings",
        entity_id="cashbook", detail={"test_mode": body.test_mode}, request=request,
    )
    await db.commit()
    return _cashbook_out(row)


@router.post(
    "/cashbook/test",
    dependencies=[Depends(license_service.require_module("cashbook"))],
)
async def test_cashbook(
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_role("admin")),
):
    from app.services.wfm.cashbook_service import test_connection

    try:
        return await test_connection(db)
    except ValueError:
        raise HTTPException(status_code=422, detail={"code": "settings.cashbook_not_configured"})
    except httpx.HTTPStatusError as exc:
        detail = {"code": "settings.cashbook_test_failed"}
        if exc.response.status_code == 403:
            detail = {"code": "settings.cashbook_not_default_user"}
        raise HTTPException(status_code=502, detail=detail)
    except Exception:
        raise HTTPException(status_code=502, detail={"code": "settings.cashbook_test_failed"})


# ─── GLS (MyGLS) csomagfeladás ──────────────────────────────────────────────


class GlsSettingsBody(BaseModel):
    username: str | None = Field(default=None, max_length=320)
    password: str | None = Field(default=None, max_length=256)  # üresen: marad a régi
    client_number: str | None = Field(default=None, max_length=32)
    test_mode: bool = True
    printer_type: str = Field(default="A4_2x2", max_length=16)
    sender_name: str | None = Field(default=None, max_length=256)
    sender_zip: str | None = Field(default=None, max_length=16)
    sender_city: str | None = Field(default=None, max_length=128)
    sender_street: str | None = Field(default=None, max_length=256)
    sender_house: str | None = Field(default=None, max_length=32)
    sender_phone: str | None = Field(default=None, max_length=32)
    sender_email: str | None = Field(default=None, max_length=320)


class GlsSettingsOut(BaseModel):
    username: str | None
    has_password: bool
    client_number: str | None
    test_mode: bool
    printer_type: str
    sender_name: str | None
    sender_zip: str | None
    sender_city: str | None
    sender_street: str | None
    sender_house: str | None
    sender_phone: str | None
    sender_email: str | None


async def _get_or_create_gls(db: AsyncSession) -> GlsSettings:
    row = (
        await db.execute(select(GlsSettings).where(GlsSettings.id == 1))
    ).scalar_one_or_none()
    if row is None:
        row = GlsSettings(id=1)
        db.add(row)
        await db.flush()
    return row


def _gls_out(row: GlsSettings) -> GlsSettingsOut:
    return GlsSettingsOut(
        username=row.username,
        has_password=row.password_encrypted is not None,
        client_number=row.client_number,
        test_mode=row.test_mode,
        printer_type=row.printer_type,
        sender_name=row.sender_name, sender_zip=row.sender_zip,
        sender_city=row.sender_city, sender_street=row.sender_street,
        sender_house=row.sender_house, sender_phone=row.sender_phone,
        sender_email=row.sender_email,
    )


@router.get("/gls", response_model=GlsSettingsOut)
async def get_gls_settings(
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_role("admin")),
):
    return _gls_out(await _get_or_create_gls(db))


@router.put("/gls", response_model=GlsSettingsOut)
async def update_gls_settings(
    body: GlsSettingsBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_role("admin")),
):
    from app.services.wfm.gls_service import PRINTER_TYPES

    row = await _get_or_create_gls(db)
    row.username = (body.username or "").strip() or None
    row.client_number = (body.client_number or "").strip() or None
    row.test_mode = body.test_mode
    row.printer_type = body.printer_type if body.printer_type in PRINTER_TYPES else "A4_2x2"
    if body.password:  # üres = nem változik; "-" = törlés
        row.password_encrypted = (
            None if body.password.strip() == "-" else encrypt_pii(body.password.strip())
        )
    for field in (
        "sender_name", "sender_zip", "sender_city", "sender_street",
        "sender_house", "sender_phone", "sender_email",
    ):
        setattr(row, field, (getattr(body, field) or "").strip() or None)
    await record_audit(
        db, actor=actor, action="settings.gls_update", entity_type="settings",
        entity_id="gls", detail={"test_mode": body.test_mode}, request=request,
    )
    await db.commit()
    return _gls_out(row)


# ─── Saferpay (kávégépes QR-fizetés) ────────────────────────────────────────


class SaferpaySettingsBody(BaseModel):
    customer_id: str | None = Field(default=None, max_length=32)
    terminal_id: str | None = Field(default=None, max_length=32)
    api_username: str | None = Field(default=None, max_length=128)
    api_password: str | None = Field(default=None, max_length=256)  # üres: marad; "-": törlés
    test_mode: bool = True


class SaferpaySettingsOut(BaseModel):
    customer_id: str | None
    terminal_id: str | None
    api_username: str | None
    has_password: bool
    test_mode: bool


def _saferpay_out(row) -> SaferpaySettingsOut:
    return SaferpaySettingsOut(
        customer_id=row.customer_id,
        terminal_id=row.terminal_id,
        api_username=row.api_username,
        has_password=row.api_password_encrypted is not None,
        test_mode=row.test_mode,
    )


@router.get(
    "/saferpay", response_model=SaferpaySettingsOut,
    dependencies=[Depends(license_service.require_module("saferpay"))],
)
async def get_saferpay_settings(
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_role("admin")),
):
    from app.services.wfm.saferpay_service import get_settings_row

    return _saferpay_out(await get_settings_row(db))


@router.put(
    "/saferpay", response_model=SaferpaySettingsOut,
    dependencies=[Depends(license_service.require_module("saferpay"))],
)
async def update_saferpay_settings(
    body: SaferpaySettingsBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_role("admin")),
):
    from app.services.wfm.saferpay_service import get_settings_row

    row = await get_settings_row(db)
    row.customer_id = (body.customer_id or "").strip() or None
    row.terminal_id = (body.terminal_id or "").strip() or None
    row.api_username = (body.api_username or "").strip() or None
    row.test_mode = body.test_mode
    if body.api_password:  # üres = nem változik; "-" = törlés
        row.api_password_encrypted = (
            None if body.api_password.strip() == "-"
            else encrypt_pii(body.api_password.strip())
        )
    await record_audit(
        db, actor=actor, action="settings.saferpay_update", entity_type="settings",
        entity_id="saferpay", detail={"test_mode": body.test_mode}, request=request,
    )
    await db.commit()
    return _saferpay_out(row)


# ─── Futár-beállítások (MPL / FoxPost / DPD) ────────────────────────────────


class CourierConfigBody(BaseModel):
    model_config = {"extra": "allow"}
    test_mode: bool = False


async def _check_courier_module(db: AsyncSession, carrier: str) -> None:
    modules = license_service.effective_modules(
        await license_service.get_license_row(db)
    )
    if modules is not None and carrier not in modules:
        raise HTTPException(
            status_code=403,
            detail={"code": "license.module_disabled", "module": carrier},
        )


@router.get("/courier/{carrier}")
async def get_courier_settings(
    carrier: str,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_role("admin")),
):
    from app.services.wfm import couriers

    if carrier not in ("mpl", "foxpost", "dpd"):
        raise HTTPException(status_code=404, detail={"code": "courier.unknown"})
    await _check_courier_module(db, carrier)
    try:
        cfg = await couriers.load_config(db, carrier)
    except ValueError:
        cfg = {}
    return couriers.masked_config(carrier, cfg)


@router.put("/courier/{carrier}")
async def update_courier_settings(
    carrier: str,
    body: CourierConfigBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_role("admin")),
):
    from app.services.wfm import couriers

    if carrier not in ("mpl", "foxpost", "dpd"):
        raise HTTPException(status_code=404, detail={"code": "courier.unknown"})
    await _check_courier_module(db, carrier)
    cfg = await couriers.save_config(db, carrier, body.model_dump())
    await record_audit(
        db, actor=actor, action="settings.courier_update", entity_type="settings",
        entity_id=carrier, detail={"test_mode": bool(cfg.get("test_mode"))},
        request=request,
    )
    await db.commit()
    return couriers.masked_config(carrier, cfg)


# ─── Licenc (előfizetési sáv és limitek) ────────────────────────────────────


class LicenseBody(BaseModel):
    # s/m/l/xl a beépített sávok; a Flotta-pult egyedi csomagkódot is küldhet
    # (olyankor a limiteket mindig explicit override-ként adja át)
    plan: str = Field(pattern="^[a-z0-9_-]{1,16}$")
    valid_until: str | None = None  # ISO dátum vagy None = határozatlan
    max_users_override: int | None = Field(default=None, ge=1, le=10_000)
    max_employees_override: int | None = Field(default=None, ge=1, le=100_000)
    customer_name: str | None = Field(default=None, max_length=256)
    # None = minden modul (X-Presso mód); lista = csak a felsoroltak
    enabled_modules: list[str] | None = None
    # Próbaidős példány-jelző — csak ha a kérés kifejezetten küldi, változik
    is_trial: bool | None = None
    # 142. kör: X-Learning csomag (a Flotta küldi; csak kifejezett küldéskor változik)
    learning_plan: str | None = Field(default=None, pattern="^[a-z0-9_-]{1,16}$")
    learning_max_users: int | None = Field(default=None, ge=1, le=100_000)

    @field_validator("enabled_modules")
    @classmethod
    def _known_modules(cls, v: list[str] | None) -> list[str] | None:
        if v is None:
            return None
        bad = [m for m in v if m != "*" and m not in license_service.MODULES]
        if bad:
            raise ValueError("license.unknown_module")
        return sorted(set(v))


async def _license_status_payload(db: AsyncSession) -> dict:
    row = await license_service.get_license_row(db)
    lim = license_service.limits_for(row)
    state = license_service.license_state(row)
    used = await license_service.usage(db)
    return {
        **lim,
        **state,
        "usage": used,
        "valid_until": row.valid_until.isoformat() if row and row.valid_until else None,
        "customer_name": row.customer_name if row else None,
        "grace_days": (
            license_service.TRIAL_GRACE_DAYS
            if row is not None and row.is_trial
            else license_service.GRACE_DAYS
        ),
        # próbaidő: a felület külön bannert mutat, a lejárat után rövid türelmi idő
        "is_trial": bool(row.is_trial) if row is not None else False,
        "requested_cycle": row.requested_cycle if row else None,
        # None = minden modul elérhető (licenc-sor + env-alapértelmezés együtt)
        "modules": license_service.effective_modules(row),
        "all_modules": list(license_service.MODULES),
        # függő csomagváltás-kérés (a Flotta jóváhagyása törli)
        "requested_plan": row.requested_plan if row else None,
        "requested_at": (
            row.requested_at.isoformat() if row and row.requested_at else None
        ),
        # az elérhető csomagok a felület árlap-kártyáihoz: a Flotta által
        # lenyomott katalógus, annak hiányában a beépített sávok
        "plans": license_service.PLANS,
        "plan_list": (
            row.plan_catalog
            if row is not None and row.plan_catalog
            else [
                {"code": c, "name": c.upper(), **v}
                for c, v in license_service.PLANS.items()
            ]
        ),
    }


# ---------------------------------------------------------------------------
# 140. kör: példány-szintű modul-kapcsolók + iparág-profil
# ---------------------------------------------------------------------------


class ModulesBody(BaseModel):
    hidden: list[str] = Field(default_factory=list, max_length=100)


class ProfileBody(BaseModel):
    profile: str = Field(pattern="^(coffee|service|field|hr)$")


async def _modules_out(db: AsyncSession) -> dict:
    from app.services.wfm.license import INDUSTRY_PROFILES, MODULE_REQUIRES, MODULES, _licensed_modules

    row = await license_service.get_license_row(db)
    licensed = _licensed_modules(row)
    return {
        "catalog": list(MODULES),
        "requires": {k: list(v) for k, v in MODULE_REQUIRES.items()},
        "licensed": licensed,  # None = minden
        "hidden": list((row.hidden_modules if row else None) or []),
        "effective": license_service.effective_modules(row),
        "profile": row.industry_profile if row else None,
        "profiles": {k: list(v) for k, v in INDUSTRY_PROFILES.items()},
    }


@router.get("/modules")
async def get_modules(
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_role("admin")),
):
    """Modul-kapcsolók ezen a példányon: licencelt / rejtett / hatályos lista."""
    return await _modules_out(db)


@router.put("/modules")
async def put_modules(
    body: ModulesBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_role("admin")),
):
    """A cég elrejt modulokat (a licencen belül) — a menüből és az API-ból is
    eltűnnek; amit egy látható modul igényel, az visszajön."""
    from app.services.wfm.license import MODULES

    bad = [m for m in body.hidden if m not in MODULES]
    if bad:
        raise HTTPException(status_code=422, detail={"code": "license.bad_module", "modules": bad})
    row = await license_service.get_license_row(db)
    if row is None:
        row = LicenseSettings(id=1)
        db.add(row)
    row.hidden_modules = sorted(set(body.hidden)) or None
    await record_audit(
        db, actor=actor, action="settings.modules", entity_type="settings",
        entity_id="modules", detail={"hidden": row.hidden_modules}, request=request,
    )
    await db.commit()
    license_service.invalidate_cache()
    return await _modules_out(db)


@router.post("/industry-profile")
async def set_industry_profile(
    body: ProfileBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_role("admin")),
):
    """Iparág-profil választása (onboarding): a profilhoz nem tartozó modulok
    elrejtése egy lépésben — később a modul-kapcsolóknál finomhangolható."""
    from app.services.wfm.license import INDUSTRY_PROFILES, MODULES

    visible = set(INDUSTRY_PROFILES[body.profile])
    row = await license_service.get_license_row(db)
    if row is None:
        row = LicenseSettings(id=1)
        db.add(row)
    row.industry_profile = body.profile
    row.hidden_modules = [m for m in MODULES if m not in visible] or None
    await record_audit(
        db, actor=actor, action="settings.industry_profile", entity_type="settings",
        entity_id="modules", detail={"profile": body.profile}, request=request,
    )
    await db.commit()
    license_service.invalidate_cache()
    return await _modules_out(db)


@router.get("/license/status")
async def license_status(
    db: AsyncSession = Depends(get_db),
    _: User = Depends(get_current_user),
):
    """Licenc-állapot a felület bannerjéhez — minden belépett user láthatja."""
    return await _license_status_payload(db)


@router.get("/license")
async def get_license_settings(
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_role("admin")),
):
    return await _license_status_payload(db)


async def apply_license_update(
    db: AsyncSession, body: LicenseBody, *, actor: User | None, request: Request | None
) -> dict:
    """A licenc-sor frissítése — a Beállítások-oldal és az üzemeltetői
    (Flotta) végpont közös magja."""
    from datetime import date as _date

    row = await license_service.get_license_row(db)
    if row is None:
        row = LicenseSettings(id=1)
        db.add(row)
    row.plan = body.plan
    if body.valid_until:
        try:
            row.valid_until = _date.fromisoformat(body.valid_until)
        except ValueError:
            raise HTTPException(status_code=422, detail={"code": "license.bad_date"})
    else:
        row.valid_until = None
    row.max_users_override = body.max_users_override
    row.max_employees_override = body.max_employees_override
    row.customer_name = (body.customer_name or "").strip() or None
    # a modul-lista csak akkor változik, ha a kérés kifejezetten küldte —
    # a példány-beli licenc-mentés így nem nyitja ki véletlenül a modulokat
    if "enabled_modules" in body.model_fields_set:
        row.enabled_modules = body.enabled_modules
    if body.is_trial is not None:
        row.is_trial = body.is_trial
    if "learning_plan" in body.model_fields_set:
        row.learning_plan = body.learning_plan or None
        row.learning_max_users = body.learning_max_users if body.learning_plan else None
    # az üzemeltetői mentés a függő csomagváltás-kérést lezárja
    row.requested_plan = None
    row.requested_at = None
    row.requested_by = None
    row.requested_cycle = None
    await record_audit(
        db, actor=actor, action="settings.license_update", entity_type="settings",
        entity_id="license",
        detail={"plan": body.plan, "valid_until": body.valid_until},
        request=request,
    )
    await db.commit()
    license_service.invalidate_cache()
    return await _license_status_payload(db)


# FONTOS: a példányon belül a licenc NEM módosítható — a sávot, érvényességet
# és modulokat kizárólag az üzemeltető állítja a Flotta-pultból
# (/api/operator/license). A korábbi PUT /license végpont ezért megszűnt.


class PlanRequestBody(BaseModel):
    # None = a kérés visszavonása
    plan: str | None = Field(default=None, pattern="^[a-z0-9_-]{1,16}$")
    # számlázási ciklus a díjbekérőhöz: havi vagy éves
    cycle: str = Field(default="monthly", pattern="^(monthly|yearly)$")


@router.post("/license/request")
async def request_plan_change(
    body: PlanRequestBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_role("admin")),
):
    """Csomagváltás-kérés: a Flotta-pultban jelenik meg jóváhagyásra —
    a licencet ez NEM módosítja."""
    from datetime import UTC as _UTC, datetime as _dt

    row = await license_service.get_license_row(db)
    if row is None:
        row = LicenseSettings(id=1)
        db.add(row)
    if body.plan:
        catalog_codes = {p.get("code") for p in (row.plan_catalog or [])} or set(
            license_service.PLANS
        )
        if body.plan not in catalog_codes:
            raise HTTPException(
                status_code=422, detail={"code": "license.unknown_plan"}
            )
        row.requested_plan = body.plan
        row.requested_at = _dt.now(_UTC)
        row.requested_by = actor.display_name or actor.email
        row.requested_cycle = body.cycle
    else:
        row.requested_plan = None
        row.requested_at = None
        row.requested_by = None
        row.requested_cycle = None
    await record_audit(
        db, actor=actor, action="license.plan_request", entity_type="settings",
        entity_id="license", detail={"plan": body.plan}, request=request,
    )
    await db.commit()
    return await _license_status_payload(db)


# ─── Mintaadatok a beüzemelő varázslóhoz ─────────────────────────────────────
# Generált, jól felismerhető minta-partnerek és -gépek ("[MINTA]" / "MINTA-"
# előtaggal), hogy az új ügyfél üres rendszer helyett élő példákon tanuljon.
# Egy kattintással törölhetők.

DEMO_PARTNERS = [
    {"name": "[MINTA] Napfény Kávézó", "company_name": "Napfény Kávézó Kft.",
     "address": "1052 Budapest, Minta utca 1.", "address_zip": "1052", "address_city": "Budapest",
     "contact_name": "Minta Mária", "contact_email": "minta.maria@example.com", "contact_phone": "+36 30 000 0001"},
    {"name": "[MINTA] Irodaház Recepció", "company_name": "Minta Irodaház Zrt.",
     "address": "9021 Győr, Példa tér 2.", "address_zip": "9021", "address_city": "Győr",
     "contact_name": "Teszt Tamás", "contact_email": "teszt.tamas@example.com", "contact_phone": "+36 30 000 0002"},
    {"name": "[MINTA] Autószerviz Pihenő", "company_name": "Minta Szerviz Bt.",
     "address": "6000 Kecskemét, Próba út 3.", "address_zip": "6000", "address_city": "Kecskemét",
     "contact_name": "Példa Péter", "contact_email": "pelda.peter@example.com", "contact_phone": "+36 30 000 0003"},
]
DEMO_ASSETS = [
    {"barcode": "MINTA-0001", "name": "Automata kávégép 1.", "manufacturer": "MintaGép", "serial_number": "SN-MINTA-0001", "counter": 12480, "partner": 0},
    {"barcode": "MINTA-0002", "name": "Automata kávégép 2.", "manufacturer": "MintaGép", "serial_number": "SN-MINTA-0002", "counter": 3310, "partner": 1},
    {"barcode": "MINTA-0003", "name": "Raktári tartalék gép", "manufacturer": "MintaGép", "serial_number": "SN-MINTA-0003", "counter": 0, "partner": None},
]


@router.post("/demo-data")
async def create_demo_data(
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_role("admin")),
):
    """Minta-partnerek és -gépek létrehozása (idempotens: ami már van, kimarad)."""
    from datetime import UTC as _UTC, datetime as _dt

    from app.models import Asset, Partner

    existing_p = (
        await db.execute(select(Partner).where(Partner.name.like("[MINTA]%")))
    ).scalars().all()
    by_name = {p.name: p for p in existing_p}
    created_p = 0
    partners: list[Partner] = []
    for d in DEMO_PARTNERS:
        p = by_name.get(d["name"])
        if p is None:
            p = Partner(partner_type="customer", **d)
            db.add(p)
            created_p += 1
        partners.append(p)
    await db.flush()
    existing_a = {
        a.barcode
        for a in (await db.execute(select(Asset).where(Asset.barcode.like("MINTA-%")))).scalars().all()
    }
    created_a = 0
    for d in DEMO_ASSETS:
        if d["barcode"] in existing_a:
            continue
        partner = partners[d["partner"]] if d["partner"] is not None else None
        db.add(Asset(
            barcode=d["barcode"], name=d["name"], manufacturer=d["manufacturer"],
            serial_number=d["serial_number"], counter=d["counter"],
            status="deployed" if partner else "in_stock",
            partner_id=partner.id if partner else None,
            deployed_at=_dt.now(_UTC) if partner else None,
        ))
        created_a += 1
    await record_audit(
        db, actor=actor, action="settings.demo_data_create", entity_type="settings",
        entity_id="demo", detail={"partners": created_p, "assets": created_a}, request=request,
    )
    await db.commit()
    return {"ok": True, "partners": created_p, "assets": created_a}


@router.delete("/demo-data")
async def delete_demo_data(
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_role("admin")),
):
    """A mintaadatok eltávolítása — csak a [MINTA]/MINTA- előtagú tételek."""
    from app.models import Asset, Partner

    assets = (await db.execute(select(Asset).where(Asset.barcode.like("MINTA-%")))).scalars().all()
    for a in assets:
        await db.delete(a)
    partners = (await db.execute(select(Partner).where(Partner.name.like("[MINTA]%")))).scalars().all()
    for p in partners:
        await db.delete(p)
    try:
        await db.flush()
    except Exception:
        await db.rollback()
        raise HTTPException(status_code=409, detail={"code": "settings.demo_data_in_use"})
    await record_audit(
        db, actor=actor, action="settings.demo_data_delete", entity_type="settings",
        entity_id="demo", detail={"partners": len(partners), "assets": len(assets)}, request=request,
    )
    await db.commit()
    return {"ok": True, "partners": len(partners), "assets": len(assets)}


@router.post("/gls/test")
async def test_gls_connection(
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_role("admin")),
):
    """Kapcsolat-próba a MENTETT adatokkal — címke nem készül, csak a
    belépést ellenőrizzük egy olvasó hívással."""
    from app.services.wfm import gls_service

    try:
        return await gls_service.test_connection(db)
    except ValueError:
        raise HTTPException(status_code=422, detail={"code": "gls.not_configured"})
    except RuntimeError as exc:
        raise HTTPException(
            status_code=502, detail={"code": "gls.error", "message": str(exc)}
        )


# ─── Ügyfél-támogatás (QR-oldal tudásbázisa) ────────────────────────────────


class SupportSettingsBody(BaseModel):
    knowledge_base: str | None = Field(default=None, max_length=500_000)
    auto_kb: bool = True


@router.get("/support")
async def get_support_settings(
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_role("admin")),
):
    from app.models import SupportSettings

    row = (
        await db.execute(select(SupportSettings).where(SupportSettings.id == 1))
    ).scalar_one_or_none()
    return {
        "knowledge_base": row.knowledge_base if row else None,
        "auto_kb": row.auto_kb if row else True,
    }


@router.put("/support")
async def update_support_settings(
    body: SupportSettingsBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_role("admin")),
):
    from app.models import SupportSettings

    row = (
        await db.execute(select(SupportSettings).where(SupportSettings.id == 1))
    ).scalar_one_or_none()
    if row is None:
        row = SupportSettings(id=1)
        db.add(row)
    row.knowledge_base = body.knowledge_base
    row.auto_kb = body.auto_kb
    await record_audit(
        db, actor=actor, action="settings.support_update", entity_type="settings",
        entity_id="support", detail={"auto_kb": body.auto_kb}, request=request,
    )
    await db.commit()
    return {"knowledge_base": row.knowledge_base, "auto_kb": row.auto_kb}


# ─── Jogosultságok (szerepkör × funkció × művelet) + saját szerepkörök (RBAC v2) ──


class PermissionsBody(BaseModel):
    matrix: dict[str, list[str]]
    # {role: {feature: ["view","create","edit","delete"]}} — hiányzó = minden engedett
    actions: dict[str, dict[str, list[str]]] | None = None


def _role_out(r: Role, users: int) -> dict:
    return {
        "key": r.key, "name": r.name, "description": r.description, "level": r.level,
        "is_system": r.is_system, "users": users,
    }


async def _roles_payload(db: AsyncSession) -> dict:
    roles = await get_roles(db)
    counts = dict((await db.execute(select(User.role, sa_func.count()).group_by(User.role))).all())
    return {
        "roles": [_role_out(r, int(counts.get(r.key, 0))) for r in roles if r.key != "admin"],
        "admin": next((_role_out(r, int(counts.get(r.key, 0))) for r in roles if r.key == "admin"), None),
        "features": list(FEATURES),
        "actions_catalog": list(ACTIONS),
        "matrix": await get_permission_matrix(db),
        "actions": await get_action_matrix(db),
    }


@router.get("/permissions")
async def get_permissions(
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_role("admin")),
):
    return await _roles_payload(db)


@router.put("/permissions")
async def update_permissions(
    body: PermissionsBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_role("admin")),
):
    """A szerepkörönkénti funkció- és művelet-engedélyek mentése. Az admin nem
    konfigurálható (mindig minden funkciója és művelete megvan)."""
    valid_roles = [k for k in await get_role_levels(db) if k != "admin"]
    cleaned: dict[str, list[str]] = {}
    for role, features in body.matrix.items():
        if role not in valid_roles:
            raise HTTPException(status_code=422, detail={"code": "settings.bad_role"})
        if not isinstance(features, list):
            raise HTTPException(status_code=422, detail={"code": "settings.bad_matrix"})
        for feature in features:
            if feature not in FEATURES:
                raise HTTPException(status_code=422, detail={"code": "settings.bad_matrix"})
        cleaned[role] = sorted(set(features))
    cleaned_actions: dict[str, dict[str, list[str]]] = {}
    for role, feats in (body.actions or {}).items():
        if role not in valid_roles or not isinstance(feats, dict):
            raise HTTPException(status_code=422, detail={"code": "settings.bad_matrix"})
        cleaned_actions[role] = {}
        for feature, acts in feats.items():
            if feature not in FEATURES or not isinstance(acts, list) or any(a not in ACTIONS for a in acts):
                raise HTTPException(status_code=422, detail={"code": "settings.bad_matrix"})
            if len(acts) < len(ACTIONS):  # csak a szűkítést tároljuk
                cleaned_actions[role][feature] = [a for a in ACTIONS if a in acts]

    row = (
        await db.execute(select(PermissionSettings).where(PermissionSettings.id == 1))
    ).scalar_one_or_none()
    if row is None:
        row = PermissionSettings(id=1)
        db.add(row)
    # a nem küldött szerepkörök megtartják a jelenlegi (default/mentett) jogaikat
    current = await get_permission_matrix(db)
    current.update(cleaned)
    row.matrix = current
    if body.actions is not None:
        cur_actions = await get_action_matrix(db)
        for role in body.actions:
            cur_actions[role] = cleaned_actions.get(role, {})
        row.actions = cur_actions
    await record_audit(
        db, actor=actor, action="settings.permissions_update", entity_type="settings",
        entity_id="permissions", request=request,
    )
    await db.commit()
    return await _roles_payload(db)


class RoleBody(BaseModel):
    key: str = Field(min_length=2, max_length=32, pattern=r"^[a-z][a-z0-9_]{1,31}$")
    name: str = Field(min_length=1, max_length=64)
    description: str | None = Field(default=None, max_length=2000)
    level: int = Field(default=0, ge=0, le=1)  # 0 dolgozói, 1 vezetői szint
    copy_from: str | None = None  # melyik szerepkör jogait másolja induláskor


class RolePatchBody(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=64)
    description: str | None = Field(default=None, max_length=2000)
    level: int | None = Field(default=None, ge=0, le=1)


@router.get("/roles")
async def list_roles(
    db: AsyncSession = Depends(get_db),
    _: User = Depends(get_current_user),
):
    """Minden szerepkör (a dolgozó-űrlap legördülőjéhez is) — a jogok nélkül."""
    roles = await get_roles(db)
    return [{"key": r.key, "name": r.name, "description": r.description, "level": r.level, "is_system": r.is_system} for r in roles]


@router.post("/roles", status_code=201)
async def create_role(
    body: RoleBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_role("admin")),
):
    """Saját szerepkör (pl. „auditor”): üresen vagy egy meglévő jogaival indul,
    utána a mátrixban teljesen személyre szabható."""
    if body.key in await get_role_levels(db) or body.key == "admin":
        raise HTTPException(status_code=409, detail={"code": "settings.role_exists"})
    role = Role(key=body.key, name=body.name.strip(), description=(body.description or "").strip() or None, level=body.level, is_system=False)
    db.add(role)
    await db.flush()
    invalidate_role_cache()
    row = (await db.execute(select(PermissionSettings).where(PermissionSettings.id == 1))).scalar_one_or_none()
    if row is None:
        row = PermissionSettings(id=1)
        db.add(row)
    matrix = await get_permission_matrix(db)
    actions = await get_action_matrix(db)
    if body.copy_from:
        src = body.copy_from
        matrix[body.key] = list(FEATURES) if src == "admin" else list(matrix.get(src, []))
        actions[body.key] = dict(actions.get(src, {}))
    else:
        matrix[body.key] = []
        actions[body.key] = {}
    row.matrix = matrix
    row.actions = actions
    await record_audit(
        db, actor=actor, action="settings.role_create", entity_type="role", entity_id=body.key,
        detail={"name": body.name, "level": body.level, "copy_from": body.copy_from}, request=request,
    )
    await db.commit()
    return await _roles_payload(db)


@router.patch("/roles/{key}")
async def update_role(
    key: str,
    body: RolePatchBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_role("admin")),
):
    role = (await db.execute(select(Role).where(Role.key == key))).scalar_one_or_none()
    if role is None:
        raise HTTPException(status_code=404, detail={"code": "settings.role_not_found"})
    if body.name is not None:
        role.name = body.name.strip()
    if body.description is not None:
        role.description = body.description.strip() or None
    if body.level is not None:
        if role.is_system:
            raise HTTPException(status_code=422, detail={"code": "settings.role_system"})
        role.level = body.level
        invalidate_role_cache()
    await record_audit(db, actor=actor, action="settings.role_update", entity_type="role", entity_id=key, request=request)
    await db.commit()
    return await _roles_payload(db)


@router.delete("/roles/{key}")
async def delete_role(
    key: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_role("admin")),
):
    """Csak saját szerepkör törölhető, és csak ha senki nincs benne."""
    role = (await db.execute(select(Role).where(Role.key == key))).scalar_one_or_none()
    if role is None:
        raise HTTPException(status_code=404, detail={"code": "settings.role_not_found"})
    if role.is_system:
        raise HTTPException(status_code=422, detail={"code": "settings.role_system"})
    users = (await db.execute(select(sa_func.count()).select_from(User).where(User.role == key))).scalar_one()
    if users:
        raise HTTPException(status_code=409, detail={"code": "settings.role_in_use", "users": int(users)})
    row = (await db.execute(select(PermissionSettings).where(PermissionSettings.id == 1))).scalar_one_or_none()
    if row is not None:
        m = dict(row.matrix or {}); m.pop(key, None); row.matrix = m
        a = dict(row.actions or {}); a.pop(key, None); row.actions = a
    await db.delete(role)
    invalidate_role_cache()
    await record_audit(db, actor=actor, action="settings.role_delete", entity_type="role", entity_id=key, request=request)
    await db.commit()
    return await _roles_payload(db)


# ─── Értesítések ─────────────────────────────────────────────────────────────


class NotificationBody(BaseModel):
    daily_enabled: bool = False
    recipients: str | None = Field(default=None, max_length=2000)
    send_hour: int = Field(default=6, ge=0, le=23)
    weekly_backup: bool = False
    auto_receipt: bool = False
    # WhatsApp (Meta Cloud API)
    wa_enabled: bool = False
    wa_phone_id: str | None = Field(default=None, max_length=64)
    wa_recipients: str | None = Field(default=None, max_length=2000)
    # Token: None/üres = meglévő megtartása; "-" = törlés; egyéb = beállítás.
    wa_token: str | None = Field(default=None, max_length=512)
    # Telegram (Bot API)
    tg_enabled: bool = False
    tg_chat_ids: str | None = Field(default=None, max_length=2000)
    tg_token: str | None = Field(default=None, max_length=512)  # ugyanaz a szemantika
    # Beépített Telegram-értesítések: mely eseményekről menjen üzenet.
    tg_events: list[str] = Field(default_factory=list, max_length=32)
    # 128. kör: heti vezetői digest + számla-emlékeztető lépcső
    weekly_digest: bool = False
    weekly_day: int = Field(default=0, ge=0, le=6)
    reminders_enabled: bool = False
    reminder_days: str | None = Field(default=None, max_length=64, pattern="^[0-9,; ]*$")
    # 153. kör: el nem végzett feladatok automatikus átütemezése (alapból BE)
    task_carry_over: bool = True
    # 179. kör: reggeli brief a Telegram-csoportba is (e-mail nélkül is megy)
    daily_telegram: bool = False

    @field_validator("tg_events")
    @classmethod
    def _check_tg_events(cls, v: list[str]) -> list[str]:
        from app.services.wfm.automation import TRIGGERS

        bad = [x for x in v if x not in TRIGGERS]
        if bad:
            raise ValueError("notifications.bad_tg_event")
        return v


@router.get("/notifications")
async def get_notification_settings(
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_role("admin")),
):
    from app.services.wfm.notifier import get_or_create_settings as _get

    row = await _get(db)
    await db.commit()
    return {
        "daily_enabled": row.daily_enabled,
        "task_carry_over": bool(row.task_carry_over),
        "recipients": row.recipients,
        "send_hour": row.send_hour,
        "weekly_backup": row.weekly_backup,
        "auto_receipt": row.auto_receipt,
        "wa_enabled": row.wa_enabled,
        "wa_phone_id": row.wa_phone_id,
        "wa_recipients": row.wa_recipients,
        "wa_token_set": row.wa_token_encrypted is not None,
        "tg_enabled": row.tg_enabled,
        "tg_chat_ids": row.tg_chat_ids,
        "tg_token_set": row.tg_token_encrypted is not None,
        "tg_events": [
            x.strip() for x in (row.tg_events or "").split(",") if x.strip()
        ],
        "last_daily_sent": row.last_daily_sent,
        "last_backup_sent": row.last_backup_sent,
        "weekly_digest": bool(row.weekly_digest),
        "weekly_day": int(row.weekly_day or 0),
        "last_weekly_sent": row.last_weekly_sent,
        "reminders_enabled": bool(row.reminders_enabled),
        "reminder_days": row.reminder_days or "3,7,14",
        "daily_telegram": bool(getattr(row, "daily_telegram", False)),
    }


@router.put("/notifications")
async def update_notification_settings(
    body: NotificationBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_role("admin")),
):
    from app.services.wfm.notifier import get_or_create_settings as _get

    row = await _get(db)
    row.daily_enabled = body.daily_enabled
    row.task_carry_over = body.task_carry_over
    row.daily_telegram = body.daily_telegram
    row.recipients = (body.recipients or "").strip() or None
    row.send_hour = body.send_hour
    row.weekly_backup = body.weekly_backup
    row.auto_receipt = body.auto_receipt
    row.wa_enabled = body.wa_enabled
    row.wa_phone_id = (body.wa_phone_id or "").strip() or None
    row.wa_recipients = (body.wa_recipients or "").strip() or None
    row.tg_enabled = body.tg_enabled
    row.tg_chat_ids = (body.tg_chat_ids or "").strip() or None
    row.tg_events = ",".join(body.tg_events) or None
    row.weekly_digest = body.weekly_digest
    row.weekly_day = body.weekly_day
    row.reminders_enabled = body.reminders_enabled
    row.reminder_days = (body.reminder_days or "").strip() or None
    if body.wa_token or body.tg_token:
        from app.core.crypto import encrypt_pii

        if body.wa_token:
            row.wa_token_encrypted = (
                None if body.wa_token.strip() == "-" else encrypt_pii(body.wa_token.strip())
            )
        if body.tg_token:
            row.tg_token_encrypted = (
                None if body.tg_token.strip() == "-" else encrypt_pii(body.tg_token.strip())
            )
    await record_audit(
        db, actor=actor, action="settings.notifications_update", entity_type="settings",
        entity_id="notifications", request=request,
    )
    await db.commit()
    return {"ok": True}


# ─── Munkarend (ünnep-áthelyezések) és Mt.-figyelés ─────────────────────────


class CalendarBody(BaseModel):
    rest_days: list[str] = Field(default_factory=list, max_length=31)
    worked_saturdays: list[str] = Field(default_factory=list, max_length=31)
    note: str | None = Field(default=None, max_length=512)


@router.get("/calendar/{year}")
async def get_calendar_year(
    year: int,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_role("admin")),
):
    """Az adott év munkarendje: beégetett + DB-beli adatok, forrással."""
    from sqlalchemy import select as sa_select

    from app.models import CalendarOverride
    from app.services.wfm.holidays import (
        REST_DAY_OVERRIDES, WORKED_SATURDAYS, public_holidays,
    )

    row = (
        await db.execute(
            sa_select(CalendarOverride).where(CalendarOverride.year == year)
        )
    ).scalar_one_or_none()
    builtin_rest = sorted(str(d) for d in REST_DAY_OVERRIDES.get(year, set()))
    builtin_sat = sorted(str(d) for d in WORKED_SATURDAYS.get(year, set()))
    from app.services.wfm.notifier import get_or_create_settings as _get

    notif = await _get(db)
    await db.commit()
    return {
        "year": year,
        "holidays": sorted(str(d) for d in public_holidays(year)),
        "builtin_rest_days": builtin_rest,
        "builtin_worked_saturdays": builtin_sat,
        "rest_days": row.rest_days if row else [],
        "worked_saturdays": row.worked_saturdays if row else [],
        "source": row.source if row else None,
        "note": row.note if row else None,
        "updated_at": row.updated_at.isoformat() if row else None,
        "cal_last_check": notif.cal_last_check,
        "mt_last_check": notif.mt_last_check,
        "mt_last_result": notif.mt_last_result,
    }


@router.put("/calendar/{year}")
async def put_calendar_year(
    year: int,
    body: CalendarBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_role("admin")),
):
    """Az év munkarendjének kézi rögzítése/javítása (source='manual')."""
    from datetime import date as date_cls

    from sqlalchemy import select as sa_select

    from app.models import CalendarOverride
    from app.services.wfm.holidays import load_overrides

    try:
        rest = [str(date_cls.fromisoformat(x)) for x in body.rest_days]
        sat = [str(date_cls.fromisoformat(x)) for x in body.worked_saturdays]
    except ValueError:
        raise HTTPException(status_code=422, detail={"code": "calendar.bad_date"})
    if any(not x.startswith(str(year)) for x in rest + sat):
        raise HTTPException(status_code=422, detail={"code": "calendar.wrong_year"})
    if any(date_cls.fromisoformat(x).weekday() != 5 for x in sat):
        raise HTTPException(status_code=422, detail={"code": "calendar.not_saturday"})

    row = (
        await db.execute(
            sa_select(CalendarOverride).where(CalendarOverride.year == year)
        )
    ).scalar_one_or_none()
    if row is None:
        row = CalendarOverride(year=year)
        db.add(row)
    row.rest_days = rest
    row.worked_saturdays = sat
    row.source = "manual"
    row.note = body.note
    await record_audit(
        db, actor=actor, action="settings.calendar_update", entity_type="settings",
        entity_id=f"calendar-{year}",
        detail={"rest_days": rest, "worked_saturdays": sat}, request=request,
    )
    await db.commit()
    await load_overrides(db)
    return {"ok": True}


@router.post("/calendar/refresh")
async def refresh_calendar_now(
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_role("admin")),
):
    """A hiányzó évek munkarendjének azonnali AI-lekérése (a havi őr
    átugrásával)."""
    from app.services.wfm.calendar_watch import ensure_next_year_calendar
    from app.services.wfm.notifier import get_or_create_settings as _get

    row = await _get(db)
    row.cal_last_check = None  # az őr átugrása kézi futtatásnál
    await db.commit()
    try:
        added = await ensure_next_year_calendar(db)
    except Exception:
        raise HTTPException(status_code=502, detail={"code": "calendar.ai_failed"})
    return {"ok": True, "added": added}


@router.post("/mt-check")
async def run_mt_check_now(
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_role("admin")),
):
    """Azonnali Mt.-változás-ellenőrzés (a havi őr átugrásával)."""
    from app.services.wfm.calendar_watch import monthly_mt_check
    from app.services.wfm.notifier import get_or_create_settings as _get

    row = await _get(db)
    row.mt_last_check = None
    await db.commit()
    try:
        ran = await monthly_mt_check(db)
    except Exception:
        raise HTTPException(status_code=502, detail={"code": "calendar.ai_failed"})
    row = await _get(db)
    result = row.mt_last_result
    await db.commit()
    if not ran:
        raise HTTPException(status_code=422, detail={"code": "settings.ai_not_configured"})
    return {"ok": True, "result": result}


class WhatsAppTestBody(BaseModel):
    to: str | None = None  # None = az első beállított WhatsApp-címzett


@router.post("/notifications/whatsapp-test")
async def send_whatsapp_test(
    body: WhatsAppTestBody,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_role("admin")),
):
    """Próba-üzenet a WhatsApp-bekötés ellenőrzésére."""
    from app.services.wfm.whatsapp import load_whatsapp_config, send_whatsapp

    config = await load_whatsapp_config(db)
    await db.commit()
    if config is None:
        raise HTTPException(status_code=422, detail={"code": "whatsapp.not_configured"})
    to = body.to or (config["recipients"][0] if config["recipients"] else None)
    if not to:
        raise HTTPException(status_code=422, detail={"code": "whatsapp.no_recipient"})
    ok = await send_whatsapp(config, to, "Iwfm próba-üzenet — a WhatsApp-bekötés működik. ✅")
    if not ok:
        raise HTTPException(status_code=422, detail={"code": "whatsapp.send_failed"})
    return {"ok": True, "to": to}


class TelegramTestBody(BaseModel):
    chat_id: str | None = None  # None = az első beállított chat


@router.post("/notifications/telegram-test")
async def send_telegram_test(
    body: TelegramTestBody,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_role("admin")),
):
    """Próba-üzenet a Telegram-bekötés ellenőrzésére."""
    from app.services.wfm.telegram import load_telegram_config, send_telegram

    config = await load_telegram_config(db)
    await db.commit()
    if config is None:
        raise HTTPException(status_code=422, detail={"code": "telegram.not_configured"})
    chat = body.chat_id or (config["chat_ids"][0] if config["chat_ids"] else None)
    if not chat:
        raise HTTPException(status_code=422, detail={"code": "telegram.no_recipient"})
    ok = await send_telegram(config, chat, "Iwfm próba-üzenet — a Telegram-bekötés működik. ✅")
    if not ok:
        raise HTTPException(status_code=422, detail={"code": "telegram.send_failed"})
    return {"ok": True, "chat_id": chat}


@router.post("/notifications/test")
async def send_test_digest(
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_role("admin")),
):
    """Próba: a napi összefoglaló azonnali kiküldése a címzetteknek."""
    from app.services.wfm.email_service import load_smtp_config, send_email
    from app.services.wfm.notifier import (
        _recipients,
        build_daily_digest,
        get_or_create_settings as _get,
    )

    row = await _get(db)
    recipients = _recipients(row)
    if not recipients:
        raise HTTPException(status_code=422, detail={"code": "settings.no_recipients"})
    smtp = await load_smtp_config(db)
    if smtp is None:
        raise HTTPException(status_code=422, detail={"code": "settings.smtp_not_configured"})
    body = await build_daily_digest(db)
    sent = 0
    for to in recipients:
        if await send_email(smtp, to, "Iwfm napi összefoglaló (próba)", body):
            sent += 1
    return {"sent": sent}


@router.post(
    "/billingo/test",
    dependencies=[Depends(_require_any_invoicer)],
)
async def test_billingo(
    company: str | None = Query(default=None),  # xp (alap) | pc
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_role("admin")),
):
    """Kapcsolat-teszt: számlatömbök lekérése (block_id kiválasztásához is)."""
    from app.services.wfm.invoicing import test_connection

    try:
        return await test_connection(db, company)
    except ValueError:
        raise HTTPException(status_code=422, detail={"code": "settings.billingo_not_configured"})
    except Exception:
        raise HTTPException(status_code=502, detail={"code": "settings.billingo_test_failed"})


# ── Munkaidő-szabályok (117. kör, spec 11.3: céges réteg) ────────────────────
# A törvényi értékek a labor_rules.py-ban (és a Flotta felülírásában) élnek,
# itt csak a cég saját szigorításai; a törvényi minimum alá nem mehet.

class WorkRulesBody(BaseModel):
    # 160. kör: céges alapértelmezett munkaidő + kötelező aláírás a kioszkon
    default_work_start: time | None = None
    default_work_end: time | None = None
    kiosk_signature: bool = False
    # 191. kör: helyadat a blokkolásnál
    clock_location: str = "off"
    clock_radius_m: int = Field(default=300, ge=50, le=5000)
    phone_clock: bool = False
    clock_sites: list[dict] | None = None
    # 194. kör: Telegram műszak-emlékeztető
    shift_reminders: bool = False
    shift_reminder_minutes: int = Field(default=5, ge=1, le=120)
    shift_reminder_start_text: str | None = Field(default=None, max_length=500)
    shift_reminder_end_text: str | None = Field(default=None, max_length=500)
    break_minutes: int | None = Field(default=None, ge=0, le=240)
    break_per_hours: int | None = Field(default=None, ge=1, le=12)
    break_paid: bool = False
    sunday_bonus_default: bool = True
    group_by_site: bool = True
    # {"annual": {"code": "SZ", "paid": true, "hours": true}, …}
    absence_codes: dict[str, dict] | None = None
    # 139. kör: bérprogram jogcím-kódok {"worked_hours": "MUNKAORA", "abs_SZ": "SZAB", …}
    paycodes: dict[str, str] | None = None

    @field_validator("clock_location")
    @classmethod
    def _clock_mode(cls, v: str) -> str:
        from app.services.wfm.clock_geo import MODES

        if v not in MODES:
            raise ValueError("clock_location must be off|optional|required")
        return v

    @field_validator("absence_codes")
    @classmethod
    def _codes(cls, v: dict[str, dict] | None) -> dict[str, dict] | None:
        if not v:
            return None
        out: dict[str, dict] = {}
        for key, cfg in v.items():
            if key not in ("annual", "sick", "unpaid", "other") or not isinstance(cfg, dict):
                continue
            code = str(cfg.get("code") or "").strip().upper()[:8]
            if not code:
                continue
            out[key] = {
                "code": code,
                "paid": bool(cfg.get("paid", key in ("annual", "sick"))),
                "hours": bool(cfg.get("hours", key != "unpaid")),
            }
        return out or None


async def _get_or_create_work_rules(db: AsyncSession) -> WorkRulesSettings:
    row = (
        await db.execute(select(WorkRulesSettings).where(WorkRulesSettings.id == 1))
    ).scalar_one_or_none()
    if row is None:
        row = WorkRulesSettings(id=1)
        db.add(row)
        await db.flush()
    return row


async def _work_rules_out(db: AsyncSession, row: WorkRulesSettings) -> dict:
    from datetime import date as _date

    from app.services.wfm.labor_rules import merged_rulesets, rules_for
    from app.services.wfm.timesheet_calc import DEFAULT_ABSENCE_CODES, company_rules_from_row

    lic = await license_service.get_license_row(db)
    overrides = (lic.labor_rules_override if lic is not None else None) or []
    current = rules_for(_date.today(), overrides)
    return {
        "break_minutes": row.break_minutes,
        "break_per_hours": row.break_per_hours,
        "break_paid": bool(row.break_paid),
        "sunday_bonus_default": bool(row.sunday_bonus_default),
        "group_by_site": bool(row.group_by_site),
        "default_work_start": row.default_work_start.strftime("%H:%M") if row.default_work_start else None,
        "default_work_end": row.default_work_end.strftime("%H:%M") if row.default_work_end else None,
        "kiosk_signature": bool(row.kiosk_signature),
        "clock_location": row.clock_location or "off",
        "clock_radius_m": int(row.clock_radius_m or 300),
        "phone_clock": bool(row.phone_clock),
        "clock_sites": list(row.clock_sites or []),
        "shift_reminders": bool(row.shift_reminders),
        "shift_reminder_minutes": int(row.shift_reminder_minutes or 5),
        "shift_reminder_start_text": row.shift_reminder_start_text,
        "shift_reminder_end_text": row.shift_reminder_end_text,
        "shift_reminder_defaults": {
            "start": __import__("app.services.wfm.shift_reminders", fromlist=["DEFAULT_START_TEXT"]).DEFAULT_START_TEXT,
            "end": __import__("app.services.wfm.shift_reminders", fromlist=["DEFAULT_END_TEXT"]).DEFAULT_END_TEXT,
        },
        "absence_codes": company_rules_from_row(row).absence_codes,
        "absence_codes_default": DEFAULT_ABSENCE_CODES,
        "paycodes": row.paycodes or {},
        "paycodes_defs": [
            {"key": k, "code": c, "name": n, "unit": u} for k, c, n, u in __import__("app.services.wfm.paycodes", fromlist=["PAYCODE_DEFS"]).PAYCODE_DEFS
        ],
        # csak olvasható: a hatályos törvényi készlet és a verziók
        "law": current.as_dict(),
        "law_versions": [r.valid_from.isoformat() for r in merged_rulesets(overrides)],
        "law_override_count": len(overrides),
    }


@router.get("/work-rules")
async def get_work_rules(
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_role("admin")),
):
    row = await _get_or_create_work_rules(db)
    out = await _work_rules_out(db, row)
    await db.commit()
    return out


@router.put("/work-rules")
async def put_work_rules(
    body: WorkRulesBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: User = Depends(require_role("admin")),
):
    from datetime import date as _date

    from app.services.wfm.labor_rules import rules_for

    row = await _get_or_create_work_rules(db)
    if body.break_per_hours and not body.break_paid:
        # a céges szabály csak SZIGORÍTHAT: 8 és 10 órás napra sem adhat
        # kevesebb szünetet a törvényi lépcsőnél (Mt. 103. §)
        lic = await license_service.get_license_row(db)
        law = rules_for(_date.today(), (lic.labor_rules_override if lic else None) or [])
        for worked in (8 * 60, 10 * 60):
            own = (worked // (body.break_per_hours * 60)) * (body.break_minutes or 0)
            if own < law.law_break_minutes(worked):
                raise HTTPException(status_code=422, detail={"code": "work_rules.below_law"})
    row.break_minutes = body.break_minutes
    row.break_per_hours = body.break_per_hours
    row.break_paid = body.break_paid
    row.sunday_bonus_default = body.sunday_bonus_default
    row.group_by_site = body.group_by_site
    row.default_work_start = body.default_work_start
    row.default_work_end = body.default_work_end
    row.kiosk_signature = body.kiosk_signature
    # 191. kör: helyadat-szabályok + telephelyek (cím → koordináta best-effort)
    from app.services.wfm.clock_geo import geocode_sites, normalize_sites

    row.clock_location = body.clock_location
    row.clock_radius_m = body.clock_radius_m
    row.phone_clock = body.phone_clock
    row.clock_sites = await geocode_sites(normalize_sites(body.clock_sites), row.clock_sites) or None
    row.shift_reminders = body.shift_reminders
    row.shift_reminder_minutes = body.shift_reminder_minutes
    row.shift_reminder_start_text = (body.shift_reminder_start_text or "").strip() or None
    row.shift_reminder_end_text = (body.shift_reminder_end_text or "").strip() or None
    row.absence_codes = body.absence_codes
    row.paycodes = {
        str(k)[:32]: str(v).strip()[:16] for k, v in (body.paycodes or {}).items() if str(v).strip()
    } or None
    await record_audit(
        db, actor=actor, action="settings.work_rules", entity_type="settings",
        entity_id="work_rules", detail=body.model_dump(mode="json"), request=request,
    )
    out = await _work_rules_out(db, row)
    await db.commit()
    return out
