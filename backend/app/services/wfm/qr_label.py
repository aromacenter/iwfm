"""Gép QR-címkék (reportlab).

Címkénként: QR-kód (a nyilvános támogatási oldal URL-je), a gép típusa,
vonalkódja (gép kód), gyári száma és a tulajdonos-felirat. A partner neve
SZÁNDÉKOSAN nincs rajta — gépcserénél így nem kell matricát cserélni.

Két formátum:
- A4 ív: 2×4 címke (105 × 74,25 mm), sima papírra / öntapadós ívre
- 51 × 25 mm: címkenyomtatóra (VOID címke), címkénként egy oldal
"""

from __future__ import annotations

import io

from reportlab.graphics import renderPDF
from reportlab.graphics.barcode.qr import QrCodeWidget
from reportlab.graphics.shapes import Drawing
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas as pdf_canvas

from app.services.wfm.worksheet_pdf import _FONT_CANDIDATES, FONT, FONT_BOLD

LABEL_W = 105 * mm
LABEL_H = 74.25 * mm
COLS = 2
ROWS = 4

OWNER_TEXT = "X-Presso Coffee Kft tulajdona"
# 200. kör: 70×40 mm „Kártya” elrendezés — a felhívás hangsúlyos, a tulajdon-felirat sávban
OWNER_TEXT_CAPS = "X-PRESSO COFFEE KFT. TULAJDONA"
CTA_TEXT = "Hibabejelentés, rendelés? Olvassa be a QR-t"
LABEL_70_W = 70 * mm
LABEL_70_H = 40 * mm


def _draw_qr(c: pdf_canvas.Canvas, url: str, x: float, y: float, size: float) -> None:
    widget = QrCodeWidget(url)
    bounds = widget.getBounds()
    w = bounds[2] - bounds[0]
    h = bounds[3] - bounds[1]
    drawing = Drawing(size, size, transform=[size / w, 0, 0, size / h, 0, 0])
    drawing.add(widget)
    renderPDF.draw(drawing, c, x, y)


def _draw_label(c: pdf_canvas.Canvas, item: dict, x: float, y: float) -> None:
    """Egy címke rajzolása; (x, y) a címke bal alsó sarka."""
    pad = 5 * mm
    qr_size = 44 * mm
    # keret (halvány, segít a vágásnál)
    c.setStrokeColorRGB(0.85, 0.87, 0.9)
    c.setLineWidth(0.5)
    c.rect(x, y, LABEL_W, LABEL_H)

    _draw_qr(c, item["url"], x + pad, y + LABEL_H - pad - qr_size, qr_size)

    text_x = x + pad + qr_size + 4 * mm
    text_y = y + LABEL_H - pad - 6 * mm
    c.setFillColorRGB(0, 0, 0)
    c.setFont(FONT_BOLD, 11)
    name = str(item.get("name") or "")[:26]
    c.drawString(text_x, text_y, name)
    c.setFont(FONT, 9)
    text_y -= 6 * mm
    c.drawString(text_x, text_y, f"Kód: {item.get('barcode') or '—'}")
    text_y -= 5 * mm
    if item.get("phone"):
        c.drawString(text_x, text_y, f"Ügyelet: {str(item['phone'])[:20]}")
    elif item.get("serial_number"):
        c.drawString(text_x, text_y, f"Gyári szám: {str(item['serial_number'])[:20]}")
        text_y -= 5 * mm
    if not item.get("customer_owned") and not item.get("rented"):
        c.setFillColorRGB(0.35, 0.4, 0.5)
        c.drawString(text_x, text_y, OWNER_TEXT)
        c.setFillColorRGB(0, 0, 0)

    # alsó sáv: felszólítás + a QR-oldal funkciói (link nélkül)
    c.setFont(FONT_BOLD, 10.5)
    c.drawString(x + pad, y + 15 * mm, "Olvassa be a QR-kódot a telefonjával!")
    c.setFont(FONT, 8)
    c.setFillColorRGB(0.3, 0.35, 0.45)
    c.drawString(x + pad, y + 10 * mm, "Hibabejelentés fotóval  ·  Azonnali segítség a géphez")
    c.drawString(x + pad, y + 5.5 * mm, "Kávérendelés  ·  Számláló-állás bejelentése")
    c.setFillColorRGB(0, 0, 0)


