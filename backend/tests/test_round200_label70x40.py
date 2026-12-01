"""200. kör: gépcímke 70×40 — Godex EZPL és PDF az új elrendezéssel, a Beállítások
label_size kapcsolója (alap 70x40, régi 51x25 választható), ügyfél gépén nincs tulajdon-sáv."""

from __future__ import annotations


def _item(**kw):
    base = {"url": "https://program.x-presso.hu/s/ABCDEFGHIJKLMNOPQRSTUVWX", "name": "Jura X8 Platinum", "barcode": "12345678901",
            "serial_number": "SN-1", "phone": "+36 30 123 4567", "customer_owned": False, "rented": False, "size": "70x40"}
    base.update(kw)
    return base


def test_ezpl_70x40_layout():
    """Szöveges (tartalék) EZPL — a v4 előtti ügynöknek."""
    from app.services.wfm.qr_label import build_qr_labels_ezpl

    ezp = build_qr_labels_ezpl([_item()], binary=False).decode("ascii")
    assert "^Q40,3" in ezp and "^W70" in ezp and "^Q25,3" not in ezp
    assert "AC,28,30,1,2,0,0,Jura X8 Platinum" in ezp and "Kod: 12345678901" in ezp and "Ugyelet: +36301234567" in ezp
    assert "Hibabejelentes, rendeles? Olvassa be a QR-t" in ezp and "->" not in ezp
    assert "X-PRESSO COFFEE KFT. TULAJDONA" in ezp and "R32,262,528,308,6,6" in ezp
    # ügyfél saját gépe: nincs tulajdon-sáv, a felhívás lejjebb csúszik
    ezp2 = build_qr_labels_ezpl([_item(customer_owned=True)], binary=False).decode("ascii")
    assert "TULAJDONA" not in ezp2 and "R32,236,528,284,3,3" in ezp2
    # régi méret továbbra is megy
    old = build_qr_labels_ezpl([_item(size="51x25")]).decode("ascii")
    assert "^Q25,3" in old and "^W51" in old and "Olvassa be a QR-t!" in old


def test_ezpl_70x40_bitmap():
    """Bitképes EZPL: Q minta-parancs 70 bájt × 320 sor, ékezetes szöveg a képen, 1 = fekete."""
    from app.services.wfm.qr_label import build_qr_labels_ezpl, render_label_70x40_image

    img = render_label_70x40_image(_item(name="Jura X8 Platinum"))
    assert img.size == (560, 320) and img.mode == "1"
    px = img.load()
    assert px[1, 1] == 255  # sarok: fehér
    assert px[280, 290] == 0  # tulajdon-sáv: fekete
    assert px[280, 12] == 0  # a felső keretvonal (1,2 mm-nél, 5 dot vastag)
    raw = build_qr_labels_ezpl([_item(), _item(customer_owned=True)])
    # a driver formátuma: CRLF parancsok, „Q0,0,70,320” + CR, nyers sorok, CRLF + E
    assert raw.count(b"\r\n^L\r\nQ0,0,70,320\r") == 2
    head, _, rest = raw.partition(b"Q0,0,70,320\r")
    assert b"^Q40,3\r\n^W70\r\n" in head
    assert rest[70 * 320: 70 * 320 + 5] == b"\r\nE\r\n"
    assert len(raw) == 2 * (len(head) + len(b"Q0,0,70,320\r") + 70 * 320 + 5)
    # vegyes lista: a bitképek elöl, a régi 51×25 szöveges EZPL a végén
    mixed = build_qr_labels_ezpl([_item(), _item(size="51x25")])
    assert mixed.endswith(b"E\n") and b"^Q25,3" in mixed and mixed.startswith(b"^Q40,3")
    # ügyfél gépén nincs sáv: a sáv helye fehér
    img2 = render_label_70x40_image(_item(customer_owned=True))
    assert img2.load()[280, 290] == 255


async def test_print_queue_binary_for_agent_v4(client, admin, manager):
    """v4-es ügynöknél a 70×40 címke ezpl_b64 feladatként megy, v3-nál szöveges EZPL."""
    import base64

    _, adm = admin
    _, mgr = manager
    asset = (await client.post("/api/assets", json={"barcode": "PRN-B64", "name": "Jura Giga X8", "manufacturer": "Jura"}, headers=mgr)).json()
    key = (await client.post("/api/print-jobs/agent-key", headers=adm)).json()["key"]
    # v3 jelentkezik be → szöveges
    await client.get("/api/print-agent/jobs", headers={"X-Agent-Key": key, "X-Agent-Version": "3"})
    await client.post("/api/print-jobs", json={"ids": [asset["id"]]}, headers=mgr)
    jobs = (await client.get("/api/print-agent/jobs", headers={"X-Agent-Key": key, "X-Agent-Version": "4"})).json()["jobs"]
    assert jobs[-1]["kind"] == "qr_label" and "^Q40,3" in jobs[-1]["payload"]
    # most már v4 → bitkép base64-ben
    await client.post("/api/print-jobs", json={"ids": [asset["id"]]}, headers=mgr)
    jobs = (await client.get("/api/print-agent/jobs", headers={"X-Agent-Key": key, "X-Agent-Version": "4"})).json()["jobs"]
    job = jobs[-1]
    assert job["kind"] == "ezpl_b64"
    raw = base64.b64decode(job["payload"])
    assert raw.startswith(b"^Q40,3") and b"Q0,0,70,320\r" in raw and raw.endswith(b"\r\nE\r\n")


def test_pdf_70x40_and_51x25():
    from app.services.wfm.qr_label import build_qr_labels_small_pdf

    pdf = build_qr_labels_small_pdf([_item(), _item(customer_owned=True)])
    assert pdf.startswith(b"%PDF") and b"/MediaBox [0 0 198.4" in pdf.replace(b"\n", b"") or b"198.42" in pdf
    old = build_qr_labels_small_pdf([_item(size="51x25")])
    assert old.startswith(b"%PDF") and b"144.5" in old  # 51 mm = 144.57 pt


async def test_label_size_setting(client, admin):
    _, adm = admin
    res = await client.get("/api/settings/worksheet", headers=adm)
    assert res.status_code == 200 and res.json()["label_size"] == "70x40"
    body = {k: v for k, v in res.json().items() if k in ("accent_color", "show_materials", "show_hours", "show_client_signature", "show_comments", "photo_policy", "photo_min")}
    res = await client.put("/api/settings/worksheet", json={**body, "label_size": "51x25"}, headers=adm)
    assert res.status_code == 200, res.text
    assert res.json()["label_size"] == "51x25"
    res = await client.put("/api/settings/worksheet", json={**body, "label_size": "80x50"}, headers=adm)
    assert res.status_code == 422
