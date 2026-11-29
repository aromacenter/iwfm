"""iTrack (iData Kft.) flottakövetés integráció — Telemetria → Autók (197. kör).

REST: https://api.itrack.hu/rest/api/public/v1 — HTTP Basic (felhasználónév +
jelszó, a beállításokban titkosítva). Csak olvasunk: járművek (target), utolsó
pozíció, nyomvonal, utak, km-óra, magán/céges km, útdíj, sofőrök. A szinkron
best-effort: hiba esetén a last_error mezőbe kerül, a fő folyamatot nem akasztja.

Jogi: a céges autó helyadata is személyes adat (a sofőré) — előzetes írásos
tájékoztató (Mt. 11/A §), a magán-utak (privateRoute) elkülönítve.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)

_BUDAPEST = ZoneInfo("Europe/Budapest")
DEFAULT_BASE = "https://api.itrack.hu/rest/api/public/v1"
MOVING_SPEED = 3  # km/h fölött „mozog”
STALE_MINUTES = 15  # ennél régebbi utolsó jel: „nincs friss adat”
OFFLINE_HOURS = 24
DEFAULT_WORK_START = time(6, 0)
DEFAULT_WORK_END = time(20, 0)
OFFHOURS_AUDIT = "fleet.offhours_move"
SPEEDING_AUDIT = "fleet.speeding"
SPEEDING_COOLDOWN_MIN = 60  # járművenként legfeljebb óránként egy riasztás
SAMPLE_RETENTION_DAYS = 90


class ITrackError(Exception):
    def __init__(self, status: int, text: str = ""):
        super().__init__(f"iTrack HTTP {status}: {text[:120]}")
        self.status = status


def base_url() -> str:
    return os.environ.get("WFM_ITRACK_URL", DEFAULT_BASE).rstrip("/")


def iso(dt: datetime) -> str:
    """ISO-8601 időbélyeg másodpercre, időzónával (az API date-time-ot vár)."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.isoformat(timespec="seconds")


def day_bounds(day: date) -> tuple[datetime, datetime]:
    """A budapesti nap [00:00, 24:00) UTC-ben."""
    start = datetime.combine(day, time.min, tzinfo=_BUDAPEST)
    return start.astimezone(UTC), (start + timedelta(days=1)).astimezone(UTC)


def _parse_dt(value) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def _place(p: dict | None, decoded: str | None = None) -> str | None:
    if decoded:
        return decoded[:256]
    if not isinstance(p, dict):
        return None
    parts = [p.get("zip"), p.get("city"), p.get("place"), p.get("number")]
    txt = " ".join(str(x) for x in parts if x)
    gois = p.get("gois") or []
    if gois and isinstance(gois, list) and isinstance(gois[0], dict) and gois[0].get("goiName"):
        txt = f"{gois[0]['goiName']} · {txt}" if txt else str(gois[0]["goiName"])
    elif p.get("goiName"):
        txt = f"{p['goiName']} · {txt}" if txt else str(p["goiName"])
    return txt[:256] or None