SMALL_W = 51 * mm
SMALL_H = 25 * mm


def _draw_small_label(c: pdf_canvas.Canvas, item: dict) -> None:
    """51 × 25 mm-es címke (címkenyomtató, VOID címke): QR balra, mellette a
    gép típusa, kódja és a tulajdonos-felirat."""
    pad = 1.5 * mm
    qr_size = SMALL_H - 2 * pad  # ~22 mm
    _draw_qr(c, item["url"], pad, pad, qr_size)

    text_x = pad + qr_size + 2 * mm
    max_w = SMALL_W - text_x - pad
    c.setFillColorRGB(0, 0, 0)
    c.setFont(FONT_BOLD, 8)
    name = str(item.get("name") or "")
    while name and c.stringWidth(name, FONT_BOLD, 8) > max_w:
        name = name[:-1]
    c.drawString(text_x, SMALL_H - pad - 3 * mm, name)
    c.setFont(FONT, 7)
    c.drawString(text_x, SMALL_H - pad - 6.8 * mm, f"Kód: {item.get('barcode') or '—'}")
    if item.get("phone"):
        c.drawString(text_x, SMALL_H - pad - 10.2 * mm, f"Ügyelet: {str(item['phone'])[:16]}")
    elif item.get("serial_number"):
        c.drawString(text_x, SMALL_H - pad - 10.2 * mm, f"Gy.sz.: {str(item['serial_number'])[:16]}")
    c.setFont(FONT, 6.5)
    c.setFillColorRGB(0.3, 0.35, 0.45)
    # Ügyfél behozott gépén nincs tulajdon-felirat
    if not item.get("customer_owned") and not item.get("rented"):
        c.drawString(text_x, pad + 4.8 * mm, OWNER_TEXT)
    c.drawString(text_x, pad + 1.5 * mm, "Olvassa be a QR-kódot!")
    c.setFillColorRGB(0, 0, 0)


def _fit_font(c: pdf_canvas.Canvas, text: str, font: str, size: float, max_w: float, min_size: float = 5.0) -> float:
    """A betűméret csökkentése, amíg a szöveg belefér (nem tördelünk)."""
    while size > min_size and c.stringWidth(text, font, size) > max_w:
        size -= 0.5
    return size


def _item_layout(item: dict) -> dict | None:
    """202. kör: a tétel elrendezése (aktív sablon) — nélküle a beépített „Kártya”."""
    return item.get("layout")


def _item_size_mm(item: dict) -> tuple[int, int]:
    from app.services.wfm.label_layout import layout_size_mm

    return layout_size_mm(_item_layout(item))


def _draw_label_70x40(c: pdf_canvas.Canvas, item: dict) -> None:
    """Címkenyomtatós címke a tétel elrendezéséből (202. kör: szerkeszthető sablon;
    alapból a 70 × 40 mm „Kártya”: gépnév nagyban, kód, ügyelet; QR jobbra fent;
    keretes felhívás; alul fekete tulajdon-sáv — ügyfél gépénél elmarad)."""
    from app.services.wfm.label_layout import render_layout_pdf

    render_layout_pdf(c, _item_layout(item), item)


