"""Naptár-események a feladatokon túl (199. kör, hibajegy 70776daf): nyitott
szervizjegyek (hibabejelentés / karbantartás), partner-rendelések (QR), és a
szerződés ciklusa szerint esedékes elszámolás-/látogatás napok."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func as sa_func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db, require_perm
from app.models import Partner, ProductOrder, ServiceTicket, Settlement, User

router = APIRouter()
_BUDAPEST = ZoneInfo("Europe/Budapest")


def _local_date(dt: datetime | None) -> date | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(_BUDAPEST).date()


def _tue_thu(d: date) -> date:
    """A javasolt napot a kedd–csütörtök ablakba igazítja (mint az útvonal-tervezőnél)."""
    shift = {0: 1, 4: -1, 5: -2, 6: 2}.get(d.weekday(), 0)
    return d + timedelta(days=shift)


def settlement_due_dates(last: date, interval_weeks: int, date_from: date, date_to: date) -> list[date]:
    """Az utolsó elszámolástól ciklusonként ismétlődő esedékes napok a tartományban."""
    out: list[date] = []
    step = timedelta(days=max(1, int(interval_weeks)) * 7)
    d = last + step
    guard = 0
    while d <= date_to and guard < 60:
        adj = _tue_thu(d)
        if date_from <= adj <= date_to:
            out.append(adj)
        d += step
        guard += 1
    return out


@router.get("/events")
async def calendar_events(
    date_from: date = Query(...), date_to: date = Query(...),
    db: AsyncSession = Depends(get_db), _: User = Depends(require_perm("tasks")),
):
    if date_to < date_from or (date_to - date_from).days > 62:
        raise HTTPException(status_code=422, detail={"code": "calendar.bad_range"})
    events: list[dict] = []

    # Nyitott szervizjegyek: hibabejelentés / karbantartás — az SLA-határidő napján,
    # annak híján a bejelentés napján
    tickets = (
        await db.execute(
            select(ServiceTicket, Partner.name).outerjoin(Partner, Partner.id == ServiceTicket.partner_id)
            .where(ServiceTicket.status.in_(("open", "in_progress")))
        )
    ).all()
    for t, pname in tickets:
        day = _local_date(t.sla_resolve_due) or _local_date(t.created_at)
        if day is None or not (date_from <= day <= date_to):
            continue
        maint = t.kind == "maintenance"
        events.append({
            "id": f"ticket:{t.id}", "kind": "maintenance" if maint else "ticket", "date": day.isoformat(),
            "title": t.title, "subtitle": pname, "status": t.status, "priority": t.priority,
            "href": f"/szerviz?ticket={t.id}",
        })

    # Partner-rendelések (QR): a rendelés napján, amíg nyitott
    orders = (
        await db.execute(
            select(ProductOrder, Partner.name).outerjoin(Partner, Partner.id == ProductOrder.partner_id)
            .where(ProductOrder.status == "open")
        )
    ).all()
    for o, pname in orders:
        day = _local_date(o.created_at)
        if day is None or not (date_from <= day <= date_to):
            continue
        items = o.items if isinstance(o.items, list) else []
        summary = ", ".join(f"{i.get('quantity', '')} {i.get('unit', '')} {i.get('name', '')}".strip() for i in items[:3] if isinstance(i, dict))
        events.append({
            "id": f"order:{o.id}", "kind": "order", "date": day.isoformat(),
            "title": f"{o.order_no} — {pname or o.partner_label or ''}".strip(" —"), "subtitle": summary or None, "status": "open",
            "href": f"/elszamolas?partner={o.partner_id}" if o.partner_id else "/elszamolas",
        })

    # Esedékes elszámolás / látogatás: az utolsó elszámolás + a szerződés ciklusa,
    # ismétlődve a tartományban (telefonos elszámolásnál a látogatási ciklus, ha van)
    last_rows = (
        await db.execute(
            select(Settlement.partner_id, sa_func.max(Settlement.created_at)).group_by(Settlement.partner_id)
        )
    ).all()
    last_at = {pid: dt for pid, dt in last_rows if dt is not None}
    if last_at:
        partners = (
            await db.execute(select(Partner).where(Partner.id.in_(list(last_at)), Partner.is_active.is_(True)))
        ).scalars().all()
        for p in partners:
            weeks = p.contract_settlement_weeks or 4
            if getattr(p, "contract_phone_settlement", False):
                if not p.contract_visit_weeks:
                    continue
                weeks = p.contract_visit_weeks
            last = _local_date(last_at[p.id])
            if last is None or (date.today() - last).days > 400:
                continue
            for d in settlement_due_dates(last, weeks, date_from, date_to):
                events.append({
                    "id": f"settlement:{p.id}:{d.isoformat()}", "kind": "settlement_due", "date": d.isoformat(),
                    "title": p.name, "subtitle": f"{weeks} hét", "status": "due",
                    "href": f"/elszamolas?partner={p.id}",
                })

    events.sort(key=lambda e: (e["date"], e["kind"], e["title"]))
    return {"events": events, "date_from": date_from.isoformat(), "date_to": date_to.isoformat()}
