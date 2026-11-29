"""Telemetria → Autók (197. kör): iTrack-járművek, élő pozíció, utak, napi/havi
összesítő, útnyilvántartás-export, jelenlét-egyezés, beállítások."""

from __future__ import annotations

import csv
import io
import uuid
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db, record_audit, require_perm, require_role
from app.models import Employee, FleetDay, FleetRoute, FleetSample, FleetVehicle, TimeEntry, User
from app.services.wfm import itrack

router = APIRouter()
_BUDAPEST = ZoneInfo("Europe/Budapest")


# ── beállítások (admin) ──

class FleetSettingsBody(BaseModel):
    enabled: bool = False
    username: str | None = Field(default=None, max_length=128)
    password: str | None = Field(default=None, max_length=256)  # csak írás; üres = marad
    poll_minutes: int = Field(default=5, ge=1, le=60)
    offhours_alert: bool = False
    work_start: time | None = None
    work_end: time | None = None
    speed_alert: bool = False
    speed_limit: int | None = Field(default=None, ge=30, le=250)


def _settings_out(row) -> dict:
    return {
        "enabled": bool(row.enabled), "username": row.username, "has_password": row.password_encrypted is not None,
        "poll_minutes": int(row.poll_minutes or 5), "offhours_alert": bool(row.offhours_alert),
        "work_start": row.work_start.strftime("%H:%M") if row.work_start else None,
        "work_end": row.work_end.strftime("%H:%M") if row.work_end else None,
        "last_sync_at": row.last_sync_at.isoformat() if row.last_sync_at else None,
        "last_daily_sync": row.last_daily_sync.isoformat() if row.last_daily_sync else None,
        "last_error": row.last_error,
        "speed_alert": bool(row.speed_alert), "speed_limit": row.speed_limit,
    }


@router.get("/settings")
async def get_settings(db: AsyncSession = Depends(get_db), _: User = Depends(require_role("admin"))):
    row = await itrack.get_settings_row(db)
    out = _settings_out(row)
    await db.commit()
    return out


@router.put("/settings")
async def put_settings(body: FleetSettingsBody, request: Request, db: AsyncSession = Depends(get_db), actor: User = Depends(require_role("admin"))):
    from app.core.crypto import encrypt_pii

    row = await itrack.get_settings_row(db)
    row.enabled = body.enabled
    row.username = (body.username or "").strip() or None
    if body.password:
        row.password_encrypted = encrypt_pii(body.password)
    row.poll_minutes = body.poll_minutes
    row.offhours_alert = body.offhours_alert
    row.work_start = body.work_start
    row.work_end = body.work_end
    row.speed_alert = body.speed_alert
    row.speed_limit = body.speed_limit
    await record_audit(
        db, actor=actor, action="fleet.settings", entity_type="settings", entity_id="fleet",
        detail={"enabled": body.enabled, "username": row.username, "password_changed": bool(body.password), "poll_minutes": body.poll_minutes, "offhours_alert": body.offhours_alert},
        request=request,
    )
    out = _settings_out(row)
    await db.commit()
    return out


@router.post("/test")
async def test_connection(db: AsyncSession = Depends(get_db), _: User = Depends(require_role("admin"))):
    cfg = await itrack.load_config(db)
    if not cfg.username or not cfg.password:
        raise HTTPException(status_code=422, detail={"code": "fleet.not_configured"})
    try:
        targets = await itrack.ITrackClient(cfg.username, cfg.password).targets()
    except itrack.ITrackError as exc:
        raise HTTPException(status_code=502, detail={"code": "fleet.auth_failed" if exc.status in (401, 403) else "fleet.test_failed", "status": exc.status})
    except Exception:  # noqa: BLE001
        raise HTTPException(status_code=502, detail={"code": "fleet.test_failed"})
    return {"ok": True, "targets": len(targets), "names": [str(t.get("name") or "") for t in targets[:20]]}


@router.post("/sync")
async def sync_now(request: Request, days_back: int = Query(default=1, ge=0, le=7), db: AsyncSession = Depends(get_db), actor: User = Depends(require_perm("fleet"))):
    result = await itrack.sync_all(db, days_back=days_back)
    await record_audit(db, actor=actor, action="fleet.sync", entity_type="fleet", entity_id="sync", detail=result, request=request)
    await db.commit()
    if result.get("skipped"):
        raise HTTPException(status_code=422, detail={"code": "fleet.not_configured"})
    return result