def _draw_label_70x40_legacy(c: pdf_canvas.Canvas, item: dict) -> None:
    """A 200. kör fix „Kártya” rajzolása (referencia; a sablonos változat ugyanezt adja)."""
    W, H = LABEL_70_W, LABEL_70_H
    def y_(top_mm: float) -> float:  # felülről mért mm → reportlab y
        return H - top_mm * mm
    c.setFillColorRGB(0, 0, 0)
    c.setStrokeColorRGB(0, 0, 0)
    c.setLineWidth(0.7 * mm * 0.5)
    c.roundRect(1.2 * mm, 1.2 * mm, W - 2.4 * mm, H - 2.4 * mm, 3 * mm, stroke=1, fill=0)
    text_w = 38 * mm  # a QR 43,5 mm-nél kezdődik
    name = str(item.get("name") or "")
    size = _fit_font(c, name, FONT_BOLD, 15, text_w, 6.5)
    c.setFont(FONT_BOLD, size)
    c.drawString(4 * mm, y_(9.8), name)
    c.setFont(FONT_BOLD, 11)
    c.drawString(4 * mm, y_(16.6), "Kód")
    c.setFont(FONT, 11)
    c.drawString(4 * mm + c.stringWidth("Kód ", FONT_BOLD, 11), y_(16.6), str(item.get("barcode") or "—"))
    if item.get("phone"):
        lab, val = "Ügyelet", str(item["phone"])
    elif item.get("serial_number"):
        lab, val = "Gy.sz.", str(item["serial_number"])
    else:
        lab, val = "", ""
    if lab:
        size = _fit_font(c, f"{lab} {val}", FONT, 9.5, text_w, 6)
        c.setFont(FONT_BOLD, size)
        c.drawString(4 * mm, y_(22.8), lab)
        c.setFont(FONT, size)
        c.drawString(4 * mm + c.stringWidth(lab + " ", FONT_BOLD, size), y_(22.8), val)
    qr = 22.5 * mm
    _draw_qr(c, item["url"], 43.5 * mm, y_(2.8 + 22.5), qr)
    owner = not item.get("customer_owned") and not item.get("rented")
    cta_top = 26.2 if owner else 29.6
    c.setLineWidth(0.6 * mm * 0.5)
    c.roundRect(4 * mm, y_(cta_top + 6.2), 62 * mm, 6.2 * mm, 1.6 * mm, stroke=1, fill=0)
    size = _fit_font(c, CTA_TEXT, FONT_BOLD, 10.5, 58 * mm, 6)
    c.setFont(FONT_BOLD, size)
    c.drawCentredString(W / 2, y_(cta_top + 4.5), CTA_TEXT)
    if owner:
        c.setFillColorRGB(0, 0, 0)
        c.roundRect(4 * mm, y_(38.8), 62 * mm, 5.8 * mm, 2.9 * mm, stroke=0, fill=1)
        size = _fit_font(c, OWNER_TEXT_CAPS, FONT_BOLD, 9.5, 54 * mm, 6)
        c.setFillColorRGB(1, 1, 1)
        c.setFont(FONT_BOLD, size)
        c.drawCentredString(W / 2, y_(37.1), OWNER_TEXT_CAPS)
        c.setFillColorRGB(0, 0, 0)


def _draw_label_70x40_scaled(c: pdf_canvas.Canvas, item: dict, x: float, y: float, cell_w: float, cell_h: float) -> None:
    """A 70×40 „Kártya” egy nagyobb cellába (A4-ív) illesztve: egyenletes nagyítás, középre."""
    w_mm, h_mm = _item_size_mm(item)
    lw, lh = w_mm * mm, h_mm * mm
    k = min((cell_w - 8 * mm) / lw, (cell_h - 8 * mm) / lh)
    off_x = x + (cell_w - lw * k) / 2
    off_y = y + (cell_h - lh * k) / 2
    c.saveState()
    c.setStrokeColorRGB(0.8, 0.8, 0.8)
    c.setLineWidth(0.3)
    c.rect(x, y, cell_w, cell_h, stroke=1, fill=0)  # vágóvonal
    c.translate(off_x, off_y)
    c.scale(k, k)
    _draw_label_70x40(c, item)
    c.restoreState()


def build_qr_labels_small_pdf(items: list[dict]) -> bytes:
    """Címkenyomtatós címkék — címkénként egy PDF-oldal. A méret a tételek `size`
    mezőjéből jön (Beállítások): 70x40 (alap, „Kártya”) vagy 51x25 (régi VOID)."""
    big = (items[0].get("size") if items else None) != "51x25"

    def _page(it: dict):
        if not big:
            return (SMALL_W, SMALL_H)
        w_mm, h_mm = _item_size_mm(it)
        return (w_mm * mm, h_mm * mm)

    page = _page(items[0]) if items else (LABEL_70_W, LABEL_70_H)
    buf = io.BytesIO()
    c = pdf_canvas.Canvas(buf, pagesize=page)
    for index, item in enumerate(items):
        if index > 0:
            c.showPage()
            c.setPageSize(_page(item))
        if big:
            _draw_label_70x40(c, item)
        else:
            _draw_small_label(c, item)
    c.showPage()
    c.save()
    return buf.getvalue()


