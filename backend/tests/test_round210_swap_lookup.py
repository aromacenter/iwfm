"""210. kör (7ceaa4f8): gépcsere — a cseregép vonalkóddal is megadható (a
felület raktári listája 1000 gépnél elvágódik), és a „nem raktári” hiba
megmondja a gép állapotát."""
from __future__ import annotations

import pytest

from tests.test_machine_settlement import _machine, _partner


@pytest.mark.anyio
async def test_swap_by_barcode_and_status_message(client, admin, manager):
    mgr_user, mgr = manager
    partner = await _partner(client, mgr, "Pomáz Medplast")
    old = await _machine(client, mgr, partner, "GEP-OLD210", counter=46610)
    new = (await client.post("/api/assets", json={"barcode": "73156525536", "name": "Magic Róma", "counter": 0}, headers=mgr)).json()
    # cseregép, ami KIHELYEZVE van egy másik partnernél → beszédes hiba
    other_p = await _partner(client, mgr, "Másik Trafik")
    busy = await _machine(client, mgr, other_p, "GEP-BUSY210", counter=5)
    res = await client.post(f"/api/assets/{old['id']}/swap", json={"replacement_barcode": "gep-busy210", "new_counter": 6}, headers=mgr)
    assert res.status_code == 422, res.text
    d = res.json()["detail"]
    assert d["code"] == "asset.replacement_not_in_stock" and d["status"] == "deployed"
    assert "Kihelyezve" in d["message"] and "Másik Trafik" in d["message"]
    # ismeretlen vonalkód
    res = await client.post(f"/api/assets/{old['id']}/swap", json={"replacement_barcode": "00000000000", "new_counter": 6}, headers=mgr)
    assert res.status_code == 404 and res.json()["detail"]["code"] == "asset.replacement_not_found"
    # vonalkóddal (szóközzel, nem pontos kisbetűvel is) → siker
    res = await client.post(f"/api/assets/{old['id']}/swap", json={"replacement_barcode": " 73156525536 ", "old_counter": 46610, "new_counter": 0}, headers=mgr)
    assert res.status_code == 200, res.text
    rows = (await client.get("/api/assets?status=deployed", headers=mgr)).json()
    assert any(a["id"] == new["id"] for a in rows)
    assert busy["id"]  # a foglalt gép érintetlen maradt
    # se azonosító, se vonalkód
    other2 = await _machine(client, mgr, partner, "GEP-OLD210B", counter=1)
    res = await client.post(f"/api/assets/{other2['id']}/swap", json={"new_counter": 1}, headers=mgr)
    assert res.status_code == 422 and res.json()["detail"]["code"] == "asset.replacement_required"
