"""203. kör — hibajegyek (2026-12-03/04): csoportos adószám a partneren → Billingó
(taxcode = csoportazonosító + group_member_tax_number) és Számlázz.hu (<csoportazonosito>);
partner API/űrlap mező; a KSZ munkalap Ügyfél-árak ablakából felvett konstrukció mentése."""

from __future__ import annotations

from tests.test_machine_settlement import _partner


async def test_partner_group_tax_number_roundtrip(client, manager):
    _, mgr = manager
    p = await _partner(client, mgr, "Csoportos Kft.")
    res = await client.patch(f"/api/partners/{p['id']}", json={"name": "Csoportos Kft.", "tax_number": "12345678-4-42", "group_tax_number": "17654321-5-44"}, headers=mgr)
    assert res.status_code == 200, res.text
    assert res.json()["group_tax_number"] == "17654321-5-44" and res.json()["tax_number"] == "12345678-4-42"
    res = await client.get("/api/partners", headers=mgr)
    assert res.status_code == 200
    rows = res.json() if isinstance(res.json(), list) else res.json()["items"]
    assert next(r for r in rows if r["id"] == p["id"])["group_tax_number"] == "17654321-5-44"


def test_szamlazz_buyer_xml_has_group_identifier():
    from app.models import Partner
    from app.services.wfm.szamlazz_service import _vevo_xml

    p = Partner(name="Csoportos Kft.", tax_number="12345678-4-42", group_tax_number="17654321-5-44",
                address_zip="1111", address_city="Budapest", address_street="Fő utca", address_number="1")
    xml = _vevo_xml(p)
    assert "<adoszam>12345678-4-42</adoszam><csoportazonosito>17654321-5-44</csoportazonosito>" in xml
    p.group_tax_number = None
    assert "csoportazonosito" not in _vevo_xml(p)


async def test_billingo_partner_body_has_group_member(monkeypatch):
    import app.services.wfm.billingo_service as bs
    from app.models import Partner

    calls: list = []

    async def fake_api(api_key, method, path, json_body=None):
        calls.append((method, path, json_body))
        if method == "GET":
            return {"data": []}
        return {"id": 77}

    monkeypatch.setattr(bs, "_api", fake_api)
    p = Partner(name="Csoportos Kft.", tax_number="12345678-4-42", group_tax_number="17654321-5-44",
                address_zip="1111", address_city="Budapest", address_street="Fő utca", address_number="1")
    assert await bs._find_or_create_billingo_partner("k", p) == 77
    body = next(b for m, _p, b in calls if m == "POST")
    assert body["taxcode"] == "17654321-5-44" and body["group_member_tax_number"] == "12345678-4-42" and body["tax_type"] == "HAS_TAX_NUMBER"
    # meglévő karton csoporttag-adószám nélkül → pótoljuk
    calls.clear()

    async def api_existing(api_key, method, path, json_body=None):
        calls.append((method, path, json_body))
        if method == "GET":
            return {"data": [{"id": 5, "name": "Csoportos Kft.", "taxcode": "17654321-5-44", "tax_type": "HAS_TAX_NUMBER",
                              "emails": ["a@b.hu"], "address": {"city": "Budapest", "address": "Fő utca 1"}}]}
        return {}

    monkeypatch.setattr(bs, "_api", api_existing)
    assert await bs._find_or_create_billingo_partner("k", p) == 5
    assert any(m == "PUT" and b.get("group_member_tax_number") == "12345678-4-42" for m, _p, b in calls)
    # csoport nélkül: sima adószám, nincs group mező
    p.group_tax_number = None
    calls.clear()
    monkeypatch.setattr(bs, "_api", fake_api)
    await bs._find_or_create_billingo_partner("k", p)
    body = next(b for m, _p, b in calls if m == "POST")
    assert body["taxcode"] == "12345678-4-42" and "group_member_tax_number" not in body


async def test_manager_adds_repair_option_on_external_worksheet(client, manager):
    """249a4dad: a képviselő az Ügyfél-árak ablakból maga is felvehet konstrukciót a KSZ
    munkalapra (a vezetői PUT a teljes listát menti, ügyfél-árral és külsős költséggel)."""
    _, mgr = manager
    from datetime import date

    from tests.conftest import make_employee_record, make_user

    user, _h = await make_user(email="kulsos@example.com", role="employee")
    emp = await make_employee_record(user)
    res = await client.post("/api/tasks", json={"title": "Szerviz — Philips", "employee_id": str(emp.id), "due_date": date.today().isoformat()}, headers=mgr)
    assert res.status_code == 201, res.text
    tid = res.json()["id"]
    res = await client.put(f"/api/tasks/{tid}/worksheet", json={
        "work_description": "", "works": [],
        "repair_options": [{"name": "Szivattyú csere", "cost_net": 18000, "price_net": 32000}],
        "materials": [],
    }, headers=mgr)
    assert res.status_code == 200, res.text
    ws = res.json()
    assert ws["repair_options"][0]["name"] == "Szivattyú csere" and ws["repair_options"][0]["price_net"] == 32000