class ITrackClient:
    def __init__(self, username: str, password: str, base: str | None = None):
        self._auth = (username, password)
        self._base = base or base_url()

    async def get(self, path: str, params: dict | None = None):
        async with httpx.AsyncClient(timeout=25.0, auth=self._auth, headers={"Accept": "application/json"}) as cx:
            res = await cx.get(f"{self._base}{path}", params=params)
        if res.status_code != 200:
            raise ITrackError(res.status_code, res.text)
        return res.json()

    async def targets(self) -> list[dict]:
        return await self.get("/targets") or []

    async def last_positions(self, target_ids: list[int]) -> list[dict]:
        if not target_ids:
            return []
        return await self.get("/positions/last", {"targetIds": ",".join(str(i) for i in target_ids)}) or []

    async def positions_interval(self, target_id: int, frm: datetime, to: datetime) -> list[dict]:
        return await self.get(f"/positions/{target_id}/interval", {"fromTime": iso(frm), "toTime": iso(to)}) or []

    async def routes(self, target_id: int, frm: datetime, to: datetime) -> list[dict]:
        return await self.get(f"/trip/{target_id}/route/interval", {"fromTime": iso(frm), "toTime": iso(to), "language": "hu"}) or []

    async def odometer(self, target_id: int, frm: datetime, to: datetime) -> dict:
        return await self.get("/odometerReadings", {"targetId": target_id, "fromTime": iso(frm), "toTime": iso(to)}) or {}

    async def private_corporate(self, target_id: int, frm: datetime, to: datetime) -> dict:
        return await self.get(f"/trip/{target_id}/distance/private-corporate/interval", {"fromTime": iso(frm), "toTime": iso(to)}) or {}

    async def toll(self, target_id: int, frm: datetime, to: datetime) -> dict:
        return await self.get(f"/trip/{target_id}/cost/toll/interval", {"fromTime": iso(frm), "toTime": iso(to)}) or {}

    async def persons(self) -> list[dict]:
        return await self.get("/persons") or []

    async def measure_channels(self, target_id: int) -> list[dict]:
        return _as_list(await self.get(f"/measurechannels/{target_id}"))

    async def measure_values(self, target_id: int, channel: int, frm: datetime, to: datetime) -> list[dict]:
        return _as_list(await self.get(f"/measurechannels/{target_id}/{channel}/values", {"fromTime": iso(frm), "toTime": iso(to)}))

    async def door_states(self, target_id: int, frm: datetime, to: datetime):
        return await self.get("/doorstates", {"targetId": target_id, "fromTime": iso(frm), "toTime": iso(to)})

    async def border_crossings(self, target_id: int, frm: datetime, to: datetime) -> list[dict]:
        return _as_list(await self.get(f"/trip/{target_id}/legal/bordercrossings/interval", {"fromTime": iso(frm), "toTime": iso(to)}))


def _as_list(data) -> list:
    """Az iTrack hol listát, hol {…, values:[…]} burkolót ad — mindkettőből lista."""
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for v in data.values():
            if isinstance(v, list):
                return v
    return []


@dataclass
class FleetConfig:
    enabled: bool = False
    username: str | None = None
    password: str | None = None
    poll_minutes: int = 5
    offhours_alert: bool = False
    speed_alert: bool = False
    speed_limit: int | None = None
    work_start: time = DEFAULT_WORK_START
    work_end: time = DEFAULT_WORK_END


async def get_settings_row(db: AsyncSession):
    from app.models import FleetSettings

    row = (await db.execute(select(FleetSettings).where(FleetSettings.id == 1))).scalar_one_or_none()
    if row is None:
        row = FleetSettings(id=1)
        db.add(row)
        await db.flush()
    return row


async def load_config(db: AsyncSession) -> FleetConfig:
    from app.core.crypto import decrypt_pii

    row = await get_settings_row(db)
    return FleetConfig(
        enabled=bool(row.enabled), username=row.username, password=decrypt_pii(row.password_encrypted),
        poll_minutes=int(row.poll_minutes or 5), offhours_alert=bool(row.offhours_alert),
        speed_alert=bool(row.speed_alert), speed_limit=row.speed_limit,
        work_start=row.work_start or DEFAULT_WORK_START, work_end=row.work_end or DEFAULT_WORK_END,
    )


async def get_client(db: AsyncSession) -> ITrackClient | None:
    """Kliens, ha a modul licencelt, be van kapcsolva és van belépés."""
    from app.services.wfm.license import module_enabled

    if not await module_enabled(db, "fleet"):
        return None
    cfg = await load_config(db)
    if not cfg.enabled or not cfg.username or not cfg.password:
        return None
    return ITrackClient(cfg.username, cfg.password)


# ── szinkron ──

