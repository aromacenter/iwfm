"""Telegram műszak-emlékeztető (194. kör).

A beosztás szerinti (KÖZZÉTETT) műszak kezdete és vége előtt N perccel személyes
Telegram-üzenet a dolgozónak: „jelentkezz be / ki a kioszkon”. Tényszerűség:
nem blokkol semmit, csak emlékeztet. Kihagyja, aki a kezdés előtt már be van
blokkolva, és a végénél azt, aki nincs beblokkolva (már kiblokkolt vagy be sem
jött). Egy műszakhoz egy-egy üzenet megy: a kiküldést naplósor jelzi
(telegram.shift_reminder), ez a duplázás-védelem újraindítás után is.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)

_BUDAPEST = ZoneInfo("Europe/Budapest")
AUDIT_ACTION = "telegram.shift_reminder"

DEFAULT_START_TEXT = (
    "☀️ {koszones}, {nev}! A munkaidőd {perc} perc múlva ({kezdes}) kezdődik — "
    "ne felejts el bejelentkezni a kioszkon."
)
DEFAULT_END_TEXT = (
    "⏰ {perc} perc múlva ({vege}) lejár a mai műszakod — jelentkezz ki a kioszkon, "
    "amennyiben végeztél a napi teendőiddel."
)
PLACEHOLDERS = ("nev", "perc", "kezdes", "vege", "koszones")


def render(template: str, values: dict) -> str:
    out = template
    for key in PLACEHOLDERS:
        out = out.replace("{" + key + "}", str(values.get(key, "")))
    return out


def greeting(start_local: datetime) -> str:
    return "Jó reggelt" if start_local.hour < 11 else "Szia"


async def run_shift_reminders(db: AsyncSession, *, now: datetime | None = None) -> int:
    """Egy kör: a következő N percben kezdődő/végződő műszakokhoz üzenet. Vissza:
    hány üzenet ment ki. A hívó commitol (a naplósor is akkor rögzül)."""
    from app.api.deps import record_audit
    from app.models import AuditEvent, Employee, Shift, TimeEntry, WorkRulesSettings
    from app.services.wfm.license import module_enabled
    from app.services.wfm.telegram import send_personal

    row = (await db.execute(select(WorkRulesSettings).where(WorkRulesSettings.id == 1))).scalar_one_or_none()
    if row is None or not row.shift_reminders:
        return 0
    if not await module_enabled(db, "schedule"):
        return 0
    lead = timedelta(minutes=max(1, int(row.shift_reminder_minutes or 5)))
    now = now or datetime.now(UTC)
    now_local = now.astimezone(_BUDAPEST)
    today = now_local.date()
    days = (today - timedelta(days=1), today)  # tegnapi éjszakai műszak vége is ma lehet
    shifts = (
        await db.execute(
            select(Shift).where(Shift.status == "published", Shift.work_date.in_(days))
        )
    ).scalars().all()
    if not shifts:
        return 0
    emp_ids = {s.employee_id for s in shifts}
    employees = {
        e.id: e for e in (
            await db.execute(select(Employee).where(Employee.id.in_(emp_ids), Employee.status == "active"))
        ).scalars().all()
        if e.telegram_chat_id
    }
    if not employees:
        return 0
    clocked_in = {
        eid for (eid,) in (
            await db.execute(
                select(TimeEntry.employee_id).where(
                    TimeEntry.employee_id.in_(list(employees)), TimeEntry.clock_out.is_(None)
                )
            )
        ).all()
    }
    shift_ids = [str(s.id) for s in shifts]
    already = {
        (eid, (detail or {}).get("kind"))
        for eid, detail in (
            await db.execute(
                select(AuditEvent.entity_id, AuditEvent.detail).where(
                    AuditEvent.action == AUDIT_ACTION, AuditEvent.entity_id.in_(shift_ids)
                )
            )
        ).all()
    }
    start_tpl = (row.shift_reminder_start_text or "").strip() or DEFAULT_START_TEXT
    end_tpl = (row.shift_reminder_end_text or "").strip() or DEFAULT_END_TEXT

    sent = 0
    for s in shifts:
        emp = employees.get(s.employee_id)
        if emp is None:
            continue
        start_dt = datetime.combine(s.work_date, s.start_time, tzinfo=_BUDAPEST)
        end_dt = datetime.combine(s.work_date, s.end_time, tzinfo=_BUDAPEST)
        if end_dt <= start_dt:
            end_dt += timedelta(days=1)
        name = f"{emp.first_name}".strip() or f"{emp.last_name} {emp.first_name}"
        values = {
            "nev": name, "perc": int(lead.total_seconds() // 60),
            "kezdes": start_dt.strftime("%H:%M"), "vege": end_dt.strftime("%H:%M"), "koszones": greeting(start_dt),
        }
        for kind, at, tpl in (("start", start_dt, start_tpl), ("end", end_dt, end_tpl)):
            if not (at - lead <= now_local < at):
                continue
            if (str(s.id), kind) in already:
                continue
            if kind == "start" and emp.id in clocked_in:
                continue  # már be van blokkolva, nem kell emlékeztetni
            if kind == "end" and emp.id not in clocked_in:
                continue  # nincs beblokkolva (már kiblokkolt vagy be sem jött)
            try:
                ok = await send_personal(db, emp, render(tpl, values))
            except Exception:  # noqa: BLE001 - best-effort
                logger.warning("shift reminder send failed", exc_info=True)
                ok = False
            if not ok:
                continue  # nincs Telegram-beállítás: a következő körben újra próbálja az ablakon belül
            await record_audit(
                db, actor=None, action=AUDIT_ACTION, entity_type="shift", entity_id=str(s.id),
                detail={"kind": kind, "employee": f"{emp.last_name} {emp.first_name}", "at": at.strftime("%Y-%m-%d %H:%M")},
            )
            already.add((str(s.id), kind))
            sent += 1
    return sent
