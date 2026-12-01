"""200. kör: gépcímke 70×40 — Godex EZPL és PDF az új elrendezéssel, a Beállítások
label_size kapcsolója (alap 70x40, régi 51x25 választható), ügyfél gépén nincs tulajdon-sáv."""

from __future__ import annotations


def _item(**kw):
    base = {"url": "https://program.x-presso.hu/s/ABCDEFGHIJKLMNOPQRSTUVWX", "name": "Jura X8 Platinum", "barcode": "12345678901",
            "serial_number": "SN-1", "phone": "+36 30 123 4567", "customer_owned": False, "rented": False, "size": "70x40"}
    base.update(kw)
    return base


def test_ezpl_70x40_layout():
    from app.services.wfm.qr_label import build_qr_labels_ezpl

    ezp = build_qr_labels_ezpl([_item()]).decode("ascii")
    assert "^Q40,3" in ezp and "^W70" in ezp and "^Q25,3" not in ezp
    assert "AC,28,30,1,2,0,0,Jura X8 Platinum" in ezp and "Kod: 12345678901" in ezp and "Ugyelet: +36301234567" in ezp
    assert "Hibabejelentes, rendeles? Olvassa be a QR-t" in ezp and "->" not in ezp
    assert "X-PRESSO COFFEE KFT. TULAJDONA" in ezp and "R32,262,528,308,6,6" in ezp
    # ügyfél saját gépe: nincs tulajdon-sáv, a felhívás lejjebb csúszik
    ezp2 = build_qr_labels_ezpl([_item(customer_owned=True)]).decode("ascii")
    assert "TULAJDONA" not in ezp2 and "R32,236,528,284,3,3" in ezp2
    # régi méret továbbra is megy
    old = build_qr_labels_ezpl([_item(size="51x25")]).decode("ascii")
    assert "^Q25,3" in old and "^W51" in old and "Olvassa be a QR-t!" in old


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
