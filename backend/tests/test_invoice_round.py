"""Hibajegy-kör: számla-dátumok, adagáras sor-név, átadási tételek ajánlatnál."""

from datetime import date, timedelta

from app.api.tasks import _handover_items
from app.models import Partner, Settlement, Worksheet
from app.services.wfm.billingo_service import PORTION_LINE_NAME, settlement_due_date


def _settlement(payment_method: str, due_days=None) -> Settlement:
    s = Settlement(payment_method=payment_method)
    s.due_days = due_days
    return s


def _partner(contract_days=None, partner_days=None) -> Partner:
    p = Partner(name="Teszt")
    p.contract_payment_terms_days = contract_days
    p.payment_terms_days = partner_days
    return p


def test_cash_and_card_due_today():
    today = date.today()
    assert settlement_due_date(_settlement("cash"), _partner(30)) == today
    assert settlement_due_date(_settlement("card", due_days=15), _partner(30)) == today


def test_transfer_due_priority():
    today = date.today()
    # eseti napok > szerződés > partner > 8 nap
    assert settlement_due_date(_settlement("transfer", due_days=3), _partner(30, 20)) == today + timedelta(days=3)
    assert settlement_due_date(_settlement("transfer"), _partner(30, 20)) == today + timedelta(days=30)
    assert settlement_due_date(_settlement("transfer"), _partner(None, 20)) == today + timedelta(days=20)
    assert settlement_due_date(_settlement("transfer"), _partner()) == today + timedelta(days=8)


def test_portion_line_name_mentions_rental():
    assert PORTION_LINE_NAME.startswith("Kávéfőző gép bérleti díj")


def _ws(**kw) -> Worksheet:
    ws = Worksheet(serial="KSZ-2026-0001")
    ws.works = kw.get("works", [])
    ws.repair_options = kw.get("repair_options", [])
    ws.materials = kw.get("materials", [])
    ws.maintenance_fee = kw.get("maintenance_fee")
    ws.fee_discount = kw.get("fee_discount", False)
    ws.quote_status = kw.get("quote_status", "none")
    return ws


def test_handover_items_accepted_quote_is_all_inclusive():
    """Elfogadott ajánlatnál CSAK a kiválasztott konstrukció + karbantartási
    díj fizetendő — az alkatrészek ára nem duplázódik rá."""
    ws = _ws(
        quote_status="accepted",
        repair_options=[{"name": "Nagyjavítás", "price_net": 40000}],
        works=[{"name": "Munkadíj", "cost_net": 30000, "price_net": 35000}],
        materials=[
            {"name": "vízpumpa", "qty": "1", "price_net": 6000},
            {"name": "Darálóbetét", "qty": "1", "price_net": 10000},
        ],
        maintenance_fee=5000,
    )
    items = _handover_items(ws)
    assert [i["name"] for i in items] == ["Nagyjavítás", "Karbantartási díj"]
    assert sum(i["amount_net"] for i in items) == 45000


def test_handover_items_without_quote_keeps_itemized_prices():
    ws = _ws(
        quote_status="none",
        works=[{"name": "Munkadíj", "price_net": 12000}],
        materials=[{"name": "tömítés", "qty": "2", "price_net": 500}],
    )
    items = _handover_items(ws)
    assert sum(i["amount_net"] for i in items) == 13000


def test_handover_items_declined_survey_fee():
    """Elutasított ajánlat: a works-be került felmérési díj fizetendő."""
    ws = _ws(
        quote_status="declined",
        repair_options=[],
        works=[{"name": "Felmérési díj (a javítást az ügyfél nem kérte)", "price_net": 5000}],
        materials=[{"name": "vízpumpa", "qty": "1", "price_net": 6000}],
    )
    items = _handover_items(ws)
    assert sum(i["amount_net"] for i in items) == 11000


async def test_auto_billing_invoices_on_save(client, manager, monkeypatch):
    """Szerződéses automata számlázás: a mentett elszámolás azonnal számlázódik."""
    from datetime import date as _date

    from tests.test_consignment import make_product

    _, mgr = manager
    partner = (
        await client.post("/api/partners", json={"name": "Diktálós Kft"}, headers=mgr)
    ).json()
    coffee = await make_product(client, mgr, price_per_portion=120.0, grams_per_portion=7)
    await client.post(
        f"/api/partners/{partner['id']}/stock/replenish",
        json={"product_id": coffee["id"], "quantity": 2.0},
        headers=mgr,
    )
    res = await client.post(
        f"/api/partners/{partner['id']}/contracts",
        json={"valid_from": str(_date.today()), "auto_billing": True},
        headers=mgr,
    )
    assert res.status_code == 201, res.text
    assert res.json()["auto_billing"] is True

    async def fake_invoice(db, settlement, p):
        return "DOC-1", "invoice", _date.today()

    from app.services.wfm import invoicing

    monkeypatch.setattr(invoicing, "create_invoice_for_settlement", fake_invoice)
    saved = await client.post(
        "/api/settlements",
        json={"partner_id": partner["id"], "payment_method": "cash",
              "lines": [{"product_id": coffee["id"], "physical_qty": 1.0,
                          "counter_portions": 100}]},
        headers=mgr,
    )
    assert saved.status_code == 201, saved.text
    body = saved.json()
    assert body["invoiced"] is True
    assert body["billingo_status"] == "invoice"


