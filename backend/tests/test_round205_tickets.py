"""205. kör — jegyek 2026-12-08: számla-tételnév; elszámolás meta-javítás (fizetési mód,
rögzítő) → kassza-hozzárendelés; naplózás."""

from __future__ import annotations

from tests.test_machine_settlement import _machine, _partner


def test_portion_line_name():
    from app.services.wfm import billingo_service as bs

    assert bs.PORTION_LINE_NAME.startswith("Kávéfőző gép bérleti díj")


async def test_meta_fix_moves_settlement_between_registers(client, admin, manager):
    from tests.test_consignment import make_product

    _, adm = admin
    _, mgr = manager
    partner = await _partner(client, mgr, "Átemelt Bt.")
    coffee = await make_product(client, mgr, name="Tenebre", price_per_portion=91.0, grams_per_portion=7)
    asset = await _machine(client, mgr, partner, "GEP-META", counter=100, default_product_id=coffee["id"], counter_prices=[91.0])
    await client.post(f"/api/partners/{partner['id']}/stock/replenish", json={"product_id": coffee["id"], "quantity": 1.0}, headers=mgr)
    # a manager rögzíti készpénzesként — az ő kasszájában jelenik meg
    res = await client.post("/api/settlements", json={"partner_id": partner["id"], "payment_method": "cash",
                                                      "machines": [{"asset_id": asset["id"], "new_counter": 150, "service_portions": 0}]}, headers=mgr)
    assert res.status_code == 201, res.text
    sid = res.json()["id"]
    me = (await client.get("/api/auth/me", headers=mgr)).json()
    adm_me = (await client.get("/api/auth/me", headers=adm)).json()
    reg = (await client.get("/api/stats/cash/me", headers=mgr)).json()
    assert reg["cash_revenue"] > 0
    # nem admin nem javíthat
    assert (await client.patch(f"/api/settlements/{sid}/meta", json={"payment_method": "transfer"}, headers=mgr)).status_code == 403
    # admin: átutalásra + az admin lesz a rögzítő → a manager kasszájából eltűnik
    res = await client.patch(f"/api/settlements/{sid}/meta", json={"payment_method": "transfer", "settled_by_user_id": adm_me["id"]}, headers=adm)
    assert res.status_code == 200, res.text
    out = res.json()
    assert out["payment_method"] == "transfer" and out["settled_by_name"] == adm_me["display_name"]
    reg2 = (await client.get("/api/stats/cash/me", headers=mgr)).json()
    assert reg2["cash_revenue"] == 0
    assert me["id"] != adm_me["id"]
    # naplózva, az idővonalon látszik
    tl = (await client.get(f"/api/settlements/{sid}/timeline", headers=adm)).json()["events"]
    fix = next(e for e in tl if e["action"] == "settlement.meta_fix")
    assert fix["detail"]["before"]["payment_method"] == "cash" and fix["detail"]["after"]["payment_method"] == "transfer"
    # rossz fizetési mód / rossz user → 422
    assert (await client.patch(f"/api/settlements/{sid}/meta", json={"payment_method": "x"}, headers=adm)).status_code == 422
    assert (await client.patch(f"/api/settlements/{sid}/meta", json={"settled_by_user_id": "nem-uuid"}, headers=adm)).status_code == 422