async def sync_vehicles(db: AsyncSession, client: ITrackClient) -> int:
    """Járművek felvétele/frissítése az iTrack target-listából; ami eltűnt, inaktív."""
    from app.models import FleetVehicle

    targets = await client.targets()
    existing = {v.itrack_id: v for v in (await db.execute(select(FleetVehicle))).scalars().all()}
    seen: set[int] = set()
    changed = 0
    for t in targets:
        try:
            tid = int(t.get("id"))
        except (TypeError, ValueError):
            continue
        seen.add(tid)
        name = str(t.get("name") or f"#{tid}")[:128]
        desc = (str(t.get("description"))[:256] if t.get("description") else None)
        v = existing.get(tid)
        if v is None:
            v = FleetVehicle(itrack_id=tid, name=name, description=desc, active=True)
            db.add(v)
            changed += 1
        else:
            if v.name != name or v.description != desc or not v.active:
                v.name, v.description, v.active = name, desc, True
                changed += 1
    for tid, v in existing.items():
        if tid not in seen and v.active:
            v.active = False
            changed += 1
    await db.flush()
    return changed


def _in_work_window(cfg: FleetConfig, local: datetime) -> bool:
    if local.weekday() >= 5:
        return False
    t = local.time()
    return cfg.work_start <= t < cfg.work_end


async def sync_positions(db: AsyncSession, client: ITrackClient, cfg: FleetConfig | None = None, *, now: datetime | None = None) -> int:
    """Utolsó pozíció az aktív járművekre; munkaidőn kívüli mozgásnál riasztás (naponta egyszer/jármű)."""
    from app.models import FleetSample, FleetVehicle

    cfg = cfg or await load_config(db)
    now = now or datetime.now(UTC)
    vehicles = (await db.execute(select(FleetVehicle).where(FleetVehicle.active.is_(True)))).scalars().all()
    by_id = {v.itrack_id: v for v in vehicles}
    if not by_id:
        return 0
    positions = await client.last_positions(list(by_id))
    updated = 0
    for p in positions:
        v = by_id.get(int(p.get("targetId", -1)))
        if v is None:
            continue
        t = _parse_dt(p.get("time"))
        lat, lng = p.get("latitude"), p.get("longitude")
        speed = int(p.get("speed") or 0)
        # 198. kör: sebesség-napló — minden ÚJ jelből egy minta (ugyanaz az időbélyeg nem duplázódik)
        prev = v.last_time if v.last_time is None or v.last_time.tzinfo else v.last_time.replace(tzinfo=UTC)
        if t is not None and (prev is None or t != prev):
            db.add(FleetSample(vehicle_id=v.id, at=t, lat=float(lat) if lat is not None else None, lng=float(lng) if lng is not None else None,
                               speed=speed, engine_on=p.get("engineOn") if isinstance(p.get("engineOn"), bool) else None))
            if cfg.speed_alert and cfg.speed_limit and speed > cfg.speed_limit and (now - t) <= timedelta(minutes=STALE_MINUTES):
                await _speeding_alert(db, v, speed, t, cfg.speed_limit, float(lat) if lat is not None else None, float(lng) if lng is not None else None)
        v.last_time = t
        v.last_lat = float(lat) if lat is not None else None
        v.last_lng = float(lng) if lng is not None else None
        v.last_speed = speed
        v.last_engine_on = p.get("engineOn") if isinstance(p.get("engineOn"), bool) else None
        v.last_valid = p.get("valid") if isinstance(p.get("valid"), bool) else None
        if speed > MOVING_SPEED and t is not None:
            v.last_moved_at = t
            if cfg.offhours_alert and (now - t) <= timedelta(minutes=STALE_MINUTES) and not _in_work_window(cfg, t.astimezone(_BUDAPEST)):
                await _offhours_alert(db, v, speed, t)
        updated += 1
    await db.flush()
    return updated