def _ascii(s: str) -> str:
    """Ékezet-mentesítés az EZPL belső fontjaihoz (kódlap-független)."""
    import unicodedata

    return "".join(
        c for c in unicodedata.normalize("NFD", s) if not unicodedata.combining(c)
    )


def _ezpl_70x40(item: dict) -> list[str]:
    """70×40 mm „Kártya” (203 dpi: 560×320 dot). A fekete tulajdon-sáv a nyers EZPL-ben
    vastag keretes dobozként megy (a beépített fontnak nincs inverz módja); a PDF-
    és GoLabel-változatban fekete sáv fehér betűvel. Minden szöveg egy sorban."""
    url = str(item["url"])
    name = _ascii(str(item.get("name") or ""))
    barcode = str(item.get("barcode") or "")
    phone = _ascii(str(item.get("phone") or "")).replace(" ", "")
    serial = _ascii(str(item.get("serial_number") or ""))
    owner = not item.get("customer_owned") and not item.get("rented")
    cta = _ascii(CTA_TEXT)
    out = [
        "^Q40,3", "^W70", "^H8", "^P1", "^S3", "^AT", "^C1", "^R0", "~Q+0", "^O0", "^D0", "^E12", "~R255", "^L",
        "R8,8,552,312,4,4",  # külső keret
    ]
    # gépnév: minél rövidebb, annál nagyobb betű — mindig egy sorban (a QR x=348-nál kezdődik)
    if len(name) <= 15:
        out.append(f"AD,28,26,1,2,0,0,{name}")
    elif len(name) <= 20:
        out.append(f"AC,28,30,1,2,0,0,{name}")
    else:
        out.append(f"AB,28,34,1,2,0,0,{name[:26]}")
    out += [
        f"AC,28,108,1,1,0,0,Kod: {barcode}",
    ]
    if phone:
        out.append(f"AB,28,156,1,1,0,0,Ugyelet: {phone}"[:60])
    elif serial:
        out.append(f"AB,28,156,1,1,0,0,Gy.sz: {serial}"[:60])
    # QR jobbra fent (mul 6 ≈ 22 mm egy rövid URL-nél)
    out += [f"W352,24,5,2,M,8,6,{len(url)},0", url]
    cta_y = 208 if owner else 236
    out += [f"R32,{cta_y},528,{cta_y + 48},3,3", f"AA,52,{cta_y + 12},1,2,0,0,{cta}"]
    if owner:
        out += ["R32,262,528,308,6,6", f"AB,86,272,1,2,0,0,{OWNER_TEXT_CAPS}"]
    out.append("E")
    return out


DPI_DOTS_PER_MM = 8  # Godex 203 dpi
LABEL_70_PX = (70 * DPI_DOTS_PER_MM, 40 * DPI_DOTS_PER_MM)  # 560 × 320 dot


def _ttf_paths() -> tuple[str | None, str | None]:
    from pathlib import Path as _P

    for regular, bold in _FONT_CANDIDATES:
        if _P(regular).exists() and _P(bold).exists():
            return regular, bold
    return None, None


def render_label_70x40_image(item: dict):
    """A címke 1 bites képe a tétel elrendezéséből (202. kör: sablon; alapból „Kártya”)."""
    from app.services.wfm.label_layout import render_layout_image

    return render_layout_image(_item_layout(item), item)