# ── járművek ──

def _vehicle_out(v, emp_name: str | None, today_day) -> dict:
    return {
        "id": str(v.id), "itrack_id": v.itrack_id, "name": v.name, "description": v.description, "plate": v.plate,
        "employee_id": str(v.employee_id) if v.employee_id else None, "employee_name": emp_name, "active": v.active, "note": v.note,
        "status": itrack.vehicle_status(v),
        "last_time": v.last_time.isoformat() if v.last_time else None, "last_lat": v.last_lat, "last_lng": v.last_lng,
        "last_speed": v.last_speed, "last_engine_on": v.last_engine_on, "last_valid": v.last_valid,
        "last_moved_at": v.last_moved_at.isoformat() if v.last_moved_at else None,
        "today_km": (round(today_day.to_km - today_day.from_km, 1) if today_day and today_day.from_km is not None and today_day.to_km is not None else (today_day.route_km if today_day else None)),
        "today_trips": today_day.trips if today_day else 0,
        "channels": v.channels or [],
    }


async def _emp_names(db: AsyncSession, ids: set) -> dict:
    if not ids:
        return {}
    rows = (await db.execute(select(Employee.id, Employee.last_name, Employee.first_name).where(Employee.id.in_(ids)))).all()
    return {i: f"{ln} {fn}" for i, ln, fn in rows}


@router.get("/vehicles")
async def list_vehicles(include_inactive: bool = False, db: AsyncSession = Depends(get_db), _: User = Depends(require_perm("fleet"))):
    q = select(FleetVehicle).order_by(FleetVehicle.name)
    if not include_inactive:
        q = q.where(FleetVehicle.active.is_(True))
    vehicles = (await db.execute(q)).scalars().all()
    names = await _emp_names(db, {v.employee_id for v in vehicles if v.employee_id})
    today = datetime.now(UTC).astimezone(_BUDAPEST).date()
    days = {d.vehicle_id: d for d in (await db.execute(select(FleetDay).where(FleetDay.day == today))).scalars().all()}
    row = await itrack.get_settings_row(db)
    # 198. kör: mai max sebesség a mintákból
    from sqlalchemy import func as _f

    frm, to = itrack.day_bounds(today)
    maxes = {vid: mx for vid, mx in (await db.execute(select(FleetSample.vehicle_id, _f.max(FleetSample.speed)).where(FleetSample.at >= frm, FleetSample.at < to).group_by(FleetSample.vehicle_id))).all()}
    out = {"vehicles": [dict(_vehicle_out(v, names.get(v.employee_id), days.get(v.id)), today_max_speed=maxes.get(v.id)) for v in vehicles], "last_sync_at": row.last_sync_at.isoformat() if row.last_sync_at else None, "last_error": row.last_error, "enabled": bool(row.enabled)}
    await db.commit()
    return out


class VehiclePatch(BaseModel):
    model_config = {"extra": "forbid"}
    plate: str | None = Field(default=None, max_length=32)
    employee_id: str | None = None
    note: str | None = Field(default=None, max_length=256)
    active: bool | None = None


async def _vehicle(db: AsyncSession, vehicle_id: str) -> FleetVehicle:
    try:
        vid = uuid.UUID(vehicle_id)
    except ValueError:
        raise HTTPException(status_code=404, detail={"code": "fleet.not_found"})
    v = (await db.execute(select(FleetVehicle).where(FleetVehicle.id == vid))).scalar_one_or_none()
    if v is None:
        raise HTTPException(status_code=404, detail={"code": "fleet.not_found"})
    return v


