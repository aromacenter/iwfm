"""208. kör — x-presso jegyek (2026-12-11/12):
- a53cc3dd: ajánlat-küldésnél a visszautasított címzett (elgépelt domain) NEM
  „SMTP-hiba”, hanem a címet nevezi meg;
- 0c251826: egy átvételhez nem készülhet két munkalap;
- cf60ee6a: azonos nevű + telefonú ügyfél-partner nem duplázódik;
- 2d2aea9c: számlázási partner a munkalapon — az átadási számla arra megy."""
from __future__ import annotations

import pytest


async def _external_task(client, mgr, title="Javítás — Impressa J5"):
    emp = (await client.get("/api/employees", headers=mgr)).json()
    if not emp:
        from tests.conftest import make_employee_record, make_user

        u, _ = await make_user(email="szerelo208@example.com", role="employee")
        await make_employee_record(u)
        emp = (await client.get("/api/employees", headers=mgr)).json()
    res = await client.post("/api/tasks", json={
        "title": title, "employee_id": emp[0]["id"], "due_date": "2026-12-15",
        "external_service": True, "client_name": "Dr. Minta Éva",
    }, headers=mgr)
    assert res.status_code == 201, res.text
    return res.json()


@pytest.mark.anyio
async def test_intake_cannot_get_second_worksheet(client, admin, manager):
    from tests.conftest import make_employee_record

    mgr_user, mgr = manager
    await make_employee_record(mgr_user)
    asset = (await client.post("/api/assets", json={
        "barcode": "GEP-INT1", "name": "Jura J5", "counter": 10, "customer_owned": True,
    }, headers=mgr)).json()
    res = await client.post("/api/intakes", json={
        "asset_id": asset["id"], "client_name": "Dr. Minta Éva", "client_phone": "+36301234567",
        "client_email": "minta@example.com", "faults": "daráló", "counter": 1200,
    }, headers=mgr)
    assert res.status_code == 201, res.text
    intake = res.json()
    first = await client.post(f"/api/intakes/{intake['id']}/worksheet", headers=mgr)
    assert first.status_code == 200, first.text
    emp = (await client.get("/api/employees", headers=mgr)).json()
    again = await client.post("/api/tasks", json={
        "title": "Javítás — Jura J5", "employee_id": emp[0]["id"], "due_date": "2026-12-15",
        "external_service": True, "intake_id": intake["id"],
    }, headers=mgr)
    assert again.status_code == 409, again.text
    assert again.json()["detail"]["code"] == "tasks.intake_has_task"
    assert again.json()["detail"]["task_id"] == first.json()["id"]
    rows = (await client.get("/api/intakes", headers=mgr)).json()
    row = next(r for r in rows if r["id"] == intake["id"])
    assert row["task_id"] == first.json()["id"]


@pytest.mark.anyio
async def test_quote_refused_recipient_names_the_address(client, admin, manager, monkeypatch):
    import app.api.tasks as tasks_mod
    from app.services.wfm.email_service import EmailRecipientsRefused, SmtpConfig

    _, mgr = manager
    task = await _external_task(client, mgr)
    res = await client.put(f"/api/tasks/{task['id']}/worksheet", json={
        "work_description": "x", "works": [], "materials": [],
        "repair_options": [{"name": "Daráló csere", "cost_net": 20000, "price_net": 36000}],
    }, headers=mgr)
    assert res.status_code == 200, res.text

    async def fake_smtp(db):
        return SmtpConfig(host="smtp.example.com", port=587, username=None, password=None,
                          from_address="szerviz@example.com", use_tls=True)

    async def refusing_send(config, to, subject, body, attachments=None, html=None, raise_refused=False):
        if raise_refused:
            raise EmailRecipientsRefused(["haziorvos@hmail.com"])
        return False

    monkeypatch.setattr(tasks_mod, "load_smtp_config", fake_smtp)
    monkeypatch.setattr(tasks_mod, "send_email", refusing_send)
    res = await client.post(f"/api/tasks/{task['id']}/worksheet/send-quote",
                            json={"to": "haziorvos@hmail.com"}, headers=mgr)
    assert res.status_code == 502, res.text
    detail = res.json()["detail"]
    assert detail["code"] == "settings.email_recipient_refused"
    assert "hmail.com" in detail["message"]
    assert detail["addresses"] == ["haziorvos@hmail.com"]


@pytest.mark.anyio
async def test_partner_not_duplicated_with_same_name_and_phone(client, admin, manager):
    _, mgr = manager
    body = {"name": "Dr. Sléder Éva", "contact_phone": "+36301112233", "contact_email": "sleder@example.com"}
    a = await client.post("/api/partners", json=body, headers=mgr)
    b = await client.post("/api/partners", json=body, headers=mgr)
    assert a.status_code == 201 and b.status_code == 201
    assert a.json()["id"] == b.json()["id"]
    # más telefon + más e-mail → valóban új partner
    c = await client.post("/api/partners", json={"name": "Dr. Sléder Éva", "contact_phone": "+36309998877"}, headers=mgr)
    assert c.json()["id"] != a.json()["id"]


@pytest.mark.anyio
async def test_billing_partner_on_worksheet_drives_the_invoice(client, admin, manager, monkeypatch):
    from app.services.wfm import invoicing

    _, mgr = manager
    company = (await client.post("/api/partners", json={
        "name": "Expert Med Hungary Kft", "tax_number": "12345678-2-41", "contact_email": "iroda@expertmed.example",
    }, headers=mgr)).json()
    task = await _external_task(client, mgr)
    res = await client.put(f"/api/tasks/{task['id']}/worksheet", json={
        "work_description": "x", "materials": [], "repair_options": [],
        "works": [{"name": "Daráló csere", "cost_net": 20000, "price_net": 36000}],
        "billing_partner_id": company["id"],
    }, headers=mgr)
    assert res.status_code == 200, res.text
    ws = (await client.get(f"/api/tasks/{task['id']}/worksheet", headers=mgr)).json()
    assert ws["billing_partner_id"] == company["id"]
    assert ws["billing_partner_name"] == "Expert Med Hungary Kft"
    assert ws["suggested_email"] == "iroda@expertmed.example"

    seen: dict = {}

    async def fake_invoice(db, partner, **kw):
        seen["partner"] = partner.name
        seen["tax"] = partner.tax_number
        return "DOC-1", "billingo"

    async def fake_send(db, document_id, emails, company=None):
        seen["emails"] = emails

    monkeypatch.setattr(invoicing, "create_handover_invoice", fake_invoice)
    monkeypatch.setattr(invoicing, "send_invoice_email", fake_send)
    res = await client.post(f"/api/tasks/{task['id']}/handover",
                            json={"payment_method": "cash", "counter": 5}, headers=admin[1])
    assert res.status_code == 200, res.text
    assert seen["partner"] == "Expert Med Hungary Kft"
    assert seen["tax"] == "12345678-2-41"
    assert seen["emails"] == ["iroda@expertmed.example"]

    # törlés: üres érték → nincs számlázási partner
    res = await client.put(f"/api/tasks/{task['id']}/worksheet", json={
        "work_description": "x", "materials": [], "repair_options": [], "works": [], "billing_partner_id": "",
    }, headers=mgr)
    assert res.status_code == 200, res.text
    ws = (await client.get(f"/api/tasks/{task['id']}/worksheet", headers=mgr)).json()
    assert ws["billing_partner_id"] is None