def _render_label_70x40_image_legacy(item: dict):
    """A 70×40 mm-es „Kártya” címke 1 bites képe (560×320 dot, Pillow), TTF fonttal —
    ékezetek, félkövér, fekete tulajdon-sáv fehér betűvel. Ugyanaz az elrendezés, mint
    a PDF-változaté (mm × 8)."""
    import segno
    from PIL import Image, ImageDraw, ImageFont

    W, H = LABEL_70_PX
    img = Image.new("L", (W, H), 255)
    d = ImageDraw.Draw(img)
    reg_path, bold_path = _ttf_paths()

    def font(bold: bool, px: int):
        path = bold_path if bold else reg_path
        if path:
            return ImageFont.truetype(path, px)
        return ImageFont.load_default(size=px)

    def fit(text: str, bold: bool, px: int, max_w: int, min_px: int):
        f = font(bold, px)
        while px > min_px and d.textlength(text, font=f) > max_w:
            px -= 1
            f = font(bold, px)
        return f

    def mm_(v: float) -> int:
        return round(v * DPI_DOTS_PER_MM)

    # külső kerekített keret
    d.rounded_rectangle((mm_(1.2), mm_(1.2), W - mm_(1.2), H - mm_(1.2)), radius=mm_(3), outline=0, width=5)
    text_w = mm_(38)
    name = str(item.get("name") or "")
    d.text((mm_(4), mm_(9.8)), name, font=fit(name, True, 42, text_w, 18), fill=0, anchor="ls")
    fb, fr = font(True, 31), font(False, 31)
    d.text((mm_(4), mm_(16.6)), "Kód", font=fb, fill=0, anchor="ls")
    d.text((mm_(4) + d.textlength("Kód ", font=fb), mm_(16.6)), str(item.get("barcode") or "—"), font=fr, fill=0, anchor="ls")
    if item.get("phone"):
        lab, val = "Ügyelet", str(item["phone"])
    elif item.get("serial_number"):
        lab, val = "Gy.sz.", str(item["serial_number"])
    else:
        lab = val = ""
    if lab:
        f = fit(f"{lab} {val}", False, 27, text_w, 16)
        fbl = font(True, f.size)
        d.text((mm_(4), mm_(22.8)), lab, font=fbl, fill=0, anchor="ls")
        d.text((mm_(4) + d.textlength(lab + " ", font=fbl), mm_(22.8)), val, font=f, fill=0, anchor="ls")
    # QR jobbra fent, 22,5 mm-es mezőben
    qr = segno.make(str(item["url"]), error="m")
    matrix = [list(r) for r in qr.matrix]
    n = len(matrix)
    box = mm_(22.5)
    scale = max(1, box // (n + 2))
    qx = mm_(43.5) + (box - n * scale) // 2
    qy = mm_(2.8) + (box - n * scale) // 2
    for r, row in enumerate(matrix):
        for c_, v in enumerate(row):
            if v:
                d.rectangle((qx + c_ * scale, qy + r * scale, qx + (c_ + 1) * scale - 1, qy + (r + 1) * scale - 1), fill=0)
    owner = not item.get("customer_owned") and not item.get("rented")
    cta_top = 26.2 if owner else 29.6
    d.rounded_rectangle((mm_(4), mm_(cta_top), mm_(66), mm_(cta_top + 6.2)), radius=mm_(1.6), outline=0, width=4)
    d.text((W // 2, mm_(cta_top + 4.5)), CTA_TEXT, font=fit(CTA_TEXT, True, 30, mm_(58), 16), fill=0, anchor="ms")
    if owner:
        d.rounded_rectangle((mm_(4), mm_(33), mm_(66), mm_(38.8)), radius=mm_(2.9), fill=0)
        d.text((W // 2, mm_(37.1)), OWNER_TEXT_CAPS, font=fit(OWNER_TEXT_CAPS, True, 27, mm_(54), 16), fill=255, anchor="ms")
    return img.point(lambda p: 255 if p > 128 else 0, mode="1")


def _ezpl_70x40_bitmap(item: dict) -> bytes:
    """70×40 mm címke EZPL-ben, a teljes képet a Q minta-paranccsal küldve
    (Qx,y,szélesség bájtban,magasság; 1 bit = 1 dot, 1 = fekete). Nyers bináris —
    az ügynök v4 base64-ből bájtként továbbítja a nyomtatónak."""
    from app.services.wfm.label_layout import ezpl_bitmap

    return ezpl_bitmap(_item_layout(item), item)


def _ezpl_70x40_bitmap_legacy(item: dict) -> bytes:
    from PIL import ImageOps

    img = render_label_70x40_image(item)
    W, H = img.size
    data = ImageOps.invert(img.convert("L")).convert("1").tobytes()  # 1 = fekete
    assert len(data) == (W // 8) * H
    # A Godex Windows-driver / GoLabel formátuma (hardveren igazolt, bp730i projekt):
    # parancsok CRLF-fel, a Q sor „Q0,0,bájt/sor,sor” + CR, utána a nyers sorok
    # felülről lefelé, végül CRLF + E. (x,y = 0,0 — a teljes címke képe; y=320-nal
    # a kép a címkén kívülre került, üres nyomat jött ki.)
    head = "\r\n".join([
        "^Q40,3", "^W70", "^H8", "^P1", "^S3", "^AT", "^C1", "^R0", "~Q+0", "^O0", "^D0", "^E12", "~R255", "^L",
    ]).encode("ascii") + b"\r\n" + f"Q0,0,{W // 8},{H}\r".encode("ascii")
    return head + data + b"\r\nE\r\n"


def build_qr_labels_ezpl(items: list[dict], *, binary: bool = True) -> bytes:
    """Godex EZPL parancsfájl (.ezp). 200. kör: a tételek `size` mezője szerint 70×40
    („Kártya”, alap) vagy a régi 51×25 VOID elrendezés.

    Régi (51×25) leírás: a GoLabel
    megnyitja és a nyomtatóra tölti, vagy raw-nyomtatással közvetlenül
    kiküldhető. 203 dpi (8 dot/mm): 51 mm = 408 dot, 25 mm = 200 dot.
    QR: W parancs (x,y,mode,type,ec,mask,mul,len,rotate + adatsor).

    MINDEN szövegsor pontosan a gép nevének betűjével (AB-font, 1×) megy ki —
    a hosszú tulajdon-felirat ezért két sorba törve fér el. Ügyfél behozott
    gépénél (customer_owned) a tulajdon-felirat lemarad."""
    TEXT_X = 170
    MAX_CHARS = 18  # ennyi AB-karakter fér el a szövegoszlopban

    out: list[str] = []
    bitmaps: list[bytes] = []
    for item in items:
        if item.get("size", "70x40") != "51x25":
            if binary:
                bitmaps.append(_ezpl_70x40_bitmap(item))
            else:
                out += _ezpl_70x40(item)
            continue
        url = str(item["url"])
        name = _ascii(str(item.get("name") or ""))[:MAX_CHARS]
        barcode = str(item.get("barcode") or "")
        serial = _ascii(str(item.get("serial_number") or ""))
        # 155. kör (c066dc6d): ügyeleti telefonszám a gyári szám helyett
        phone = _ascii(str(item.get("phone") or "")).replace(" ", "")
        out += [
            "^Q25,3",   # címkemagasság 25 mm, rés 3 mm
            "^W51",     # címkeszélesség 51 mm
            "^H8",      # sötétség
            "^P1",      # példányszám
            "^S3",      # sebesség
            "^AT",
            "^C1",
            "^R0",
            "~Q+0",
            "^O0",
            "^D0",
            "^E12",
            "~R255",
            "^L",
            # a QR lejjebb tolva, hogy ne a lap tetején üljön
            f"W12,40,5,2,M,8,3,{len(url)},0",
            url,
        ]
        texts = [name, f"Kod: {barcode}"[:MAX_CHARS]]
        if phone:
            texts.append(f"Tel: {phone}"[:MAX_CHARS])
        elif serial:
            texts.append(f"Gy.sz: {serial}"[:MAX_CHARS])
        if not item.get("customer_owned") and not item.get("rented"):
            texts += ["X-Presso Coffee", "Kft tulajdona"]
        texts.append("Olvassa be a QR-t!")
        # legfeljebb 6 sor: 8, 38, 68, 98, 128, 158 (egy sor ~20 dot magas)
        y = 8
        for text in texts:
            out.append(f"AB,{TEXT_X},{y},1,1,0,0,{text}")
            y += 30
        out.append("E")
    text = ("\n".join(out) + "\n").encode("ascii", errors="replace") if out else b""
    return b"".join(bitmaps) + text


# GoLabel (.ezpx) sablon — a felhasználó saját "gyáriszám-void" címkéjéből
# visszafejtve (QLabelSDK PrintJob XML): Code128 vonalkód (gyári szám / gép
# kód) + "X-Presso Coffee Kft." + "TULAJDONA" felirat, 51×25 mm, Godex G300
# hálózati nyomtatóra. A {sorszám}-helyek .format-tal töltődnek.
_EZPX_TEMPLATE = """<?xml version="1.0" encoding="utf-8"?>
<PrintJob xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" xmlns:xsd="http://www.w3.org/2001/XMLSchema">
  <QLabelSDKVersion>1.2.5.2</QLabelSDKVersion>
  <Label>
    <SerialFormat>
{nil10}    </SerialFormat>
    <VariableFormat>
{nil30}    </VariableFormat>
    <qlabel>
      <GraphicShape xsi:type="WindowText" Style="Cross" IsPrint="true" Locked="false" bStroke="true" bFill="true" Direction="Angle0" X="108.370361" Y="166" Alignment="Left" AlignPointX="108.370361" AlignPointY="166" FontCmd="BankGothic Md BT,9.75,B&#xD;&#xA;" FontWidth="14.25" TextSpace="0">
        <qHitOnCircumferance>false</qHitOnCircumferance>
        <Selected>false</Selected>
        <iBackground_color>4294967295</iBackground_color>
        <Id>25</Id>
        <Name>W</Name>
        <DataField>None</DataField>
        <Prompt>None</Prompt>
        <DispData>TULAJDONA</DispData>
        <Data>TULAJDONA</Data>
        <BoundRectWidth>196.212234</BoundRectWidth>
        <BoundRectHeight>28.7781525</BoundRectHeight>
        <BoundRect>
          <Location>
            <X>108.370361</X>
            <Y>166</Y>
          </Location>
          <Size>
            <Width>196.212234</Width>
            <Height>28.7781525</Height>
          </Size>
          <X>108.370361</X>
          <Y>166</Y>
          <Width>196.212234</Width>
          <Height>28.7781525</Height>
        </BoundRect>
      </GraphicShape>
      <GraphicShape xsi:type="WindowText" Style="Cross" IsPrint="true" Locked="false" bStroke="true" bFill="true" Direction="Angle0" X="14.32251" Y="130" Alignment="Left" AlignPointX="14.32251" AlignPointY="130" FontCmd="BankGothic Md BT,11.25,B&#xD;&#xA;" FontWidth="9" TextSpace="0">
        <qHitOnCircumferance>false</qHitOnCircumferance>
        <Selected>false</Selected>
        <iBackground_color>4294967295</iBackground_color>
        <Id>3</Id>
        <Name>W</Name>
        <DataField>None</DataField>
        <Prompt>None</Prompt>
        <DispData>X-Presso Coffee Kft.</DispData>
        <Data>X-Presso Coffee Kft.</Data>
        <BoundRectWidth>390.784882</BoundRectWidth>
        <BoundRectHeight>33.2055626</BoundRectHeight>
        <BoundRect>
          <Location>
            <X>14.32251</X>
            <Y>130</Y>
          </Location>
          <Size>
            <Width>390.784882</Width>
            <Height>33.2055626</Height>
          </Size>
          <X>14.32251</X>
          <Y>130</Y>
          <Width>390.784882</Width>
          <Height>33.2055626</Height>
        </BoundRect>
      </GraphicShape>
      <GraphicShape xsi:type="BarCode" Style="Cross" IsPrint="true" Locked="false" bStroke="true" bFill="true" Direction="Angle0" X="38" Y="28" Alignment="Left" AlignPointX="38" AlignPointY="28" FontCmd="Arial,36,B&#xD;&#xA;" Symbology="Code128Auto" CaptionAlignment="BottomAndCenter" Height="50" Width="7" Narrow="3" Offset="1" bDisplayChecksum="false" bDisplayStartStopChar="false" bBuiltinFont="false" Code128Subset="Auto">
        <qHitOnCircumferance>false</qHitOnCircumferance>
        <Selected>false</Selected>
        <iBackground_color>4294967295</iBackground_color>
        <Id>0</Id>
        <Name>B</Name>
        <DataField>None</DataField>
        <Prompt>None</Prompt>
        <DispData>{code}</DispData>
        <Data>{code}</Data>
        <BoundRectWidth>336</BoundRectWidth>
        <BoundRectHeight>105</BoundRectHeight>
        <BoundRect>
          <Location>
            <X>38</X>
            <Y>28</Y>
          </Location>
          <Size>
            <Width>336</Width>
            <Height>105</Height>
          </Size>
          <X>38</X>
          <Y>28</Y>
          <Width>336</Width>
          <Height>105</Height>
        </BoundRect>
      </GraphicShape>
    </qlabel>
    <VariableOpFormat />
    <DateFormat>y2-me-dd</DateFormat>
    <TimeFormat>h:m:s</TimeFormat>
    <DataBaseFormat>None</DataBaseFormat>
    <DataBaseFilePath />
    <DataBaseSelection />
    <UserID />
    <Password />
    <IntegratedSecurity>false</IntegratedSecurity>
    <RowIndex>0</RowIndex>
  </Label>
  <Setup LabelLength="25" LabelWidth="51" LeftMargin="0" TopMargin="0" LabelType="0" GapLength="3" FeedLength="0" ZSign="45" BlackMark="0" Position="0" Speed="3" Copy="1" bCopyDataBase="false" CopyField="None" Stripper="0" LabelsPerCut="0" Rotate180="200" Stop="12" Darkness="13" Number="1" bNumberDataBase="false" NumberField="None" PageDirection="Portrait" PrintMode="0">
    <Layout Shape="2" AcrossType="Copied" PageDirection="Portrait" HorAcross="1" VerAcross="1" HorGap="0" VerGap="0" HorAcrossMode1="1" VerAcrossMode1="1" LabelMode="0" HorGapMode1="0" VerGapMode1="0" />
    <Description>{desc}</Description>
    <UnitType>Mm</UnitType>
    <Dpi>203</Dpi>
  </Setup>
  <DriverName>Godex G300 (Hálózat)</DriverName>
  <PrinterModel>G300</PrinterModel>
  <PrinterLanguage>EZPL</PrinterLanguage>
  <USBName>00000000</USBName>
  <COMName />
  <CommunicationType>Network</CommunicationType>
  <NetworkIPAddress>3232235806</NetworkIPAddress>
  <NetworkPort>9100</NetworkPort>
  <BaudRate>9600</BaudRate>
  <ComSettings>N81</ComSettings>
  <StandaloneDbSearchKey />
  <StandaloneDbEnable>false</StandaloneDbEnable>
</PrintJob>
"""


def _xml_escape(s: str) -> str:
    return (
        s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def build_qr_label_ezpx(item: dict) -> bytes:
    """GoLabel projekt (.ezpx) EGY géphez — a felhasználó saját VOID-címke
    sablonjának pontos mása, a vonalkódban a gép gyári számával (ennek
    híján a gép kódjával)."""
    # 155. kör (c066dc6d): ha van ügyeleti telefonszám, az kerül a címkére a
    # gyári szám helyett
    code = str(item.get("phone") or item.get("serial_number") or item.get("barcode") or "")
    xml = _EZPX_TEMPLATE.format(
        nil10='      <string xsi:nil="true" />\n' * 10,
        nil30='      <string xsi:nil="true" />\n' * 30,
        code=_xml_escape(code),
        desc=_xml_escape(str(item.get("name") or "Cimke")[:60]),
    )
    return xml.encode("utf-8")


def build_qr_labels_ezpx_zip(items: list[dict]) -> bytes:
    """Több gép: gépenként egy .ezpx, ZIP-be csomagolva."""
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for item in items:
            barcode = str(item.get("barcode") or "cimke")
            zf.writestr(f"{barcode}.ezpx", build_qr_label_ezpx(item))
    return buf.getvalue()


def build_qr_labels_pdf(items: list[dict]) -> bytes:
    """Címkeív PDF (A4). ``items`` elemei: url, name, barcode, serial_number."""
    buf = io.BytesIO()
    c = pdf_canvas.Canvas(buf, pagesize=A4)
    _width, height = A4

    for index, item in enumerate(items):
        slot = index % (COLS * ROWS)
        if index > 0 and slot == 0:
            c.showPage()
        col = slot % COLS
        row = slot // COLS
        x = col * LABEL_W
        y = height - (row + 1) * LABEL_H
        if item.get("size", "70x40") != "51x25":
            # 200. kör: az A4-ív cellájába is az új „Kártya” címke kerül, arányosan
            # nagyítva (70×40 → kb. 97×55 mm), középre; a vágóvonal a cella széle.
            _draw_label_70x40_scaled(c, item, x, y, LABEL_W, LABEL_H)
        else:
            _draw_label(c, item, x, y)

    c.showPage()
    c.save()
    return buf.getvalue()