async def test_auto_billing_best_effort_without_provider(client, manager):
    """Az automata számlázás minden mentésnél fut, de számlázó nélkül a
    mentés akkor is érvényes marad (invoiced=False, státusz: error)."""
    from tests.test_consignment import make_product

    _, mgr = manager
    partner = (
        await client.post("/api/partners", json={"name": "Sima Bolt"}, headers=mgr)
    ).json()
    coffee = await make_product(client, mgr, price_per_portion=100.0, grams_per_portion=7)
    await client.post(
        f"/api/partners/{partner['id']}/stock/replenish",
        json={"product_id": coffee["id"], "quantity": 1.0},
        headers=mgr,
    )
    saved = await client.post(
        "/api/settlements",
        json={"partner_id": partner["id"], "payment_method": "cash",
              "lines": [{"product_id": coffee["id"], "physical_qty": 0.5}]},
        headers=mgr,
    )
    assert saved.status_code == 201, saved.text
    assert saved.json()["invoiced"] is False
    assert saved.json()["billingo_status"] == "error"


async def test_auto_billing_all_settlements(client, manager, monkeypatch):
    """Szerződéses kapcsoló NÉLKÜL is automatikusan számláz a mentés."""
    from datetime import date as _date

    from tests.test_consignment import make_product

    _, mgr = manager
    partner = (
        await client.post("/api/partners", json={"name": "Auto Bolt"}, headers=mgr)
    ).json()
    coffee = await make_product(client, mgr, price_per_portion=100.0, grams_per_portion=7)
    await client.post(
        f"/api/partners/{partner['id']}/stock/replenish",
        json={"product_id": coffee["id"], "quantity": 1.0},
        headers=mgr,
    )

    async def fake_invoice(db, settlement, p):
        return "DOC-2", "invoice", _date.today()

    from app.services.wfm import invoicing

    monkeypatch.setattr(invoicing, "create_invoice_for_settlement", fake_invoice)
    saved = await client.post(
        "/api/settlements",
        json={"partner_id": partner["id"], "payment_method": "cod",
              "lines": [{"product_id": coffee["id"], "physical_qty": 0.5}]},
        headers=mgr,
    )
    assert saved.status_code == 201, saved.text
    body = saved.json()
    assert body["invoiced"] is True
    # utánvét: azonnal fizetett státusz
    assert body["payment_status"] == "paid"


async def test_invoice_norma_zero_coffee_line(client, manager):
    """Számlára kerülő norma: az átadott kávé 0 Ft-os sorként is rögzül."""
    from datetime import date as _date

    from tests.test_consignment import make_product

    _, mgr = manager
    partner = (
        await client.post("/api/partners", json={"name": "Normás Bolt"}, headers=mgr)
    ).json()
    coffee = await make_product(client, mgr, price_per_portion=100.0, grams_per_portion=7)
    res = await client.post(
        f"/api/partners/{partner['id']}/contracts",
        json={"valid_from": str(_date.today()), "invoice_norma": 80},
        headers=mgr,
    )
    assert res.status_code == 201, res.text
    assert res.json()["invoice_norma"] == 80

    saved = await client.post(
        "/api/settlements",
        json={"partner_id": partner["id"], "payment_method": "cash",
              "lines": [],
              "handovers": [{"product_id": coffee["id"], "quantity": 4.0}]},
        headers=mgr,
    )
    assert saved.status_code == 201, saved.text
    lines = saved.json()["lines"]
    zero = next(
        (x for x in lines if "utólagos adagelszámolásra átadva" in x["product_name"]),
        None,
    )
    assert zero is not None, lines
    assert zero["amount_net"] == 0.0
    assert abs(zero["portions"] - 4.0) < 0.01
    # a vegosszegbe NEM szamit bele
    assert saved.json()["total_net"] == 0.0


async def test_pooled_coffee_stock_merges(client, manager):
    """Közös kávékészlet: az előző mennyiség az összes kávé összege, mentés
    után a maradék a pool-sor termékére olvad össze."""
    from tests.test_consignment import make_product

    _, mgr = manager
    partner = (
        await client.post("/api/partners", json={"name": "Pool Bolt"}, headers=mgr)
    ).json()
    a = await make_product(client, mgr, name="Kávé A", price_per_portion=100.0, grams_per_portion=10)
    b = await make_product(client, mgr, name="Kávé B", price_per_portion=100.0, grams_per_portion=10)
    for pid, qty in ((a["id"], 3.0), (b["id"], 2.0)):
        await client.post(
            f"/api/partners/{partner['id']}/stock/replenish",
            json={"product_id": pid, "quantity": qty},
            headers=mgr,
        )
    # pool-elszamolas az A termeken: osszkeszlet 5 kg, leltar 4 kg -> 1 kg fogyas
    saved = await client.post(
        "/api/settlements",
        json={"partner_id": partner["id"], "payment_method": "cash",
              "lines": [{"product_id": a["id"], "physical_qty": 4.0, "pooled": True}]},
        headers=mgr,
    )
    assert saved.status_code == 201, saved.text
    line = saved.json()["lines"][0]
    assert abs(line["previous_qty"] - 5.0) < 0.01
    assert abs(line["consumed_qty"] - 1.0) < 0.01
    # keszlet: A = 4.0 (osszevonva), B = 0
    stock = (await client.get(f"/api/partners/{partner['id']}/stock", headers=mgr)).json()
    by_pid = {s["product_id"]: s["quantity"] for s in stock}
    assert abs(by_pid[a["id"]] - 4.0) < 0.01
    assert abs(by_pid.get(b["id"], 0.0)) < 0.01