async def _offhours_alert(db: AsyncSession, vehicle, speed: int, at: datetime) -> None:
    """Munkaidőn kívül mozgó jármű: naponta egyszer Telegram-esemény + naplósor."""
    from app.api.deps import record_audit
    from app.models import AuditEvent, Employee

    day = at.astimezone(_BUDAPEST).date().isoformat()
    rows = (
        await db.execute(
            select(AuditEvent.detail).where(AuditEvent.action == OFFHOURS_AUDIT, AuditEvent.entity_id == str(vehicle.id))
        )
    ).all()
    if any((d or {}).get("day") == day for (d,) in rows):
        return
    emp = None
    if vehicle.employee_id:
        emp = (await db.execute(select(Employee).where(Employee.id == vehicle.employee_id))).scalar_one_or_none()
    ctx = {
        "jarmu": vehicle.name, "rendszam": vehicle.plate or "", "dolgozo": f"{emp.last_name} {emp.first_name}" if emp else "—",
        "sebesseg": speed, "idopont": at.astimezone(_BUDAPEST).strftime("%Y-%m-%d %H:%M"),
        "terkep": f"https://www.openstreetmap.org/?mlat={vehicle.last_lat}&mlon={vehicle.last_lng}#map=16/{vehicle.last_lat}/{vehicle.last_lng}",
        "_vehicle_id": str(vehicle.id),
    }
    await record_audit(db, actor=None, action=OFFHOURS_AUDIT, entity_type="fleet_vehicle", entity_id=str(vehicle.id), detail={"day": day, "speed": speed})
    try:
        from app.services.wfm.automation import fire_event
        from app.services.wfm.telegram import notify_event

        fire_event("fleet.offhours_move", ctx)
        await notify_event(db, "fleet.offhours_move", ctx)
    except Exception:  # noqa: BLE001
        logger.warning("fleet offhours alert failed", exc_info=True)


async def _speeding_alert(db: AsyncSession, vehicle, speed: int, at: datetime, limit: int, lat, lng) -> None:
    """Sebesség-túllépés: járművenként legfeljebb óránként egy esemény + naplósor."""
    from app.api.deps import record_audit
    from app.models import AuditEvent, Employee

    last = (
        await db.execute(
            select(AuditEvent.created_at).where(AuditEvent.action == SPEEDING_AUDIT, AuditEvent.entity_id == str(vehicle.id))
            .order_by(AuditEvent.created_at.desc()).limit(1)
        )
    ).scalar_one_or_none()
    if last is not None:
        last = last if last.tzinfo else last.replace(tzinfo=UTC)
        if (at - last) < timedelta(minutes=SPEEDING_COOLDOWN_MIN):
            return
    emp = None
    if vehicle.employee_id:
        emp = (await db.execute(select(Employee).where(Employee.id == vehicle.employee_id))).scalar_one_or_none()
    ctx = {
        "jarmu": vehicle.name, "rendszam": vehicle.plate or "", "dolgozo": f"{emp.last_name} {emp.first_name}" if emp else "—",
        "sebesseg": speed, "limit": limit, "idopont": at.astimezone(_BUDAPEST).strftime("%Y-%m-%d %H:%M"),
        "terkep": f"https://www.openstreetmap.org/?mlat={lat}&mlon={lng}#map=15/{lat}/{lng}" if lat is not None else "", "_vehicle_id": str(vehicle.id),
    }
    await record_audit(db, actor=None, action=SPEEDING_AUDIT, entity_type="fleet_vehicle", entity_id=str(vehicle.id), detail={"speed": speed, "limit": limit, "at": ctx["idopont"]})
    try:
        from app.services.wfm.automation import fire_event
        from app.services.wfm.telegram import notify_event

        fire_event("fleet.speeding", ctx)
        await notify_event(db, "fleet.speeding", ctx)
    except Exception:  # noqa: BLE001
        logger.warning("fleet speeding alert failed", exc_info=True)


