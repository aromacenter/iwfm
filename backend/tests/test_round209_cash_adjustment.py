"""209. kör (92a220f8): egyenleg-korrekció kassza-típus — előjeles, külön
oszlop, csak vezetőnek; a bevétel/kivét oszlopokat nem torzítja."""
from __future__ import annotations

import pytest


@pytest.mark.anyio
async def test_adjustment_is_signed_and_separate(client, admin, manager):
    _, adm = admin
    mgr_user, _ = manager
    res = await client.post("/api/settlements/expenses", json={
        "amount_gross": -2494124, "entry_type": "adjustment", "user_id": str(mgr_user.id),
        "note": "Kassza-egyenleg korrekció (teszt)",
    }, headers=adm)
    assert res.status_code == 201, res.text
    res = await client.post("/api/settlements/expenses", json={
        "amount_gross": 5000, "entry_type": "deposit", "user_id": str(mgr_user.id), "note": "betét",
    }, headers=adm)
    assert res.status_code == 201, res.text
    ov = (await client.get("/api/stats/cash/overview", headers=adm)).json()
    reg = next(r for r in ov["registers"] if r["user_id"] == str(mgr_user.id))
    assert reg["adjustments"] == -2494124
    assert reg["deposits"] == 5000
    assert reg["withdrawals"] == 0  # a korrekció NEM kivét
    assert reg["balance"] == 5000 - 2494124
    detail = (await client.get(f"/api/stats/cash/overview?user_id={mgr_user.id}", headers=adm)).json()
    reg = detail["registers"][0]
    adj = next(e for e in reg["entries"] if e["entry_type"] == "adjustment")
    assert adj["amount_gross"] == -2494124
    mv = next(m for m in reg["movements"] if m["kind"] == "adjustment")
    assert mv["amount"] == -2494124


@pytest.mark.anyio
async def test_adjustment_rules(client, admin, employee_user):
    _, adm = admin
    emp_user, emp_headers, _ = employee_user
    # nulla korrekció értelmetlen
    res = await client.post("/api/settlements/expenses", json={
        "amount_gross": 0, "entry_type": "adjustment", "note": "x",
    }, headers=adm)
    assert res.status_code == 422
    # negatív KÖLTSÉG továbbra sem megy
    res = await client.post("/api/settlements/expenses", json={
        "amount_gross": -100, "entry_type": "expense", "note": "x",
    }, headers=adm)
    assert res.status_code == 422
    # dolgozó nem korrigálhat
    res = await client.post("/api/settlements/expenses", json={
        "amount_gross": 100, "entry_type": "adjustment", "note": "x",
    }, headers=emp_headers)
    assert res.status_code == 403