@router.patch("/vehicles/{vehicle_id}")
async def patch_vehicle(vehicle_id: str, body: VehiclePatch, request: Request, db: AsyncSession = Depends(get_db), actor: User = Depends(require_perm("fleet"))):
    v = await _vehicle(db, vehicle_id)
    data = body.model_dump(exclude_unset=True)
    if "employee_id" in data:
        if data["employee_id"]:
            try:
                eid = uuid.UUID(data["employee_id"])
            except ValueError:
                raise HTTPException(status_code=422, detail={"code": "fleet.bad_employee"})
            if (await db.execute(select(Employee.id).where(Employee.id == eid))).first() is None:
                raise HTTPException(status_code=422, detail={"code": "fleet.bad_employee"})
            v.employee_id = eid
        else:
            v.employee_id = None
    if "plate" in data:
        v.plate = (data["plate"] or "").strip().upper() or None
    if "note" in data:
        v.note = (data["note"] or "").strip() or None
    if "active" in data and data["active"] is not None:
        v.active = bool(data["active"])
    await record_audit(db, actor=actor, action="fleet.vehicle_update", entity_type="fleet_vehicle", entity_id=str(v.id), detail={"fields": sorted(data), "name": v.name}, request=request)
    names = await _emp_names(db, {v.employee_id} if v.employee_id else set())
    out = _vehicle_out(v, names.get(v.employee_id), None)
    await db.commit()
    return out


# ── napok, utak, nyomvonal ──

def _route_out(r: FleetRoute) -> dict:
    return {
        "id": str(r.id), "day": r.day.isoformat(), "start_at": r.start_at.isoformat(), "end_at": r.end_at.isoformat() if r.end_at else None,
        "start_place": r.start_place, "stop_place": r.stop_place, "start_lat": r.start_lat, "start_lng": r.start_lng,
        "stop_lat": r.stop_lat, "stop_lng": r.stop_lng, "distance_km": r.distance_km, "duration_s": r.duration_s,
        "private": r.private, "driver_name": r.driver_name,
    }


def _day_out(d: FleetDay | None, day: date, routes: list[FleetRoute]) -> dict:
    km = None
    if d is not None and d.from_km is not None and d.to_km is not None:
        km = round(d.to_km - d.from_km, 1)
    return {
        "day": day.isoformat(), "from_km": d.from_km if d else None, "to_km": d.to_km if d else None, "km": km,
        "route_km": d.route_km if d else round(sum(r.distance_km for r in routes), 1),
        "private_km": d.private_km if d else None, "corporate_km": d.corporate_km if d else None,
        "toll_gross": d.toll_gross if d else None, "toll_net": d.toll_net if d else None,
        "trips": d.trips if d else len(routes), "synced_at": d.synced_at.isoformat() if d and d.synced_at else None,
        "routes": [_route_out(r) for r in routes],
    }


@router.get("/vehicles/{vehicle_id}/days")
async def vehicle_days(vehicle_id: str, date_from: date = Query(...), date_to: date = Query(...), refresh: bool = False, db: AsyncSession = Depends(get_db), _: User = Depends(require_perm("fleet"))):
    """Napi bontás utakkal. Hiányzó nap vagy a mai nap (és refresh) esetén élő lekérés az iTrack-ből."""
    if date_to < date_from or (date_to - date_from).days > 31:
        raise HTTPException(status_code=422, detail={"code": "fleet.bad_range"})
    v = await _vehicle(db, vehicle_id)
    today = datetime.now(UTC).astimezone(_BUDAPEST).date()
    have = {d.day: d for d in (await db.execute(select(FleetDay).where(FleetDay.vehicle_id == v.id, FleetDay.day >= date_from, FleetDay.day <= date_to))).scalars().all()}
    client = await itrack.get_client(db)
    if client is not None:
        day = date_from
        while day <= date_to:
            if day <= today and (day not in have or (refresh and day >= today - timedelta(days=1))):
                try:
                    have[day] = await itrack.sync_day(db, client, v, day)
                except Exception:  # noqa: BLE001 - a gyorsítótár marad
                    pass
            day += timedelta(days=1)
    routes = (await db.execute(select(FleetRoute).where(FleetRoute.vehicle_id == v.id, FleetRoute.day >= date_from, FleetRoute.day <= date_to).order_by(FleetRoute.start_at))).scalars().all()
    by_day: dict[date, list[FleetRoute]] = {}
    for r in routes:
        by_day.setdefault(r.day, []).append(r)
    days = []
    day = date_from
    while day <= date_to:
        days.append(_day_out(have.get(day), day, by_day.get(day, [])))
        day += timedelta(days=1)
    await db.commit()
    total_km = round(sum((d["km"] if d["km"] is not None else d["route_km"]) for d in days), 1)
    return {"vehicle": {"id": str(v.id), "name": v.name, "plate": v.plate}, "days": days, "total_km": total_km,
            "total_private_km": round(sum(d["private_km"] or 0 for d in days), 1), "total_corporate_km": round(sum(d["corporate_km"] or 0 for d in days), 1),
            "total_toll_gross": round(sum(d["toll_gross"] or 0 for d in days)), "total_trips": sum(d["trips"] for d in days)}


