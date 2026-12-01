"""Gépcímke-sablonok (202. kör): szerkeszthető címke a Beállításokban.

- három beépített sablon (Kártya, Sáv, Fejléc) — mind átírható, visszaállítható;
  a „Kártya” az alapértelmezett és az ELRENDEZÉSE ZÁRT: csak a szövegei
  (felhívás, tulajdon-felirat, előtagok) módosíthatók — saját másolata viszont
  szabadon szerkeszthető;
- saját sablon új néven menthető, törölhető; egy sablon aktív (ezt nyomtatjuk);
- előnézet: a szerver rajzolja a Godex bitképét (PNG), így pixelre az látszik,
  ami a nyomtatóból kijön; próbanyomtatás a Godex sorba.
Csak admin.
"""

from __future__ import annotations

import base64
import copy
import io
import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import record_audit, require_role
from app.db import get_db
from app.models import MachineLabelTemplate, PrintJob, User
from app.services.wfm.label_layout import (
    BUILTIN_TEMPLATES,
    SAMPLE_ITEM,
    LabelLayout,
    builtin_layout,
    normalize_layout,
    render_layout_image,
)

router = APIRouter()

LOCKED_KEY = "card"  # a Kártya elrendezése zárt — csak szöveg módosítható


class TemplateOut(BaseModel):
    id: str
    name: str
    builtin_key: str | None
    locked_layout: bool
    is_active: bool
    layout: dict
    updated_at: datetime


class TemplateBody(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    layout: LabelLayout


class TemplatePatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=64)
    layout: LabelLayout | None = None


class SampleIn(BaseModel):
    name: str = Field(default=SAMPLE_ITEM["name"], max_length=120)
    barcode: str = Field(default=SAMPLE_ITEM["barcode"], max_length=64)
    serial_number: str = Field(default=SAMPLE_ITEM["serial_number"], max_length=64)
    phone: str = Field(default=SAMPLE_ITEM["phone"], max_length=32)
    partner_name: str = Field(default=SAMPLE_ITEM["partner_name"], max_length=120)
    customer_owned: bool = False


class PreviewBody(BaseModel):
    layout: LabelLayout
    sample: SampleIn = Field(default_factory=SampleIn)


def _out(t: MachineLabelTemplate) -> TemplateOut:
    return TemplateOut(
        id=str(t.id), name=t.name, builtin_key=t.builtin_key,
        locked_layout=t.builtin_key == LOCKED_KEY, is_active=t.is_active,
        layout=normalize_layout(t.layout).model_dump(), updated_at=t.updated_at,
    )


async def ensure_builtins(db: AsyncSession) -> None:
    """A beépített sablonok létrehozása (első használatkor); a Kártya aktív."""
    rows = (await db.execute(select(MachineLabelTemplate))).scalars().all()
    have = {r.builtin_key for r in rows if r.builtin_key}
    changed = False
    for i, (key, name, layout) in enumerate(BUILTIN_TEMPLATES):
        if key not in have:
            db.add(MachineLabelTemplate(name=name, builtin_key=key, layout=copy.deepcopy(layout), sort=i,
                                        is_active=(key == LOCKED_KEY and not any(r.is_active for r in rows))))
            changed = True
    if changed:
        await db.flush()


async def active_layout(db: AsyncSession) -> dict:
    """Az aktív sablon elrendezése (nincs → beépített Kártya)."""
    t = (await db.execute(select(MachineLabelTemplate).where(MachineLabelTemplate.is_active.is_(True)))).scalars().first()
    return normalize_layout(t.layout if t else None).model_dump()


async def _get(db: AsyncSession, tid: str) -> MachineLabelTemplate:
    try:
        uid = uuid.UUID(tid)
    except ValueError:
        raise HTTPException(status_code=404, detail={"code": "label_template.not_found"})
    t = (await db.execute(select(MachineLabelTemplate).where(MachineLabelTemplate.id == uid))).scalar_one_or_none()
    if t is None:
        raise HTTPException(status_code=404, detail={"code": "label_template.not_found"})
    return t


def _locked_merge(key: str, new_layout: dict) -> dict:
    """Zárt elrendezés: a beépített geometria marad, csak a szövegek jönnek át."""
    base = builtin_layout(key)
    by_id = {e["id"]: e for e in new_layout.get("elements", [])}
    for el in base["elements"]:
        src = by_id.get(el["id"])
        if src:
            el["text"] = str(src.get("text", el.get("text", "")))[:120]
            el["label"] = str(src.get("label", el.get("label", "")))[:64]
            el["show"] = bool(src.get("show", True))
    return base


@router.get("")
async def list_templates(db: AsyncSession = Depends(get_db), _: User = Depends(require_role("admin"))):
    await ensure_builtins(db)
    await db.commit()
    rows = (await db.execute(select(MachineLabelTemplate).order_by(MachineLabelTemplate.sort, MachineLabelTemplate.created_at))).scalars().all()
    active = next((r for r in rows if r.is_active), None)
    return {"active_id": str(active.id) if active else None, "items": [_out(r) for r in rows]}


