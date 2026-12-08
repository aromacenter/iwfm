"""204. kör: (a) kész elszámolás idővonala (napló + készletmozgások + szállítólevelek, ki csinálta);
(b) a Feltöltés gombbal bevitt kávé 0 Ft-os tájékoztató sora a következő elszámoláson — pontosan egyszer."""

from __future__ import annotations

from tests.test_machine_settlement import _machine, _partner


async def test_replenish_appears_once_as_info_line(client, manager):
    from tests.test_consignment import make_product

    _, mgr = manager
    partner = await _partner(client, mgr, "Zália teszt")
    coffee = await make_product(client, mgr, name="ORO", price_per_portion=91.0, grams_per_portion=7)
    asset = await _machine(client, mgr, partner, "GEP-ZAL", counter=41609, default_product_id=coffee["id"], counter_prices=[91.0])
    # „Feltöltés” gombbal (elszámolás nélkül) 3 kg kávé a partnerhez
    res = await client.post(f"/api/partners/{partner['id']}/stock/replenish", json={"product_id": coffee["id"], "quantity": 3.0}, headers=mgr)
    assert res.status_code == 200, res.text
    body = {"partner_id": partner["id"], "payment_method": "cash",
            "machines": [{"asset_id": asset["id"], "new_counter": 42148, "service_portions": 0}]}
    # a pontos előnézeten is látszik
    p = (await client.post("/api/settlements/preview", json=body, headers=mgr)).json()
    assert any(ln["amount_net"] == 0 and "feltöltés" in ln["product_name"] for ln in p["lines"])
    res = await client.post("/api/settlements", json=body, headers=mgr)
    assert res.status_code == 201, res.text
    s1 = res.json()
    info = [ln for ln in s1["lines"] if ln["amount_net"] == 0 and "utólagos adagelszámolásra átadva" in ln["product_name"]]
    assert len(info) == 1 and info[0]["portions"] == 3.0 and "feltöltés" in info[0]["product_name"]
    assert abs(s1["total_net"] - 539 * 91) < 0.01  # a tájékoztató sor nem számláz
    # második elszámolás: a régi feltöltés már NEM kerül elő, egy új igen
    # (az időablak az előző elszámolás időpontjától nyílik — másodperc-pontos, ezért várunk)
    import asyncio

    await asyncio.sleep(1.1)
    await client.post(f"/api/partners/{partner['id']}/stock/replenish", json={"product_id": coffee["id"], "quantity": 2.0}, headers=mgr)
    res = await client.post("/api/settlements", json={**body, "machines": [{"asset_id": asset["id"], "new_counter": 42200, "service_portions": 0}]}, headers=mgr)
    assert res.status_code == 201, res.text
    info2 = [ln for ln in res.json()["lines"] if ln["amount_net"] == 0 and "feltöltés" in ln["product_name"]]
    assert len(info2) == 1 and info2[0]["portions"] == 2.0


async def test_settlement_timeline(client, manager):
    from tests.test_consignment import make_product

    _, mgr = manager
    partner = await _partner(client, mgr, "Idővonal Kft.")
    coffee = await make_product(client, mgr, name="Genovese", price_per_portion=50.0, grams_per_portion=7)
    asset = await _machine(client, mgr, partner, "GEP-TL", counter=100, default_product_id=coffee["id"], counter_prices=[50.0])
    await client.post(f"/api/partners/{partner['id']}/stock/replenish", json={"product_id": coffee["id"], "quantity": 1.0}, headers=mgr)
    res = await client.post("/api/settlements", json={
        "partner_id": partner["id"], "payment_method": "cash",
        "machines": [{"asset_id": asset["id"], "new_counter": 150, "service_portions": 0}],
        "handovers": [{"product_id": coffee["id"], "quantity": 1.5}],
    }, headers=mgr)
    assert res.status_code == 201, res.text
    sid = res.json()["id"]
    res = await client.get(f"/api/settlements/{sid}/timeline", headers=mgr)
    assert res.status_code == 200, res.text
    ev = res.json()["events"]
    kinds = {(e["kind"], e["action"]) for e in ev}
    assert ("audit", "settlement.create") in kinds
    assert ("stock", "stock.replenish") in kinds  # az elszámoláskor átadott 1,5 kg
    create = next(e for e in ev if e["action"] == "settlement.create")
    assert create["actor"]  # ki csinálta
    stock = next(e for e in ev if e["kind"] == "stock")
    assert stock["detail"]["product"] == "Genovese" and abs(stock["detail"]["delta"] - 1.5) < 1e-9
    assert all(ev[i]["at"] <= ev[i + 1]["at"] for i in range(len(ev) - 1))
    # ismeretlen id → 404
    assert (await client.get("/api/settlements/00000000-0000-0000-0000-000000000000/timeline", headers=mgr)).status_code == 404
