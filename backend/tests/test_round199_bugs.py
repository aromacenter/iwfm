"""199. kör — hibajegyek: szerződéses adagár egy-számlálós gépen; minimum több
szerződésnél és minimum-alatti ár nélkül (+ előnézet); levélküldés címzett-kör;
naptár-események (jegy, rendelés, esedékes elszámolás)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from tests.test_machine_settlement import _machine, _partner


async def test_single_counter_uses_contract_price(client, manager):
    """0838eb7a / 39a9273f: a gépen rögzített 150 Ft-os szerződéses adagár számít, nem a
    termék 65 Ft-os alapára és nem a partner-árlista 118,11-e."""
    from tests.test_consignment import make_product

    _, mgr = manager
    partner = await _partner(client, mgr, "Műhelyház")
    product = await make_product(client, mgr, name="Genovese", price_per_portion=65.0, grams_per_portion=7)
    res = await client.put(f"/api/partners/{partner['id']}/prices/{product['id']}", json={"price_per_portion": 118.11}, headers=mgr)
    assert res.status_code == 200, res.text
    asset = await _machine(client, mgr, partner, "GEP-150", counter=4849, default_product_id=product["id"], counter_prices=[150.0])
    await client.post(f"/api/partners/{partner['id']}/stock/replenish", json={"product_id": product["id"], "quantity": 1.0}, headers=mgr)
    res = await client.post("/api/settlements", json={
        "partner_id": partner["id"], "payment_method": "cash", "no_vat": True,
        "machines": [{"asset_id": asset["id"], "new_counter": 6689, "service_portions": 0}],
    }, headers=mgr)
    assert res.status_code == 201, res.text
    s = res.json()
    assert s["machines"][0]["portions_billed"] == 1840
    assert abs(s["machines"][0]["amount_net"] - 1840 * 150) < 0.01 and abs(s["total_net"] - 276000) < 0.01


async def test_minimum_two_contracts_and_fallback_price(client, manager):
    """68f7d6b3: két párhuzamos szerződés (az egyiken 200 adag minimum, minimum-alatti ár
    nélkül) → a különbözet a szerződéses adagáron rákerül; az előnézet mutatja."""
    from tests.test_consignment import make_product

    _, mgr = manager
    partner = await _partner(client, mgr, "Adóblog")
    oro = await make_product(client, mgr, name="ORO", price_per_portion=130.0, grams_per_portion=7)
    gastro = await make_product(client, mgr, name="Gastronomia", price_per_portion=200.0, grams_per_portion=7)
    for pid, body in ((gastro["id"], {"valid_from": "2026-01-01", "min_portions": None, "default_product_id": gastro["id"]}),
                      (oro["id"], {"valid_from": "2026-01-02", "min_portions": 200, "default_product_id": oro["id"]})):
        res = await client.post(f"/api/partners/{partner['id']}/contracts", json=body, headers=mgr)
        assert res.status_code == 201, res.text
    asset = await _machine(client, mgr, partner, "GEP-MIN", counter=27164, default_product_id=oro["id"], counter_prices=[130.0])
    await client.post(f"/api/partners/{partner['id']}/stock/replenish", json={"product_id": oro["id"], "quantity": 2.0}, headers=mgr)
    ctx = (await client.get(f"/api/partners/{partner['id']}/settlement-context", headers=mgr)).json()
    mp = ctx["minimum_preview"]
    assert mp and mp["mode"] == "portions" and mp["min_portions"] == 200 and mp["days"] == 30 and mp["due_portions"] == 200
    assert mp["below_price"] == 130.0 and mp["price_is_fallback"] is True and mp["contracts"] == 2
    res = await client.post("/api/settlements", json={
        "partner_id": partner["id"], "payment_method": "cash",
        "machines": [{"asset_id": asset["id"], "new_counter": 27235, "service_portions": 0}],
    }, headers=mgr)
    assert res.status_code == 201, res.text
    s = res.json()
    names = [ln["product_name"] for ln in s["lines"]]
    diff = next((ln for ln in s["lines"] if ln["product_name"].startswith("Minimum adag különbözet")), None)
    assert diff is not None, names
    assert diff["portions"] == 129 and abs(diff["price_per_portion"] - 130.0) < 0.01  # 200 − 71 lefőzött
    assert abs(s["total_net"] - (71 * 130 + 129 * 130)) < 0.01


async def test_mailing_audience_filter(client, admin, manager):
    """a90594fd: címzett-kör — kihelyezett gépes partnerek vs gép nélküli ügyfelek."""
    _, adm = admin
    _, mgr = manager
    placed = await _partner(client, mgr, "Gépes Partner")
    await client.patch(f"/api/partners/{placed['id']}", json={"name": "Gépes Partner", "contact_email": "gepes@example.com"}, headers=mgr)
    cust = await _partner(client, mgr, "Szerviz Ügyfél")
    await client.patch(f"/api/partners/{cust['id']}", json={"name": "Szerviz Ügyfél", "contact_email": "ugyfel@example.com"}, headers=mgr)
    await _machine(client, mgr, placed, "GEP-MAIL", counter=0)
    for aud, expect in (("all", {"gepes@example.com", "ugyfel@example.com"}), ("placed", {"gepes@example.com"}), ("service", {"ugyfel@example.com"})):
        res = await client.get(f"/api/mailing/recipients?audience={aud}", headers=adm)
        assert res.status_code == 200, res.text
        assert {r["email"] for r in res.json()["sample"]} == expect, aud
    assert (await client.get("/api/mailing/recipients?audience=x", headers=adm)).status_code == 422


async def test_calendar_events(client, admin, manager):
    """70776daf: nyitott jegy, rendelés és esedékes elszámolás a naptárban."""
    import app.db as app_db
    from app.models import ProductOrder, ServiceTicket, Settlement

    _, adm = admin
    _, mgr = manager
    partner = await _partner(client, mgr, "Naptár Kft.")
    res = await client.post(f"/api/partners/{partner['id']}/contracts", json={"valid_from": "2026-01-01", "settlement_weeks": 2, "no_minimum": True}, headers=mgr)
    assert res.status_code == 201, res.text
    today = date.today()
    now = datetime.now(UTC)
    import uuid as _uuid

    pid = _uuid.UUID(partner["id"])
    async with app_db.get_session_factory()() as db:
        db.add(ServiceTicket(ticket_no="SZ-9901", kind="repair", status="open", title="Nem fűt", partner_id=pid, created_at=now))
        db.add(ServiceTicket(ticket_no="SZ-9902", kind="maintenance", status="open", title="Féléves karbantartás", partner_id=pid, created_at=now, sla_resolve_due=now + timedelta(days=3)))
        db.add(ServiceTicket(ticket_no="SZ-9903", kind="repair", status="done", title="Kész", partner_id=pid, created_at=now))
        db.add(ProductOrder(order_no="R-9901", partner_id=pid, partner_label="Naptár Kft.", items=[{"name": "ORO", "quantity": 2, "unit": "kg"}], status="open", created_at=now))
        db.add(Settlement(partner_id=pid, settled_by_name="Teszt Elek", payment_method="cash", total_net=0, total_gross=0, created_at=now - timedelta(days=10)))
        await db.commit()
    frm, to = (today - timedelta(days=3)).isoformat(), (today + timedelta(days=30)).isoformat()
    res = await client.get(f"/api/calendar/events?date_from={frm}&date_to={to}", headers=adm)
    assert res.status_code == 200, res.text
    ev = res.json()["events"]
    kinds = {e["kind"] for e in ev}
    assert {"ticket", "maintenance", "order", "settlement_due"} <= kinds
    assert not any(e["title"] == "Kész" for e in ev)
    due = [e for e in ev if e["kind"] == "settlement_due" and e["title"] == "Naptár Kft."]
    assert len(due) >= 2  # 2 hetente ismétlődik a tartományban
    assert all(1 <= date.fromisoformat(e["date"]).weekday() <= 3 for e in due)  # kedd–csütörtök
    assert (await client.get(f"/api/calendar/events?date_from={frm}&date_to=2027-12-31", headers=adm)).status_code == 422