@router.post("", status_code=201)
async def create_template(body: TemplateBody, request: Request, db: AsyncSession = Depends(get_db), actor: User = Depends(require_role("admin"))):
    """Saját sablon mentése (pl. a Kártya másolata — az már szabadon szerkeszthető)."""
    await ensure_builtins(db)
    n = len((await db.execute(select(MachineLabelTemplate.id))).scalars().all())
    if n >= 30:
        raise HTTPException(status_code=422, detail={"code": "label_template.too_many"})
    t = MachineLabelTemplate(name=body.name.strip(), builtin_key=None, layout=body.layout.model_dump(), sort=100 + n)
    db.add(t)
    await db.flush()
    await record_audit(db, actor=actor, action="label_template.create", entity_type="label_template", entity_id=str(t.id), detail={"name": t.name}, request=request)
    await db.commit()
    await db.refresh(t)
    return _out(t)


@router.put("/{tid}")
async def update_template(tid: str, body: TemplatePatch, request: Request, db: AsyncSession = Depends(get_db), actor: User = Depends(require_role("admin"))):
    t = await _get(db, tid)
    if body.name is not None:
        t.name = body.name.strip()
    if body.layout is not None:
        new = body.layout.model_dump()
        t.layout = _locked_merge(t.builtin_key, new) if t.builtin_key == LOCKED_KEY else new
    t.updated_at = datetime.now(UTC)
    await record_audit(db, actor=actor, action="label_template.update", entity_type="label_template", entity_id=str(t.id), detail={"name": t.name}, request=request)
    await db.commit()
    await db.refresh(t)
    return _out(t)


@router.post("/{tid}/reset")
async def reset_template(tid: str, request: Request, db: AsyncSession = Depends(get_db), actor: User = Depends(require_role("admin"))):
    """Beépített sablon visszaállítása az eredetire."""
    t = await _get(db, tid)
    if not t.builtin_key:
        raise HTTPException(status_code=422, detail={"code": "label_template.not_builtin"})
    t.layout = builtin_layout(t.builtin_key)
    t.name = next(n for k, n, _l in BUILTIN_TEMPLATES if k == t.builtin_key)
    t.updated_at = datetime.now(UTC)
    await record_audit(db, actor=actor, action="label_template.reset", entity_type="label_template", entity_id=str(t.id), request=request)
    await db.commit()
    await db.refresh(t)
    return _out(t)


@router.post("/{tid}/activate")
async def activate_template(tid: str, request: Request, db: AsyncSession = Depends(get_db), actor: User = Depends(require_role("admin"))):
    t = await _get(db, tid)
    for r in (await db.execute(select(MachineLabelTemplate))).scalars().all():
        r.is_active = r.id == t.id
    await record_audit(db, actor=actor, action="label_template.activate", entity_type="label_template", entity_id=str(t.id), detail={"name": t.name}, request=request)
    await db.commit()
    return {"ok": True, "active_id": str(t.id)}


@router.delete("/{tid}")
async def delete_template(tid: str, request: Request, db: AsyncSession = Depends(get_db), actor: User = Depends(require_role("admin"))):
    t = await _get(db, tid)
    if t.builtin_key:
        raise HTTPException(status_code=422, detail={"code": "label_template.builtin"})
    if t.is_active:
        raise HTTPException(status_code=422, detail={"code": "label_template.active"})
    await db.delete(t)
    await record_audit(db, actor=actor, action="label_template.delete", entity_type="label_template", entity_id=tid, detail={"name": t.name}, request=request)
    await db.commit()
    return {"ok": True}


def _sample_item(s: SampleIn) -> dict:
    return {
        **SAMPLE_ITEM,
        "name": s.name, "barcode": s.barcode, "serial_number": s.serial_number or None,
        "phone": s.phone or None, "partner_name": s.partner_name, "customer_owned": s.customer_owned, "rented": False,
    }


@router.post("/preview")
async def preview(body: PreviewBody, _: User = Depends(require_role("admin"))):
    """A címke képe PNG-ben — pontosan a Godex-bitkép (8 dot/mm)."""
    img = render_layout_image(body.layout.model_dump(), _sample_item(body.sample))
    buf = io.BytesIO()
    img.convert("L").save(buf, format="PNG")
    return Response(content=buf.getvalue(), media_type="image/png", headers={"Cache-Control": "no-store"})


@router.post("/{tid}/test-print")
async def test_print(tid: str, body: SampleIn, request: Request, db: AsyncSession = Depends(get_db), actor: User = Depends(require_role("admin"))):
    """Minta-címke a Godex nyomtatási sorba ezzel a sablonnal (az ügynök küldi ki)."""
    from app.api.print_jobs import _get_or_create_settings
    from app.services.wfm.qr_label import build_qr_labels_ezpl

    t = await _get(db, tid)
    lay = normalize_layout(t.layout).model_dump()
    item = {**_sample_item(body), "layout": lay, "size": f"{int(round(lay['width_mm']))}x{int(round(lay['height_mm']))}"}
    st = await _get_or_create_settings(db)
    binary = (st.agent_version or 0) >= 4
    job = PrintJob(
        kind="ezpl_b64" if binary else "qr_label",
        label=f"Minta-címke ({t.name})",
        payload=(base64.b64encode(build_qr_labels_ezpl([item], binary=True)).decode("ascii") if binary
                 else build_qr_labels_ezpl([item], binary=False).decode("ascii")),
        created_by=actor.id,
    )
    db.add(job)
    await record_audit(db, actor=actor, action="print.enqueue", entity_type="print_job", detail={"count": 1, "sample": True}, request=request)
    await db.commit()
    return {"ok": True, "job_id": str(job.id), "binary": binary}