async def discover_channels(db: AsyncSession, client: ITrackClient, vehicle) -> list[dict]:
    """Mérőcsatornák felfedezése (eszközfüggő: üzemanyag, hőmérséklet, feszültség…) — a járműre mentve."""
    raw = _as_list(await client.measure_channels(vehicle.itrack_id))
    out = []
    for c in raw:
        if not isinstance(c, dict):
            continue
        ch = c.get("channel", c.get("id"))
        if ch is None:
            continue
        out.append({"channel": int(ch), "name": str(c.get("name") or f"#{ch}")[:64], "type": str(c.get("type") or "")[:32]})
    vehicle.channels = out
    await db.flush()
    return out


async def purge_samples(db: AsyncSession, *, now: datetime | None = None) -> int:
    """90 napnál régebbi minták törlése (a napi körben)."""
    from sqlalchemy import delete

    from app.models import FleetSample

    cutoff = (now or datetime.now(UTC)) - timedelta(days=SAMPLE_RETENTION_DAYS)
    res = await db.execute(delete(FleetSample).where(FleetSample.at < cutoff))
    return int(res.rowcount or 0)


async def sync_day(db: AsyncSession, client: ITrackClient, vehicle, day: date) -> "FleetDay":  # noqa: F821
    """Egy jármű egy napja: utak (csere), km-óra, magán/céges km, útdíj."""
    from app.models import FleetDay, FleetRoute

    frm, to = day_bounds(day)
    routes = await client.routes(vehicle.itrack_id, frm, to)
    old = (await db.execute(select(FleetRoute).where(FleetRoute.vehicle_id == vehicle.id, FleetRoute.day == day))).scalars().all()
    for r in old:
        await db.delete(r)
    await db.flush()
    trips, route_km = 0, 0.0
    seen_starts: set[datetime] = set()
    for r in routes:
        start = _parse_dt(r.get("startDate"))
        if start is None or start in seen_starts:
            continue
        seen_starts.add(start)
        drv = r.get("driver") if isinstance(r.get("driver"), dict) else None
        km = float(r.get("distanceKm") or 0)
        db.add(FleetRoute(
            vehicle_id=vehicle.id, day=day, start_at=start, end_at=_parse_dt(r.get("stopDate")),
            start_place=_place(r.get("startPlace"), r.get("decodedStartPlace")),
            stop_place=_place(r.get("stopPlace"), r.get("decodedStopPlace")),
            start_lat=r.get("startLatitude"), start_lng=r.get("startLongitude"),
            stop_lat=r.get("stopLatitude"), stop_lng=r.get("stopLongitude"),
            distance_km=km, duration_s=int(r.get("durationSeconds") or 0),
            private=bool(r.get("privateRoute")), driver_name=(str(drv.get("name"))[:128] if drv and drv.get("name") else None),
        ))
        trips += 1
        route_km += km
    fd = (await db.execute(select(FleetDay).where(FleetDay.vehicle_id == vehicle.id, FleetDay.day == day))).scalar_one_or_none()
    if fd is None:
        fd = FleetDay(vehicle_id=vehicle.id, day=day)
        db.add(fd)
    fd.trips, fd.route_km = trips, round(route_km, 1)
    for getter, setter in (
        (lambda: client.odometer(vehicle.itrack_id, frm, to), lambda d: setattr(fd, "from_km", d.get("fromKm")) or setattr(fd, "to_km", d.get("toKm"))),
        (lambda: client.private_corporate(vehicle.itrack_id, frm, to), lambda d: setattr(fd, "private_km", d.get("privateDistance")) or setattr(fd, "corporate_km", d.get("corporateDistance"))),
        (lambda: client.toll(vehicle.itrack_id, frm, to), lambda d: setattr(fd, "toll_gross", d.get("tollAmountGross")) or setattr(fd, "toll_net", d.get("tollAmountNet"))),
    ):
        try:
            data = await getter()
            if isinstance(data, dict):
                setter(data)
        except ITrackError as exc:  # pl. nincs jog az adott adatra — a nap többi része marad
            logger.info("iTrack részadat kihagyva (%s): %s", vehicle.name, exc)
        except Exception:  # noqa: BLE001
            logger.warning("iTrack napi részadat hiba", exc_info=True)
    fd.synced_at = datetime.now(UTC)
    await db.flush()
    return fd


