"""195. kör: a dolgozó saját jelenléti bejegyzései (heti timecard) — csak olvasás,
csak a sajátja; módosító végpont nincs a /me alatt."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from tests.conftest import make_employee_record, make_user


async def test_my_time_entries_read_only(client, admin):
    import app.db as app_db
    from app.models import TimeEntry

    user, hdr = await make_user(email="tc195@example.com", role="employee")
    emp = await make_employee_record(user, last_name="Saját", first_name="Sára")
    other_user, _ = await make_user(email="tc195b@example.com", role="employee")
    other = await make_employee_record(other_user, last_name="Más", first_name="Miklós")
    now = datetime.now(UTC).replace(hour=12, minute=0, second=0, microsecond=0)
    async with app_db.get_session_factory()() as db:
        db.add(TimeEntry(employee_id=emp.id, clock_in=now - timedelta(hours=4), clock_out=now, break_minutes=30, source="self"))
        db.add(TimeEntry(employee_id=other.id, clock_in=now - timedelta(hours=3), clock_out=now, source="self"))
        await db.commit()
    d = now.date().isoformat()
    res = await client.get(f"/api/me/time-entries?date_from={d}&date_to={d}", headers=hdr)
    assert res.status_code == 200, res.text
    rows = res.json()
    assert len(rows) == 1 and rows[0]["employee_id"] == str(emp.id) and rows[0]["worked_minutes"] == 210
    assert "in_geo" not in rows[0]
    # túl hosszú ablak → 422; módosítás a /me alatt nem létezik
    res = await client.get("/api/me/time-entries?date_from=2026-01-01&date_to=2026-12-31", headers=hdr)
    assert res.status_code == 422
    res = await client.patch(f"/api/me/time-entries/{rows[0]['id']}", json={"break_minutes": 0}, headers=hdr)
    assert res.status_code in (404, 405)
    # a vezetői végponthoz a dolgozónak nincs joga
    res = await client.patch(f"/api/time-entries/{rows[0]['id']}", json={"break_minutes": 0}, headers=hdr)
    assert res.status_code == 403
