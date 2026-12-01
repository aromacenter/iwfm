"""202. kör — szerkeszthető gépcímke: sablonok (beépített + saját), zárt Kártya (csak
szöveg), aktiválás → a nyomtatott címke ebből készül, előnézet PNG, próbanyomtatás."""

from __future__ import annotations


async def test_builtins_seeded_and_card_active(client, admin):
    _, adm = admin
    res = await client.get("/api/label-templates", headers=adm)
    assert res.status_code == 200, res.text
    d = res.json()
    keys = [i["builtin_key"] for i in d["items"]]
    assert keys[:3] == ["card", "band", "header"]
    card = d["items"][0]
    assert card["is_active"] and d["active_id"] == card["id"] and card["locked_layout"] is True
    assert card["layout"]["width_mm"] == 70 and any(e["id"] == "owner" for e in card["layout"]["elements"])


async def test_locked_card_accepts_text_only(client, admin):
    """A Kártya elrendezése zárt: a szöveg átmegy, a pozíció/méret NEM."""
    _, adm = admin
    card = (await client.get("/api/label-templates", headers=adm)).json()["items"][0]
    lay = card["layout"]
    for e in lay["elements"]:
        if e["id"] == "cta":
            e["text"] = "Hiba? Hívjon minket!"
            e["x"] = 20
            e["size_pt"] = 30
        if e["id"] == "code":
            e["label"] = "Gépkód"
    lay["width_mm"] = 90
    res = await client.put(f"/api/label-templates/{card['id']}", json={"layout": lay, "name": "Kártya (saját szöveg)"}, headers=adm)
    assert res.status_code == 200, res.text
    out = res.json()
    cta = next(e for e in out["layout"]["elements"] if e["id"] == "cta")
    assert cta["text"] == "Hiba? Hívjon minket!" and cta["x"] == 4 and cta["size_pt"] == 10.5
    assert next(e for e in out["layout"]["elements"] if e["id"] == "code")["label"] == "Gépkód"
    assert out["layout"]["width_mm"] == 70 and out["name"] == "Kártya (saját szöveg)"
    # visszaállítás
    res = await client.post(f"/api/label-templates/{card['id']}/reset", headers=adm)
    assert res.status_code == 200 and res.json()["name"] == "Kártya"
    assert next(e for e in res.json()["layout"]["elements"] if e["id"] == "cta")["text"].startswith("Hibabejelentés")


async def test_own_template_free_edit_activate_print_delete(client, admin, manager):
    _, adm = admin
    _, mgr = manager
    card = (await client.get("/api/label-templates", headers=adm)).json()["items"][0]
    lay = card["layout"]
    lay["width_mm"] = 60
    lay["height_mm"] = 30
    for e in lay["elements"]:
        if e["id"] == "cta":
            e["text"] = "SAJÁT FELHÍVÁS"
    res = await client.post("/api/label-templates", json={"name": "Saját 60×30", "layout": lay}, headers=adm)
    assert res.status_code == 201, res.text
    own = res.json()
    assert own["builtin_key"] is None and own["locked_layout"] is False and own["layout"]["width_mm"] == 60
    # beépített nem törölhető, saját aktív nem törölhető
    assert (await client.delete(f"/api/label-templates/{card['id']}", headers=adm)).status_code == 422
    assert (await client.post(f"/api/label-templates/{own['id']}/activate", headers=adm)).status_code == 200
    assert (await client.delete(f"/api/label-templates/{own['id']}", headers=adm)).status_code == 422
    # az aktív sablon megy a nyomtatásra: 60×30 → ^Q30 ^W60, 480×240 dot
    asset = (await client.post("/api/assets", json={"barcode": "TPL-1", "name": "Jura E8", "manufacturer": "Jura"}, headers=mgr)).json()
    res = await client.post("/api/assets/qr-labels", json={"ids": [asset["id"]], "fmt": "ezpl"}, headers=mgr)
    assert res.status_code == 200, res.text
    raw = res.content
    assert raw.startswith(b"^Q30,3\r\n^W60\r\n") and b"Q0,0,60,240\r" in raw
    # PDF is a sablon méretét kapja
    res = await client.post("/api/assets/qr-labels", json={"ids": [asset["id"]], "fmt": "small"}, headers=mgr)
    assert res.status_code == 200 and res.content.startswith(b"%PDF") and b"170.0" in res.content  # 60 mm = 170,08 pt
    # próbanyomtatás a sorba
    res = await client.post(f"/api/label-templates/{own['id']}/test-print", json={"name": "Teszt gép", "customer_owned": True}, headers=adm)
    assert res.status_code == 200 and res.json()["ok"]
    # vissza a Kártyára, saját törölhető
    assert (await client.post(f"/api/label-templates/{card['id']}/activate", headers=adm)).status_code == 200
    assert (await client.delete(f"/api/label-templates/{own['id']}", headers=adm)).status_code == 200
    assert (await client.get("/api/label-templates", headers=adm)).json()["active_id"] == card["id"]


async def test_preview_png_and_validation(client, admin, manager):
    _, adm = admin
    _, mgr = manager
    card = (await client.get("/api/label-templates", headers=adm)).json()["items"][0]
    res = await client.post("/api/label-templates/preview", json={"layout": card["layout"], "sample": {"name": "Minta", "customer_owned": True}}, headers=adm)
    assert res.status_code == 200 and res.headers["content-type"] == "image/png" and res.content.startswith(b"\x89PNG")
    # hibás elrendezés → 422; nem admin → 403
    bad = {**card["layout"], "width_mm": 5}
    assert (await client.post("/api/label-templates/preview", json={"layout": bad}, headers=adm)).status_code == 422
    assert (await client.get("/api/label-templates", headers=mgr)).status_code in (401, 403)


def test_layout_renderers_agree_on_size():
    """PDF és bitkép ugyanabból a leírásból: a bitkép mérete mm × 8, az elemek egy sorban."""
    from app.services.wfm.label_layout import BAND_LAYOUT, HEADER_LAYOUT, SAMPLE_ITEM, render_layout_image

    for lay in (BAND_LAYOUT, HEADER_LAYOUT):
        img = render_layout_image(lay, SAMPLE_ITEM)
        assert img.size == (560, 320) and img.mode == "1"
        # a jobb szél fehér (nem lóg ki szöveg)
        px = img.load()
        assert all(px[559, y] == 255 for y in range(60, 200))