@router.get("/vehicles/{vehicle_id}/track")
async def vehicle_track(vehicle_id: str, day: date = Query(...), db: AsyncSession = Depends(get_db), _: User = Depends(require_perm("fleet"))):
    """Nyomvonal egy napra (élő az iTrack-ből); ha nem elérhető, az utak kezdő/végpontjai."""
    v = await _vehicle(db, vehicle_id)
    client = await itrack.get_client(db)
    points: list[list] = []
    source = "cache"
    if client is not None:
        frm, to = itrack.day_bounds(day)
        try:
            for seq in await client.positions_interval(v.itrack_id, frm, to):
                times, lats, lngs = seq.get("time") or [], seq.get("latitude") or [], seq.get("longitude") or []
                for t, la, lo in zip(times, lats, lngs):
                    if la is not None and lo is not None:
                        points.append([float(la), float(lo), t])
            source = "live"
        except Exception:  # noqa: BLE001
            source = "cache"
    if not points:
        routes = (await db.execute(select(FleetRoute).where(FleetRoute.vehicle_id == v.id, FleetRoute.day == day).order_by(FleetRoute.start_at))).scalars().all()
        for r in routes:
            if r.start_lat is not None and r.start_lng is not None:
                points.append([r.start_lat, r.start_lng, r.start_at.isoformat()])
            if r.stop_lat is not None and r.stop_lng is not None and r.end_at:
                points.append([r.stop_lat, r.stop_lng, r.end_at.isoformat()])
    return {"vehicle_id": str(v.id), "day": day.isoformat(), "source": source, "points": points}


@router.get("/vehicles/{vehicle_id}/attendance")
async def vehicle_attendance(vehicle_id: str, day: date = Query(...), db: AsyncSession = Depends(get_db), _: User = Depends(require_perm("fleet"))):
    """Jelenlét-egyezés: a járműhöz rendelt dolgozó aznapi blokkolásai, és hogy a
    blokkolás helye milyen messze volt az autó akkori pozíciójától."""
    from app.services.wfm.clock_geo import haversine_m

    v = await _vehicle(db, vehicle_id)
    if not v.employee_id:
        return {"employee": None, "events": []}
    emp = (await db.execute(select(Employee).where(Employee.id == v.employee_id))).scalar_one_or_none()
    frm, to = itrack.day_bounds(day)
    entries = (await db.execute(select(TimeEntry).where(TimeEntry.employee_id == v.employee_id, TimeEntry.clock_in >= frm - timedelta(hours=12), TimeEntry.clock_in < to))).scalars().all()
    track = (await vehicle_track(vehicle_id, day, db, _))["points"]
    parsed = []
    for la, lo, t in track:
        dt = itrack._parse_dt(t)
        if dt:
            parsed.append((dt, la, lo))
    events = []
    for e in entries:
        for kind, at, geo in (("in", e.clock_in, e.in_geo), ("out", e.clock_out, e.out_geo)):
            if at is None:
                continue
            at = at if at.tzinfo else at.replace(tzinfo=UTC)
            if not (frm <= at < to):
                continue
            nearest = min(parsed, key=lambda p: abs((p[0] - at).total_seconds()), default=None)
            dist = None
            veh_pos = None
            if nearest and abs((nearest[0] - at).total_seconds()) <= 15 * 60:
                veh_pos = {"lat": nearest[1], "lng": nearest[2], "time": nearest[0].isoformat()}
                if geo and geo.get("lat") is not None:
                    dist = round(haversine_m(float(geo["lat"]), float(geo["lng"]), nearest[1], nearest[2]))
            events.append({"kind": kind, "at": at.isoformat(), "clock_geo": geo, "vehicle": veh_pos, "distance_m": dist})
    events.sort(key=lambda x: x["at"])
    return {"employee": {"id": str(emp.id), "name": f"{emp.last_name} {emp.first_name}"} if emp else None, "events": events}


