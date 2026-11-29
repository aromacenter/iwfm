"""198. kör: sebesség-napló (minták minden új jelből, nem duplázódik), túllépés-riasztás
óránként egyszer, sebesség-statisztika, mérőcsatornák felfedezése és értékei, extrák."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

BP = ZoneInfo("Europe/Budapest")


class FakeClient:
    def __init__(self):
        self.t = datetime.now(UTC) - timedelta(minutes=1)
        self.speed = 40

    async def targets(self):
        return [{"id": 201, "name": "JKL-001 Teszt", "description": None}]

    async def last_positions(self, ids):
        return [{"targetId": 201, "time": self.t.isoformat(), "valid": True, "latitude": 47.5, "longitude": 19.05, "speed": self.speed, "engineOn": True}]

    async def measure_channels(self, tid):
        return {"targetId": tid, "channels": [{"channel": 1, "name": "Üzemanyag", "type": "fuel"}, {"channel": 7, "name": "Hőmérséklet", "type": "temp"}]}

    async def measure_values(self, tid, channel, frm, to):
        base = frm + timedelta(hours=8)
        return {"targetId": tid, "channel": channel, "values": [{"time": (base + timedelta(hours=i)).isoformat(), "value": 60 - i * 5} for i in range(4)]}

    async def border_crossings(self, tid, frm, to):
        return [{"targetId": tid, "time": (frm + timedelta(hours=10)).isoformat(), "fromCountryCode": "HU", "toCountryCode": "AT"}]

    async def door_states(self, tid, frm, to):
        return {"targetId": tid, "type": "rear", "values": [{"time": (frm + timedelta(hours=9)).isoformat(), "value": 1}]}


async def test_speed_log_alert_channels(client, admin, monkeypatch):
    import app.db as app_db
    from app.services.wfm import itrack

    _, adm = admin
    fake = FakeClient()

    async def fake_get_client(db):
        return fake

    monkeypatch.setattr(itrack, "get_client", fake_get_client)
    res = await client.put("/api/fleet/settings", json={"enabled": True, "username": "demo", "password": "x-123456", "poll_minutes": 1, "speed_alert": True, "speed_limit": 90}, headers=adm)
    assert res.status_code == 200 and res.json()["speed_limit"] == 90 and res.json()["speed_alert"] is True

    now = datetime.now(UTC)
    async with app_db.get_session_factory()() as db:
        cfg = await itrack.load_config(db)
        await itrack.sync_vehicles(db, fake)
        assert await itrack.sync_positions(db, fake, cfg, now=now) == 1
        assert await itrack.sync_positions(db, fake, cfg, now=now) == 1  # ugyanaz a jel → nincs új minta
        fake.t = now - timedelta(seconds=30)
        fake.speed = 120
        assert await itrack.sync_positions(db, fake, cfg, now=now) == 1  # új jel, túllépés → riasztás
        fake.t = now - timedelta(seconds=10)
        fake.speed = 125
        assert await itrack.sync_positions(db, fake, cfg, now=now) == 1  # 1 órán belül nincs második riasztás
        await db.commit()

    vs = (await client.get("/api/fleet/vehicles", headers=adm)).json()["vehicles"]
    assert len(vs) == 1 and vs[0]["today_max_speed"] == 125
    vid = vs[0]["id"]
    day = now.astimezone(BP).date().isoformat()
    res = await client.get(f"/api/fleet/vehicles/{vid}/speed?day={day}", headers=adm)
    assert res.status_code == 200, res.text
    st = res.json()["stats"]
    assert st["count"] == 3 and st["max"] == 125 and st["over_count"] == 2 and res.json()["limit"] == 90 and st["avg_moving"] == 95

    log = (await client.get("/api/audit?action=fleet.speeding", headers=adm)).json()
    items = log if isinstance(log, list) else log.get("items", [])
    assert len(items) == 1 and items[0]["detail"]["speed"] == 120

    res = await client.get(f"/api/fleet/vehicles/{vid}/channels", headers=adm)
    assert res.status_code == 200 and res.json()["source"] == "live" and [c["name"] for c in res.json()["channels"]] == ["Üzemanyag", "Hőmérséklet"]
    res = await client.get(f"/api/fleet/vehicles/{vid}/channels", headers=adm)
    assert res.json()["source"] == "cache"
    res = await client.get(f"/api/fleet/vehicles/{vid}/channels/1/values?day={day}", headers=adm)
    assert res.status_code == 200 and res.json()["name"] == "Üzemanyag" and res.json()["stats"] == {"count": 4, "min": 45.0, "max": 60.0, "last": 45.0, "first": 60.0}
    res = await client.get(f"/api/fleet/vehicles/{vid}/extras?day={day}", headers=adm)
    assert res.status_code == 200 and res.json()["borders"][0]["to"] == "AT" and res.json()["doors"][0]["value"] == 1 and res.json()["errors"] == []


def test_as_list():
    from app.services.wfm.itrack import _as_list

    assert _as_list([1, 2]) == [1, 2] and _as_list({"a": 1, "values": [3]}) == [3] and _as_list(None) == []
