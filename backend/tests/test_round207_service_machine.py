"""207. kör: gépcsere után a leszerelt gép szervizen — a Gépek lista mutatja a feladatot/
munkalapot és a felelőst; a munkalap lezárásakor a gép magától raktárra kerül, cseregépként
kihelyezhető."""

from __future__ import annotations

from tests.test_machine_settlement import _machine, _partner


async def test_swap_service_task_visible_and_release_on_done(client, admin, manager):
    from tests.conftest import make_employee_record

    _, adm = admin
    mgr_user, mgr = manager
    await make_employee_record(mgr_user)  # a cserélő dolgozói kartonja kell a gépcserés feladathoz
    partner = await _partner(client, mgr, "Práter Trafik")
    old = await _machine(client, mgr, partner, "GEP-OLD", counter=36636)
    new = (await client.post("/api/assets", json={"barcode": "GEP-NEW", "name": "Jura S8", "counter": 0}, headers=mgr)).json()
    res = await client.post(f"/api/assets/{old['id']}/swap", json={"replacement_asset_id": new["id"], "new_counter": 37005}, headers=mgr)
    assert res.status_code == 200, res.text
    # a leszerelt gép szervizen, a listában látszik a feladat + munkalap + felelős
    rows = (await client.get("/api/assets?status=maintenance", headers=mgr)).json()
    me = next(a for a in rows if a["id"] == old["id"])
    assert me["status"] == "maintenance" and me["service_task"]
    st = me["service_task"]
    assert st["worksheet_serial"].startswith("ML-") and st["status"] == "open" and st["assignee"]
    # cseregépként még nem használható (nem raktári)
    other = await _machine(client, mgr, partner, "GEP-OTHER", counter=10)
    res = await client.post(f"/api/assets/{other['id']}/swap", json={"replacement_asset_id": old["id"], "new_counter": 11}, headers=mgr)
    assert res.status_code == 422 and res.json()["detail"]["code"] == "asset.replacement_not_in_stock"
    # a munkalap kitöltése + a feladat lezárása → a gép raktárra kerül
    res = await client.put(f"/api/tasks/{st['task_id']}/worksheet", json={"work_description": "Szivattyú csere, kész", "works": [], "repair_options": [], "materials": []}, headers=mgr)
    assert res.status_code == 200, res.text
    res = await client.patch(f"/api/tasks/{st['task_id']}", json={"status": "done"}, headers=mgr)
    assert res.status_code == 200, res.text
    rows = (await client.get("/api/assets?status=in_stock", headers=mgr)).json()
    assert any(a["id"] == old["id"] for a in rows)
    # most már cseregép lehet
    res = await client.post(f"/api/assets/{other['id']}/swap", json={"replacement_asset_id": old["id"], "new_counter": 11}, headers=mgr)
    assert res.status_code == 200, res.text