# ── 198. kör: sebesség-napló, mérőcsatornák, ajtók, határátlépések ──

@router.get("/vehicles/{vehicle_id}/speed")
async def vehicle_speed(vehicle_id: str, day: date = Query(...), db: AsyncSession = Depends(get_db), _: User = Depends(require_perm("fleet"))):
    """Sebesség-minták egy napra (a lekérdezési gyakoriság szerinti sűrűséggel) + statisztika."""
    v = await _vehicle(db, vehicle_id)
    frm, to = itrack.day_bounds(day)
    rows = (await db.execute(select(FleetSample).where(FleetSample.vehicle_id == v.id, FleetSample.at >= frm, FleetSample.at < to).order_by(FleetSample.at))).scalars().all()
    cfg = await itrack.load_config(db)
    limit = cfg.speed_limit
    samples = [{"at": (s.at if s.at.tzinfo else s.at.replace(tzinfo=UTC)).isoformat(), "speed": s.speed, "lat": s.lat, "lng": s.lng, "engine_on": s.engine_on} for s in rows]
    moving = [s.speed for s in rows if s.speed > itrack.MOVING_SPEED]
    over = [s for s in rows if limit and s.speed > limit]
    # túllépés-percek: a minták közti átlagos intervallum alapján becsülve
    interval_min = None
    if len(rows) > 1:
        span = (rows[-1].at - rows[0].at).total_seconds() / 60
        interval_min = round(span / (len(rows) - 1), 1) if span > 0 else None
    return {
        "vehicle_id": str(v.id), "day": day.isoformat(), "limit": limit, "samples": samples,
        "stats": {"count": len(rows), "max": max((s.speed for s in rows), default=None), "avg_moving": round(sum(moving) / len(moving)) if moving else None,
                  "moving_samples": len(moving), "over_count": len(over), "over_minutes": round(len(over) * interval_min) if (over and interval_min) else (0 if limit else None),
                  "interval_min": interval_min, "first": samples[0]["at"] if samples else None, "last": samples[-1]["at"] if samples else None},
    }


@router.get("/vehicles/{vehicle_id}/channels")
async def vehicle_channels(vehicle_id: str, refresh: bool = False, db: AsyncSession = Depends(get_db), _: User = Depends(require_perm("fleet"))):
    """A jármű mérőcsatornái (eszközfüggő) — gyorsítótárból, vagy élő felfedezéssel."""
    v = await _vehicle(db, vehicle_id)
    if v.channels and not refresh:
        return {"vehicle_id": str(v.id), "channels": v.channels, "source": "cache"}
    client = await itrack.get_client(db)
    if client is None:
        return {"vehicle_id": str(v.id), "channels": v.channels or [], "source": "cache"}
    try:
        chans = await itrack.discover_channels(db, client, v)
    except itrack.ITrackError as exc:
        raise HTTPException(status_code=502, detail={"code": "fleet.channels_failed", "status": exc.status})
    await db.commit()
    return {"vehicle_id": str(v.id), "channels": chans, "source": "live"}


@router.get("/vehicles/{vehicle_id}/channels/{channel}/values")
async def vehicle_channel_values(vehicle_id: str, channel: int, day: date = Query(...), db: AsyncSession = Depends(get_db), _: User = Depends(require_perm("fleet"))):
    """Egy mérőcsatorna értékei egy napra (élő az iTrack-ből)."""
    v = await _vehicle(db, vehicle_id)
    client = await itrack.get_client(db)
    if client is None:
        raise HTTPException(status_code=422, detail={"code": "fleet.not_configured"})
    frm, to = itrack.day_bounds(day)
    try:
        raw = itrack._as_list(await client.measure_values(v.itrack_id, channel, frm, to))
    except itrack.ITrackError as exc:
        raise HTTPException(status_code=502, detail={"code": "fleet.channels_failed", "status": exc.status})
    values = []
    for x in raw:
        if not isinstance(x, dict):
            continue
        t = itrack._parse_dt(x.get("time"))
        val = x.get("value")
        if t is None or val is None:
            continue
        try:
            values.append({"at": t.isoformat(), "value": float(val)})
        except (TypeError, ValueError):
            continue
    nums = [x["value"] for x in values]
    meta = next((c for c in (v.channels or []) if int(c.get("channel", -1)) == channel), None)
    return {"vehicle_id": str(v.id), "channel": channel, "name": meta["name"] if meta else f"#{channel}", "type": meta.get("type") if meta else None,
            "day": day.isoformat(), "values": values,
            "stats": {"count": len(nums), "min": min(nums) if nums else None, "max": max(nums) if nums else None, "last": nums[-1] if nums else None, "first": nums[0] if nums else None}}


