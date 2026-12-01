"""201. kör — hibajegy 7b19413a: a pontos végösszeg a rögzítés előtt (POST /api/settlements/preview)
ugyanazt adja, mint a mentés, és nem hagy nyomot (nincs elszámolás, a számláló és a készlet marad)."""

from __future__ import annotations

from tests.test_machine_settlement import _machine, _partner


async def test_preview_matches_save_and_leaves_no_trace(client, manager):
    from tests.test_consignment import make_product

    _, mgr = manager
    partner = await _partner(client, mgr, "Adóblog Előnézet")
    oro = await make_product(client, mgr, name="ORO", price_per_portion=130.0, grams_per_portion=7)
    res = await client.post(f"/api/partners/{partner['id']}/contracts",
                            json={"valid_from": "2026-01-02", "min_portions": 200, "default_product_id": oro["id"]}, headers=mgr)
    assert res.status_code == 201, res.text
    asset = await _machine(client, mgr, partner, "GEP-PRV", counter=27164, default_product_id=oro["id"], counter_prices=[130.0])
    await client.post(f"/api/partners/{partner['id']}/stock/replenish", json={"product_id": oro["id"], "quantity": 2.0}, headers=mgr)
    body = {"partner_id": partner["id"], "payment_method": "cash",
            "machines": [{"asset_id": asset["id"], "new_counter": 27235, "service_portions": 0}]}

    before = (await client.get(f"/api/settlements?partner_id={partner['id']}", headers=mgr)).json()
    res = await client.post("/api/settlements/preview", json=body, headers=mgr)
    assert res.status_code == 200, res.text
    p = res.json()
    # minimum-különbözet benne van, szerződéses tételként jelölve
    diff = next(ln for ln in p["lines"] if ln["product_name"].startswith("Minimum adag különbözet"))
    assert diff["is_contract"] is True and diff["portions"] == 129
    assert abs(p["total_net"] - (71 * 130 + 129 * 130)) < 0.01
    assert p["payable"] == p["total_gross"] and p["debt_before"] == 0
    # nem maradt nyoma: nincs új elszámolás, a gép számlálója nem változott
    after = (await client.get(f"/api/settlements?partner_id={partner['id']}", headers=mgr)).json()
    _n = lambda d: len(d["items"]) if isinstance(d, dict) else len(d)  # noqa: E731
    assert _n(after) == _n(before)
    a = (await client.get(f"/api/assets/{asset['id']}", headers=mgr)).json()
    assert int(a.get("counter") or 0) == 27164
    # a valódi mentés ugyanazt az összeget adja
    res = await client.post("/api/settlements", json=body, headers=mgr)
    assert res.status_code == 201, res.text
    s = res.json()
    assert abs(s["total_gross"] - p["total_gross"]) < 0.01 and abs(s["total_net"] - p["total_net"]) < 0.01
    # hibás kérésnél az előnézet is a mentés hibakódját adja
    res = await client.post("/api/settlements/preview", json={**body, "payment_method": "x"}, headers=mgr)
    assert res.status_code == 422
