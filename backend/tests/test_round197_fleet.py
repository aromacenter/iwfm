"""197. kör: Telemetria → Autók (iTrack) — beállítás (jelszó csak írás), kapcsolat-teszt,
szinkron álkliens-sel, járműlista állapottal, napi utak + km-óra + útdíj, havi összesítő,
útnyilvántartás CSV, jelenlét-egyezés, munkaidőn kívüli riasztás egyszer/nap."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from tests.conftest import make_employee_record, make_user

BP = ZoneInfo("Europe/Budapest")


class FakeClient:
    """Determinisztikus iTrack-válaszok (generált demó-adat)."""

    def __init__(self, now: datetime):
        self.now = now
        self.calls: list[str] = []

    async def targets(self):
        self.calls.append("targets")
        return [{"id": 101, "name": "ABC-123 Caddy", "description": "VW Caddy"}, {"id": 102, "name": "DEF-456 Transit", "description": None}]

    async def last_positions(self, ids):
        self.calls.append("last")
        return [
            {"targetId": 101, "time": (self.now - timedelta(minutes=2)).isoformat(), "valid": True, "latitude": 47.5, "longitude": 19.05, "speed": 48, "engineOn": True},
            {"targetId": 102, "time": (self.now - timedelta(hours=30)).isoformat(), "valid": True, "latitude": 47.4, "longitude": 19.0, "speed": 0, "engineOn": False},
        ]

    async def positions_interval(self, tid, frm, to):
        self.calls.append("track")
        base = frm + timedelta(hours=8)
        return [{"targetId": tid, "time": [(base + timedelta(minutes=i)).isoformat() for i in range(0, 60, 10)], "latitude": [47.50 + i * 0.001 for i in range(6)], "longitude": [19.05] * 6}]

    async def routes(self, tid, frm, to):
        self.calls.append("routes")
        s1 = frm + timedelta(hours=7, minutes=50)
        s2 = frm + timedelta(hours=16)
        return [
            {"startDate": s1.isoformat(), "stopDate": (s1 + timedelta(minutes=35)).isoformat(), "startPlace": {"zip": "1111", "city": "Budapest", "place": "Teszt u.", "number": "1", "gois": [{"goiName": "Központ"}]},
             "stopPlace": {"city": "Budapest", "place": "Partner tér", "gois": []}, "startLatitude": 47.5, "startLongitude": 19.05, "stopLatitude": 47.52, "stopLongitude": 19.08,
             "distanceKm": 12.4, "durationSeconds": 2100, "privateRoute": False, "driver": {"id": 1, "name": "Minta Márton"}},
            {"startDate": s2.isoformat(), "stopDate": (s2 + timedelta(minutes=20)).isoformat(), "decodedStartPlace": "Budapest, Partner tér", "decodedStopPlace": "Budapest, Otthon u. 5.",
             "startLatitude": 47.52, "startLongitude": 19.08, "stopLatitude": 47.45, "stopLongitude": 19.1, "distanceKm": 8.0, "durationSeconds": 1200, "privateRoute": True, "driver": None},
        ]

    async def odometer(self, tid, frm, to):
        self.calls.append("odo")
        return {"targetId": tid, "fromKm": 120000.0, "toKm": 120020.4}

    async def private_corporate(self, tid, frm, to):
        return {"targetId": tid, "privateDistance": 8.0, "corporateDistance": 12.4}

    async def toll(self, tid, frm, to):
        return {"targetId": tid, "tollAmountGross": 1270.0, "tollAmountNet": 1000.0}


async def _setup(client, adm, monkeypatch, now):
    from app.services.wfm import itrack

    fake = FakeClient(now)

    async def fake_get_client(db):
        return fake

    monkeypatch.setattr(itrack, "get_client", fake_get_client)
    res = await client.put("/api/fleet/settings", json={"enabled": True, "username": "demo", "password": "titok-123", "poll_minutes": 5, "offhours_alert": False, "work_start": "06:00:00", "work_end": "20:00:00"}, headers=adm)
    assert res.status_code == 200, res.text
    assert res.json()["has_password"] is True and "password" not in res.json()
    return fake


async def test_fleet_settings_and_sync(client, admin, monkeypatch):
    _, adm = admin
    # a státusz a valós időhöz mér („mozog” = 15 percen belüli jel), ezért valós „most”; riasztás még KI
    now = datetime.now(UTC)
    fake = await _setup(client, adm, monkeypatch, now)
    # jelszó üresen hagyva → marad
    res = await client.put("/api/fleet/settings", json={"enabled": True, "username": "demo", "poll_minutes": 2}, headers=adm)
    assert res.status_code == 200 and res.json()["has_password"] is True and res.json()["poll_minutes"] == 2

    from app.services.wfm import itrack
    import app.db as app_db

    async with app_db.get_session_factory()() as db:
        r = await itrack.sync_all(db, days_back=0, now=now)
        await db.commit()
    assert r["vehicles"] == 2 and r["positions"] == 2 and r["days"] == 2

    res = await client.get("/api/fleet/vehicles", headers=adm)
    assert res.status_code == 200, res.text
    vs = {v["name"]: v for v in res.json()["vehicles"]}
    assert vs["ABC-123 Caddy"]["status"] == "moving" and vs["ABC-123 Caddy"]["last_speed"] == 48
    assert vs["DEF-456 Transit"]["status"] == "offline"
    # ma = a szinkron napja (Budapest); a today_km a vehicles listában a mai napra vonatkozik
    user, _ = await make_user(email="fleet197@example.com", role="employee")
    emp = await make_employee_record(user, last_name="Minta", first_name="Márton")
    vid = vs["ABC-123 Caddy"]["id"]
    res = await client.patch(f"/api/fleet/vehicles/{vid}", json={"plate": "abc-123", "employee_id": str(emp.id), "note": "céges Caddy"}, headers=adm)
    assert res.status_code == 200 and res.json()["plate"] == "ABC-123" and res.json()["employee_name"] == "Minta Márton"

    day = now.astimezone(BP).date().isoformat()
    res = await client.get(f"/api/fleet/vehicles/{vid}/days?date_from={day}&date_to={day}", headers=adm)
    assert res.status_code == 200, res.text
    d = res.json()["days"][0]
    assert d["trips"] == 2 and d["km"] == 20.4 and d["private_km"] == 8.0 and d["toll_gross"] == 1270.0
    assert d["routes"][0]["start_place"].startswith("Központ") and d["routes"][0]["driver_name"] == "Minta Márton" and d["routes"][1]["private"] is True
    assert res.json()["total_km"] == 20.4

    res = await client.get(f"/api/fleet/vehicles/{vid}/track?day={day}", headers=adm)
    assert res.status_code == 200 and res.json()["source"] == "live" and len(res.json()["points"]) == 6

    # jelenlét-egyezés: a dolgozó 08:10-kor blokkolt be a telephelyen, az autó akkor ~1,1 km-re volt
    from app.models import TimeEntry

    frm, _to = itrack.day_bounds(date.fromisoformat(day))
    async with app_db.get_session_factory()() as db:
        db.add(TimeEntry(employee_id=emp.id, clock_in=frm + timedelta(hours=8, minutes=10), source="self",
                         in_geo={"lat": 47.5, "lng": 19.05, "acc": 10, "site": "Központ", "dist_m": 5, "far": False, "src": "phone"}))
        await db.commit()
    res = await client.get(f"/api/fleet/vehicles/{vid}/attendance?day={day}", headers=adm)
    assert res.status_code == 200, res.text
    ev = res.json()["events"]
    assert len(ev) == 1 and ev[0]["kind"] == "in" and ev[0]["vehicle"] is not None and 0 <= ev[0]["distance_m"] <= 1500

    month = day[:7]
    res = await client.get(f"/api/fleet/summary?month={month}", headers=adm)
    assert res.status_code == 200
    row = next(r for r in res.json()["vehicles"] if r["id"] == vid)
    assert row["km"] == 20.4 and row["private_pct"] == 39 and row["toll_gross"] == 1270 and row["trips"] == 2
    res = await client.get(f"/api/fleet/export.csv?month={month}", headers=adm)
    assert res.status_code == 200 and res.headers["content-type"].startswith("text/csv")
    text = res.content.decode("utf-8-sig")
    assert "ABC-123" in text and "magán" in text and "Minta Márton" in text and "12,4" in text

    # riasztás BE, majd: szombat este mozog → esemény egyszer, második kör nem duplázik
    res = await client.put("/api/fleet/settings", json={"enabled": True, "username": "demo", "poll_minutes": 5, "offhours_alert": True, "work_start": "06:00:00", "work_end": "20:00:00"}, headers=adm)
    assert res.status_code == 200 and res.json()["offhours_alert"] is True
    off = datetime(2026, 11, 28, 21, 30, tzinfo=UTC)  # szombat 22:30 Budapest
    fake.now = off
    async with app_db.get_session_factory()() as db:
        cfg = await itrack.load_config(db)
        assert await itrack.sync_positions(db, fake, cfg, now=off) == 2
        await db.commit()
        assert await itrack.sync_positions(db, fake, cfg, now=off + timedelta(minutes=5)) == 2
        await db.commit()
    log = (await client.get("/api/audit?action=fleet.offhours_move", headers=adm)).json()
    items = log if isinstance(log, list) else log.get("items", [])
    assert len(items) == 1 and items[0]["detail"]["speed"] == 48

    # dolgozói szerepkör nem lát flottát
    res = await client.get("/api/fleet/vehicles", headers=(await make_user(email="fleet197b@example.com", role="employee"))[1])
    assert res.status_code == 403


async def test_fleet_not_configured(client, admin):
    _, adm = admin
    res = await client.get("/api/fleet/settings", headers=adm)
    assert res.status_code == 200 and res.json()["enabled"] is False and res.json()["has_password"] is False
    res = await client.post("/api/fleet/test", headers=adm)
    assert res.status_code == 422 and res.json()["detail"]["code"] == "fleet.not_configured"
    res = await client.post("/api/fleet/sync", headers=adm)
    assert res.status_code == 422
    res = await client.get("/api/fleet/vehicles", headers=adm)
    assert res.status_code == 200 and res.json()["vehicles"] == []
    res = await client.get("/api/fleet/summary?month=2026-13", headers=adm)
    assert res.status_code == 422


def test_itrack_helpers():
    from app.services.wfm import itrack

    assert itrack._place({"zip": "1111", "city": "Budapest", "place": "Fő u.", "number": "3", "gois": [{"goiName": "Depó"}]}) == "Depó · 1111 Budapest Fő u. 3"
    assert itrack._place(None, "Budapest, X u. 1.") == "Budapest, X u. 1."
    frm, to = itrack.day_bounds(date(2026, 11, 24))
    assert (to - frm) == timedelta(days=1) and frm.astimezone(BP).hour == 0