async def test_counter_report_prefills_context(client, manager):
    """A QR-oldali bejelentés előtölti az elszámolás-kontextust."""
    import uuid as _uuid

    from sqlalchemy import select as _select

    import app.db as app_db
    from app.models import Asset

    _, mgr = manager
    partner = (
        await client.post("/api/partners", json={"name": "Diktáló Bt"}, headers=mgr)
    ).json()
    asset = (
        await client.post(
            "/api/assets",
            json={"barcode": "RPT-1", "name": "Teszt Gép", "counter": 100},
            headers=mgr,
        )
    ).json()
    await client.post(
        f"/api/assets/{asset['id']}/deploy", json={"partner_id": partner["id"]},
        headers=mgr,
    )
    # QR-token a címke-generálással jön létre
    res = await client.get(f"/api/assets/{asset['id']}/qr-label", headers=mgr)
    assert res.status_code == 200
    factory = app_db.get_session_factory()
    async with factory() as session:
        token = (
            await session.execute(
                _select(Asset.qr_token).where(Asset.id == _uuid.UUID(asset["id"]))
            )
        ).scalar_one()

    res = await client.post(
        f"/api/support/{token}/counter",
        json={"counter": 180, "reporter_name": "Fodrász Olivér"},
    )
    assert res.status_code == 200, res.text

    ctx = (
        await client.get(
            f"/api/partners/{partner['id']}/settlement-context", headers=mgr
        )
    ).json()
    m = next(x for x in ctx["machines"] if x["barcode"] == "RPT-1")
    assert m["reported_counters"] == [180]
    assert m["reported_by"] == "Fodrász Olivér"


async def test_customer_cannot_settle_but_can_sell(client, manager):
    """Ügyfél (nincs kihelyezett gép): leltáros/gépes elszámolás tiltva,
    azonnali értékesítés (csak átadás) megy."""
    from tests.test_consignment import make_product

    _, mgr = manager
    partner = (
        await client.post("/api/partners", json={"name": "Csak Ügyfél"}, headers=mgr)
    ).json()
    coffee = await make_product(client, mgr, price_per_portion=100.0, grams_per_portion=10)
    cream = await make_product(
        client, mgr, name="Tejszín2", price_per_portion=200.0, unit="db",
        is_consignment=False,
    )
    denied = await client.post(
        "/api/settlements",
        json={"partner_id": partner["id"], "payment_method": "cash",
              "lines": [{"product_id": coffee["id"], "physical_qty": 0.5}]},
        headers=mgr,
    )
    assert denied.status_code == 422
    assert denied.json()["detail"]["code"] == "settlement.customer_only"

    ok = await client.post(
        "/api/settlements",
        json={"partner_id": partner["id"], "payment_method": "cash",
              "lines": [], "machines": [],
              "handovers": [{"product_id": cream["id"], "quantity": 2}]},
        headers=mgr,
    )
    assert ok.status_code == 201, ok.text


async def test_cash_transfer_flow(client, manager, admin):
    """Pénz-átadás: függő → a címzett elfogadja → az egyenlegekben mozog."""
    _, mgr = manager
    _, adm = admin
    me = (await client.get("/api/auth/me", headers=mgr)).json()
    other = (await client.get("/api/auth/me", headers=adm)).json()
    created = await client.post(
        "/api/stats/cash/transfer",
        json={"to_user_id": other["id"], "amount": 5000, "note": "napi kassza"},
        headers=mgr,
    )
    assert created.status_code == 201, created.text
    tid = created.json()["id"]
    # idegen nem dönthet — a feladó sem
    deny = await client.post(f"/api/stats/cash/transfers/{tid}/decide?accept=true", headers=mgr)
    assert deny.status_code == 403
    acc = await client.post(f"/api/stats/cash/transfers/{tid}/decide?accept=true", headers=adm)
    assert acc.status_code == 200, acc.text
    # Admin címzettnél a leadás végállomás: nem növeli a saját kasszáját (b5a36526)
    reg = (await client.get("/api/stats/cash/me", headers=adm)).json()
    assert reg["transfers_in"] == 0
    reg2 = (await client.get("/api/stats/cash/me", headers=mgr)).json()
    assert reg2["transfers_out"] == 5000
    del me