@router.get("/vehicles/{vehicle_id}/extras")
async def vehicle_extras(vehicle_id: str, day: date = Query(...), db: AsyncSession = Depends(get_db), _: User = Depends(require_perm("fleet"))):
    """Ajtó-állapotok és határátlépések egy napra (élő; ha az előfizetés nem adja, üres)."""
    v = await _vehicle(db, vehicle_id)
    client = await itrack.get_client(db)
    out = {"vehicle_id": str(v.id), "day": day.isoformat(), "borders": [], "doors": [], "doors_raw": None, "errors": []}
    if client is None:
        return out
    frm, to = itrack.day_bounds(day)
    try:
        for b in itrack._as_list(await client.border_crossings(v.itrack_id, frm, to)):
            if isinstance(b, dict):
                t = itrack._parse_dt(b.get("time"))
                out["borders"].append({"at": t.isoformat() if t else None, "from": b.get("fromCountryCode"), "to": b.get("toCountryCode")})
    except Exception as exc:  # noqa: BLE001
        out["errors"].append(f"borders: {str(exc)[:80]}")
    try:
        raw = await client.door_states(v.itrack_id, frm, to)
        out["doors_raw"] = raw if isinstance(raw, (dict, list)) else None
        for d in itrack._as_list(raw):
            if isinstance(d, dict):
                t = itrack._parse_dt(d.get("time") or d.get("validUntilTime"))
                out["doors"].append({"at": t.isoformat() if t else None, "type": d.get("type"), "value": d.get("value", d.get("state"))})
    except Exception as exc:  # noqa: BLE001
        out["errors"].append(f"doors: {str(exc)[:80]}")
    return out


# ── havi összesítő + útnyilvántartás export ──

def _month_bounds(month: str) -> tuple[date, date]:
    try:
        y, m = (int(x) for x in month.split("-"))
        first = date(y, m, 1)
    except (ValueError, TypeError):
        raise HTTPException(status_code=422, detail={"code": "fleet.bad_month"})
    last = (date(y + 1, 1, 1) if m == 12 else date(y, m + 1, 1)) - timedelta(days=1)
    return first, last