async def sync_all(db: AsyncSession, *, days_back: int = 1, now: datetime | None = None) -> dict:
    """Teljes szinkron: járművek + pozíciók + a mai és az előző `days_back` nap."""
    from app.models import FleetVehicle

    client = await get_client(db)
    row = await get_settings_row(db)
    if client is None:
        return {"vehicles": 0, "positions": 0, "days": 0, "skipped": True}
    now = now or datetime.now(UTC)
    result = {"vehicles": 0, "positions": 0, "days": 0}
    try:
        cfg = await load_config(db)
        result["vehicles"] = await sync_vehicles(db, client)
        result["positions"] = await sync_positions(db, client, cfg, now=now)
        today = now.astimezone(_BUDAPEST).date()
        vehicles = (await db.execute(select(FleetVehicle).where(FleetVehicle.active.is_(True)))).scalars().all()
        for v in vehicles:
            for back in range(days_back, -1, -1):
                await sync_day(db, client, v, today - timedelta(days=back))
                result["days"] += 1
        row.last_sync_at = now
        row.last_error = None
    except Exception as exc:  # noqa: BLE001
        row.last_error = str(exc)[:256]
        logger.warning("fleet sync failed: %s", exc)
        result["error"] = str(exc)[:256]
    await db.flush()
    return result


async def run_fleet_poll(db: AsyncSession, *, now: datetime | None = None) -> int:
    """Háttérhurok (5 perc): esedékes pozíció-frissítés + naponta egyszer az előző
    nap teljes összesítése. Vissza: frissített pozíciók száma. A hívó commitol."""
    from app.models import FleetVehicle

    client = await get_client(db)
    if client is None:
        return 0
    row = await get_settings_row(db)
    cfg = await load_config(db)
    now = now or datetime.now(UTC)
    if row.last_sync_at is not None and (now - row.last_sync_at) < timedelta(minutes=max(1, cfg.poll_minutes)):
        return 0
    updated = 0
    try:
        if not (await db.execute(select(FleetVehicle.id).limit(1))).first():
            await sync_vehicles(db, client)
        updated = await sync_positions(db, client, cfg, now=now)
        today = now.astimezone(_BUDAPEST).date()
        if row.last_daily_sync != today and now.astimezone(_BUDAPEST).hour >= 1:
            await sync_vehicles(db, client)
            for v in (await db.execute(select(FleetVehicle).where(FleetVehicle.active.is_(True)))).scalars().all():
                await sync_day(db, client, v, today - timedelta(days=1))
            await purge_samples(db, now=now)
            row.last_daily_sync = today
        row.last_sync_at = now
        row.last_error = None
    except Exception as exc:  # noqa: BLE001
        row.last_error = str(exc)[:256]
        row.last_sync_at = now  # hibánál is várunk a következő körig, nem pörgetjük
        logger.warning("fleet poll failed: %s", exc)
    await db.flush()
    return updated


def vehicle_status(v, now: datetime | None = None) -> str:
    """moving | stopped | stale | offline | unknown"""
    now = now or datetime.now(UTC)
    if v.last_time is None:
        return "unknown"
    t = v.last_time if v.last_time.tzinfo else v.last_time.replace(tzinfo=UTC)
    age = now - t
    if age > timedelta(hours=OFFLINE_HOURS):
        return "offline"
    if age > timedelta(minutes=STALE_MINUTES):
        return "stale"
    return "moving" if (v.last_speed or 0) > MOVING_SPEED else "stopped"
