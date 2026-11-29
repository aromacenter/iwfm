"""194. kör: Telegram műszak-emlékeztető a beosztás szerinti kezdés/vége előtt N perccel —
egyszer megy, blokkolás-állapot szerint kihagy, naplósor a duplázás ellen."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from tests.conftest import make_employee_record, make_user

BP = ZoneInfo("Europe/Budapest")


async def test_shift_reminders_start_and_end(client, admin, monkeypatch):
    import app.db as app_db
    from app.models import Shift, TimeEntry
    from app.services.wfm import shift_reminders as sr

    _, adm = admin
    res = await client.put("/api/settings/work-rules", json={"shift_reminders": True, "shift_reminder_minutes": 5}, headers=adm)
    assert res.status_code == 200 and res.json()["shift_reminders"] is True
    assert "{nev}" in res.json()["shift_reminder_defaults"]["start"]

    user, _ = await make_user(email="shift194@example.com", role="employee")
    emp = await make_employee_record(user, last_name="Műszak", first_name="Mária", telegram_chat_id="194194")
    user2, _ = await make_user(email="shift194b@example.com", role="employee")
    emp_no_tg = await make_employee_record(user2, last_name="Nincs", first_name="Telegram")

    sent: list[str] = []

    async def fake_personal(db, employee, text):
        sent.append(text)
        return True

    monkeypatch.setattr("app.services.wfm.telegram.send_personal", fake_personal)

    # ma 08:00–16:30 műszak (közzétett) mindkettőnek
    today = datetime.now(BP).date()
    async with app_db.get_session_factory()() as db:
        for e in (emp, emp_no_tg):
            db.add(Shift(employee_id=e.id, work_date=today, start_time=datetime.strptime("08:00", "%H:%M").time(),
                         end_time=datetime.strptime("16:30", "%H:%M").time(), status="published"))
        await db.commit()

    start = datetime.combine(today, datetime.strptime("08:00", "%H:%M").time(), tzinfo=BP)
    end = datetime.combine(today, datetime.strptime("16:30", "%H:%M").time(), tzinfo=BP)

    # 10 perccel előtte még semmi; 4 perccel előtte kezdés-üzenet (csak a Telegramosnak)
    async with app_db.get_session_factory()() as db:
        assert await sr.run_shift_reminders(db, now=(start - timedelta(minutes=10)).astimezone(UTC)) == 0
        assert await sr.run_shift_reminders(db, now=(start - timedelta(minutes=4)).astimezone(UTC)) == 1
        await db.commit()
    assert len(sent) == 1 and "Jó reggelt, Mária" in sent[0] and "5 perc múlva (08:00)" in sent[0] and "bejelentkezni a kioszkon" in sent[0]
    # ugyanabban az ablakban újra: nem duplázik (naplósor)
    async with app_db.get_session_factory()() as db:
        assert await sr.run_shift_reminders(db, now=(start - timedelta(minutes=2)).astimezone(UTC)) == 0

    # vége előtt 4 perccel: nincs beblokkolva → nem megy; beblokkolva → megy
    async with app_db.get_session_factory()() as db:
        assert await sr.run_shift_reminders(db, now=(end - timedelta(minutes=4)).astimezone(UTC)) == 0
        db.add(TimeEntry(employee_id=emp.id, clock_in=(start + timedelta(minutes=1)).astimezone(UTC), source="self"))
        await db.commit()
    async with app_db.get_session_factory()() as db:
        assert await sr.run_shift_reminders(db, now=(end - timedelta(minutes=4)).astimezone(UTC)) == 1
        await db.commit()
    assert len(sent) == 2 and "lejár a mai műszakod" in sent[1] and "(16:30)" in sent[1]

    # napló
    log = (await client.get("/api/audit?action=telegram.shift_reminder", headers=adm)).json()
    rows = log if isinstance(log, list) else log.get("items", [])
    assert {r["detail"]["kind"] for r in rows} == {"start", "end"}

    # kikapcsolva: semmi
    res = await client.put("/api/settings/work-rules", json={"shift_reminders": False}, headers=adm)
    assert res.status_code == 200
    async with app_db.get_session_factory()() as db:
        assert await sr.run_shift_reminders(db, now=(end - timedelta(minutes=1)).astimezone(UTC)) == 0


def test_render_and_greeting():
    from datetime import datetime as dt

    from app.services.wfm.shift_reminders import greeting, render

    assert render("{koszones}, {nev}! {perc} perc {x}", {"koszones": "Szia", "nev": "Pál", "perc": 5}) == "Szia, Pál! 5 perc {x}"
    assert greeting(dt(2026, 11, 30, 8, 0)) == "Jó reggelt" and greeting(dt(2026, 11, 30, 14, 0)) == "Szia"