@router.get("/summary")
async def summary(month: str = Query(...), db: AsyncSession = Depends(get_db), _: User = Depends(require_perm("fleet"))):
    first, last = _month_bounds(month)
    vehicles = (await db.execute(select(FleetVehicle).order_by(FleetVehicle.name))).scalars().all()
    names = await _emp_names(db, {v.employee_id for v in vehicles if v.employee_id})
    days = (await db.execute(select(FleetDay).where(FleetDay.day >= first, FleetDay.day <= last))).scalars().all()
    agg: dict = {}
    for d in days:
        a = agg.setdefault(d.vehicle_id, {"km": 0.0, "route_km": 0.0, "private_km": 0.0, "corporate_km": 0.0, "toll_gross": 0.0, "toll_net": 0.0, "trips": 0, "days": 0, "first_km": None, "last_km": None})
        if d.from_km is not None and d.to_km is not None:
            a["km"] += max(d.to_km - d.from_km, 0)
            a["first_km"] = d.from_km if a["first_km"] is None else min(a["first_km"], d.from_km)
            a["last_km"] = d.to_km if a["last_km"] is None else max(a["last_km"], d.to_km)
        a["route_km"] += d.route_km or 0
        a["private_km"] += d.private_km or 0
        a["corporate_km"] += d.corporate_km or 0
        a["toll_gross"] += d.toll_gross or 0
        a["toll_net"] += d.toll_net or 0
        a["trips"] += d.trips or 0
        a["days"] += 1 if (d.trips or 0) > 0 else 0
    rows = []
    for v in vehicles:
        a = agg.get(v.id)
        if a is None and not v.active:
            continue
        a = a or {"km": 0.0, "route_km": 0.0, "private_km": 0.0, "corporate_km": 0.0, "toll_gross": 0.0, "toll_net": 0.0, "trips": 0, "days": 0, "first_km": None, "last_km": None}
        rows.append({"id": str(v.id), "name": v.name, "plate": v.plate, "employee_name": names.get(v.employee_id), "active": v.active,
                     "km": round(a["km"] or a["route_km"], 1), "route_km": round(a["route_km"], 1), "private_km": round(a["private_km"], 1), "corporate_km": round(a["corporate_km"], 1),
                     "private_pct": (round(100 * a["private_km"] / (a["private_km"] + a["corporate_km"])) if (a["private_km"] + a["corporate_km"]) > 0 else None),
                     "toll_gross": round(a["toll_gross"]), "toll_net": round(a["toll_net"]), "trips": a["trips"], "days": a["days"], "first_km": a["first_km"], "last_km": a["last_km"]})
    total = {k: round(sum(r[k] for r in rows), 1) for k in ("km", "private_km", "corporate_km")}
    total["toll_gross"] = round(sum(r["toll_gross"] for r in rows))
    total["trips"] = sum(r["trips"] for r in rows)
    return {"month": month, "vehicles": rows, "total": total}


@router.get("/export.csv")
async def export_csv(month: str = Query(...), vehicle_id: str | None = None, request: Request = None, db: AsyncSession = Depends(get_db), actor: User = Depends(require_perm("fleet"))):
    """Útnyilvántartás (könyvelő): járművenként, utanként egy sor; UTF-8 BOM, pontosvessző."""
    first, last = _month_bounds(month)
    q = select(FleetRoute, FleetVehicle).join(FleetVehicle, FleetVehicle.id == FleetRoute.vehicle_id).where(FleetRoute.day >= first, FleetRoute.day <= last)
    if vehicle_id:
        q = q.where(FleetVehicle.id == (await _vehicle(db, vehicle_id)).id)
    rows = (await db.execute(q.order_by(FleetVehicle.name, FleetRoute.start_at))).all()
    days = {(d.vehicle_id, d.day): d for d in (await db.execute(select(FleetDay).where(FleetDay.day >= first, FleetDay.day <= last))).scalars().all()}
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";", lineterminator="\r\n")
    w.writerow(["Jármű", "Rendszám", "Nap", "Indulás", "Érkezés", "Honnan", "Hová", "Km", "Időtartam (perc)", "Jelleg", "Sofőr", "Km-óra nap elején", "Km-óra nap végén", "Útdíj bruttó (Ft)"])
    for r, v in rows:
        d = days.get((v.id, r.day))
        w.writerow([
            v.name, v.plate or "", r.day.isoformat(), r.start_at.astimezone(_BUDAPEST).strftime("%H:%M"), r.end_at.astimezone(_BUDAPEST).strftime("%H:%M") if r.end_at else "",
            r.start_place or "", r.stop_place or "", f"{r.distance_km:.1f}".replace(".", ","), round(r.duration_s / 60), "magán" if r.private else "céges", r.driver_name or "",
            (f"{d.from_km:.0f}" if d and d.from_km is not None else ""), (f"{d.to_km:.0f}" if d and d.to_km is not None else ""), (f"{d.toll_gross:.0f}" if d and d.toll_gross else ""),
        ])
    await record_audit(db, actor=actor, action="fleet.export", entity_type="fleet", entity_id=month, detail={"rows": len(rows), "vehicle_id": vehicle_id}, request=request)
    await db.commit()
    data = ("\ufeff" + buf.getvalue()).encode("utf-8")
    return Response(content=data, media_type="text/csv; charset=utf-8", headers={"Content-Disposition": f'attachment; filename="utnyilvantartas_{month}.csv"'})
