"""Gépcímke-elrendezés (202. kör): szerkeszthető sablonok egy közös leírásból.

A címke egy mm-alapú elem-lista (szöveg, QR, doboz); UGYANAZ a leírás rajzolja
a PDF-et (reportlab) és a Godex bitképét (Pillow, 8 dot/mm), így a Beállítások
előnézete pixelre az, ami a nyomtatóból kijön. Három beépített sablon (a user
által látott mockup-verziók: „Kártya”, „Sáv”, „Fejléc”), mind átírható; saját
sablon új néven menthető, a beépített visszaállítható.

Koordináták: mm, bal-felső saroktól. Szövegnél (x, y) = az alapvonal bal (vagy
középső) pontja. `owner_only` elem csak saját (nem ügyfél/bérelt) gépen látszik,
`customer_only` csak ügyfél/bérelt gépen; `y_alt` = az elem y-ja, ha a
tulajdon-elemek rejtve vannak (pl. a felhívás lejjebb csúszik).
"""

from __future__ import annotations

import copy
from typing import Literal

from pydantic import BaseModel, Field

DPM = 8  # Godex 203 dpi = 8 dot/mm
PT_PER_MM = 72 / 25.4

OWNER_TEXT_CAPS = "X-PRESSO COFFEE KFT. TULAJDONA"
CTA_TEXT = "Hibabejelentés, rendelés? Olvassa be a QR-t"


class LayoutElement(BaseModel):
    id: str = Field(min_length=1, max_length=32)
    type: Literal["text", "qr", "box"] = "text"
    show: bool = True
    owner_only: bool = False
    customer_only: bool = False
    x: float = Field(default=4, ge=-50, le=300)
    y: float = Field(default=10, ge=-50, le=300)
    y_alt: float | None = Field(default=None, ge=-50, le=300)
    w: float | None = Field(default=None, ge=0, le=300)  # box: szélesség; text: max. szélesség
    h: float | None = Field(default=None, ge=0, le=300)  # box: magasság
    # szöveg (text és box felirata)
    source: Literal["custom", "name", "barcode", "serial", "phone", "phone_or_serial", "partner"] = "custom"
    label: str = Field(default="", max_length=64)   # félkövér előtag, pl. „Kód”
    text: str = Field(default="", max_length=120)   # custom szöveg
    size_pt: float = Field(default=10, ge=4, le=60)
    min_size_pt: float = Field(default=6, ge=3, le=60)
    bold: bool = False
    align: Literal["left", "center"] = "left"
    # doboz
    inverse: bool = False   # fekete kitöltés, fehér betű
    border: bool = True
    radius: float = Field(default=1.6, ge=0, le=20)
    line_mm: float = Field(default=0.3, ge=0.1, le=3)
    # qr
    size: float | None = Field(default=None, ge=5, le=100)


class LayoutFrame(BaseModel):
    show: bool = True
    inset_mm: float = Field(default=1.2, ge=0, le=20)
    radius_mm: float = Field(default=3, ge=0, le=20)
    line_mm: float = Field(default=0.5, ge=0.1, le=3)


class LabelLayout(BaseModel):
    width_mm: float = Field(default=70, ge=20, le=200)
    height_mm: float = Field(default=40, ge=10, le=200)
    frame: LayoutFrame = Field(default_factory=LayoutFrame)
    elements: list[LayoutElement] = Field(default_factory=list, max_length=40)


# ── beépített sablonok ──────────────────────────────────────────────────────────

CARD_LAYOUT: dict = {
    "width_mm": 70, "height_mm": 40,
    "frame": {"show": True, "inset_mm": 1.2, "radius_mm": 3, "line_mm": 0.5},
    "elements": [
        {"id": "name", "type": "text", "source": "name", "x": 4, "y": 9.8, "w": 38, "size_pt": 15, "min_size_pt": 6.5, "bold": True},
        {"id": "code", "type": "text", "source": "barcode", "label": "Kód", "x": 4, "y": 16.6, "w": 38, "size_pt": 11, "min_size_pt": 6},
        {"id": "phone", "type": "text", "source": "phone_or_serial", "x": 4, "y": 22.8, "w": 38, "size_pt": 9.5, "min_size_pt": 6},
        {"id": "qr", "type": "qr", "x": 43.5, "y": 2.8, "size": 22.5},
        {"id": "cta", "type": "box", "text": CTA_TEXT, "x": 4, "y": 26.2, "y_alt": 29.6, "w": 62, "h": 6.2,
         "size_pt": 10.5, "min_size_pt": 6, "bold": True, "align": "center", "border": True, "radius": 1.6, "line_mm": 0.3},
        {"id": "owner", "type": "box", "text": OWNER_TEXT_CAPS, "owner_only": True, "x": 4, "y": 33, "w": 62, "h": 5.8,
         "size_pt": 9.5, "min_size_pt": 6, "bold": True, "align": "center", "inverse": True, "border": False, "radius": 2.9},
    ],
}

BAND_LAYOUT: dict = {
    "width_mm": 70, "height_mm": 40,
    "frame": {"show": False, "inset_mm": 1.2, "radius_mm": 3, "line_mm": 0.5},
    "elements": [
        {"id": "qr", "type": "qr", "x": 3, "y": 2.5, "size": 21},
        {"id": "name", "type": "text", "source": "name", "x": 27, "y": 8.6, "w": 41, "size_pt": 13, "min_size_pt": 6, "bold": True},
        {"id": "code", "type": "text", "source": "barcode", "label": "Kód:", "x": 27, "y": 14.8, "w": 41, "size_pt": 10, "min_size_pt": 6},
        {"id": "phone", "type": "text", "source": "phone_or_serial", "x": 27, "y": 20.6, "w": 41, "size_pt": 9, "min_size_pt": 6},
        {"id": "cta", "type": "box", "text": CTA_TEXT, "x": 2, "y": 24.6, "y_alt": 31, "w": 66, "h": 5.8,
         "size_pt": 9.5, "min_size_pt": 5, "bold": True, "align": "center", "border": True, "radius": 1.4, "line_mm": 0.3},
        {"id": "owner", "type": "box", "text": OWNER_TEXT_CAPS, "owner_only": True, "x": 0, "y": 31.8, "w": 70, "h": 8.2,
         "size_pt": 10, "min_size_pt": 6, "bold": True, "align": "center", "inverse": True, "border": False, "radius": 0},
    ],
}

HEADER_LAYOUT: dict = {
    "width_mm": 70, "height_mm": 40,
    "frame": {"show": False, "inset_mm": 1.2, "radius_mm": 3, "line_mm": 0.5},
    "elements": [
        {"id": "owner", "type": "box", "text": OWNER_TEXT_CAPS, "owner_only": True, "x": 0, "y": 0, "w": 70, "h": 7.4,
         "size_pt": 10, "min_size_pt": 6, "bold": True, "align": "center", "inverse": True, "border": False, "radius": 0},
        {"id": "qr", "type": "qr", "x": 2.5, "y": 9.2, "size": 23},
        {"id": "name", "type": "text", "source": "name", "x": 28.5, "y": 16, "w": 39.5, "size_pt": 13.5, "min_size_pt": 6, "bold": True},
        {"id": "code", "type": "text", "source": "barcode", "label": "Kód:", "x": 28.5, "y": 22.4, "w": 39.5, "size_pt": 10, "min_size_pt": 6},
        {"id": "phone", "type": "text", "source": "phone_or_serial", "x": 28.5, "y": 28.4, "w": 39.5, "size_pt": 9, "min_size_pt": 6},
        {"id": "cta", "type": "box", "text": CTA_TEXT, "x": 2, "y": 33.6, "w": 66, "h": 5.4,
         "size_pt": 9.5, "min_size_pt": 5, "bold": True, "align": "center", "border": True, "radius": 1.4, "line_mm": 0.3},
    ],
}

BUILTIN_TEMPLATES: list[tuple[str, str, dict]] = [
    ("card", "Kártya", CARD_LAYOUT),
    ("band", "Sáv", BAND_LAYOUT),
    ("header", "Fejléc", HEADER_LAYOUT),
]


def builtin_layout(key: str) -> dict:
    for k, _name, layout in BUILTIN_TEMPLATES:
        if k == key:
            return copy.deepcopy(layout)
    return copy.deepcopy(CARD_LAYOUT)


def normalize_layout(raw: dict | None) -> LabelLayout:
    """Validált elrendezés (hibás/üres → Kártya)."""
    try:
        lay = LabelLayout.model_validate(raw or CARD_LAYOUT)
    except Exception:
        lay = LabelLayout.model_validate(CARD_LAYOUT)
    if not lay.elements:
        lay = LabelLayout.model_validate(CARD_LAYOUT)
    return lay


def layout_size_mm(raw: dict | None) -> tuple[int, int]:
    lay = normalize_layout(raw)
    return int(round(lay.width_mm)), int(round(lay.height_mm))


# ── elem-szöveg feloldása a gép adataiból ───────────────────────────────────────

def _resolve_text(el: LayoutElement, item: dict) -> tuple[str, str]:
    """(félkövér előtag, érték) — üres érték esetén az elem kimarad."""
    src = el.source
    if el.type == "box" and src == "custom":
        return "", el.text
    if src == "custom":
        return el.label, el.text
    if src == "name":
        val = str(item.get("name") or "")
    elif src == "barcode":
        val = str(item.get("barcode") or "")
    elif src == "serial":
        val = str(item.get("serial_number") or "")
    elif src == "phone":
        val = str(item.get("phone") or "")
    elif src == "partner":
        val = str(item.get("partner_name") or "")
    else:  # phone_or_serial
        if item.get("phone"):
            return (el.label or "Ügyelet"), str(item["phone"])
        if item.get("serial_number"):
            return "Gy.sz.", str(item["serial_number"])
        return "", ""
    return el.label, val


def _is_owner(item: dict) -> bool:
    return not item.get("customer_owned") and not item.get("rented")


def visible_elements(lay: LabelLayout, item: dict) -> list[tuple[LayoutElement, float]]:
    """A látható elemek a tényleges y-nal (y_alt, ha a tulajdon-elemek rejtve)."""
    owner = _is_owner(item)
    owner_hidden = any(e.show and e.owner_only for e in lay.elements) and not owner
    out = []
    for e in lay.elements:
        if not e.show:
            continue
        if e.owner_only and not owner:
            continue
        if e.customer_only and owner:
            continue
        y = e.y_alt if (owner_hidden and e.y_alt is not None) else e.y
        out.append((e, y))
    return out


# ── rajzoló hátterek (mm-ben) ───────────────────────────────────────────────────

class _PdfBackend:
    def __init__(self, c, height_mm: float, font: str, font_bold: str):
        from reportlab.lib.units import mm as _mm

        self.c, self.H, self.mm = c, height_mm, _mm
        self.font, self.font_bold = font, font_bold

    def _y(self, y_mm: float) -> float:
        return (self.H - y_mm) * self.mm

    def text_width(self, text: str, bold: bool, size_pt: float) -> float:
        return self.c.stringWidth(text, self.font_bold if bold else self.font, size_pt) / PT_PER_MM

    def draw_text(self, x: float, y: float, text: str, bold: bool, size_pt: float, white: bool = False) -> None:
        self.c.setFillColorRGB(1, 1, 1) if white else self.c.setFillColorRGB(0, 0, 0)
        self.c.setFont(self.font_bold if bold else self.font, size_pt)
        self.c.drawString(x * self.mm, self._y(y), text)
        self.c.setFillColorRGB(0, 0, 0)

    def round_rect(self, x: float, y: float, w: float, h: float, r: float, fill: bool, stroke: bool, line_mm: float) -> None:
        self.c.setFillColorRGB(0, 0, 0)
        self.c.setStrokeColorRGB(0, 0, 0)
        self.c.setLineWidth(line_mm * self.mm)
        self.c.roundRect(x * self.mm, self._y(y + h), w * self.mm, h * self.mm, r * self.mm, stroke=1 if stroke else 0, fill=1 if fill else 0)

    def qr(self, url: str, x: float, y: float, size: float) -> None:
        from app.services.wfm.qr_label import _draw_qr

        _draw_qr(self.c, url, x * self.mm, self._y(y + size), size * self.mm)


class _PilBackend:
    def __init__(self, width_mm: float, height_mm: float, dpm: int = DPM):
        from PIL import Image, ImageDraw

        self.dpm = dpm
        self.W, self.H = int(round(width_mm * dpm)), int(round(height_mm * dpm))
        self.img = Image.new("L", (self.W, self.H), 255)
        self.d = ImageDraw.Draw(self.img)
        self._fonts: dict = {}
        self.reg, self.bold = _ttf_paths()

    def _font(self, bold: bool, px: int):
        from PIL import ImageFont

        key = (bold, px)
        if key not in self._fonts:
            path = self.bold if bold else self.reg
            self._fonts[key] = ImageFont.truetype(path, px) if path else ImageFont.load_default(size=px)
        return self._fonts[key]

    def _px(self, size_pt: float) -> int:
        return max(4, int(round(size_pt / PT_PER_MM * self.dpm)))

    def _p(self, v: float) -> int:
        return int(round(v * self.dpm))

    def text_width(self, text: str, bold: bool, size_pt: float) -> float:
        return self.d.textlength(text, font=self._font(bold, self._px(size_pt))) / self.dpm

    def draw_text(self, x: float, y: float, text: str, bold: bool, size_pt: float, white: bool = False) -> None:
        self.d.text((self._p(x), self._p(y)), text, font=self._font(bold, self._px(size_pt)), fill=255 if white else 0, anchor="ls")

    def round_rect(self, x: float, y: float, w: float, h: float, r: float, fill: bool, stroke: bool, line_mm: float) -> None:
        box = (self._p(x), self._p(y), self._p(x + w) - 1, self._p(y + h) - 1)
        self.d.rounded_rectangle(box, radius=self._p(r), fill=0 if fill else None,
                                 outline=0 if stroke else None, width=max(1, self._p(line_mm)))

    def qr(self, url: str, x: float, y: float, size: float) -> None:
        import segno

        matrix = [list(r) for r in segno.make(url, error="m").matrix]
        n = len(matrix)
        box = self._p(size)
        scale = max(1, box // (n + 2))
        qx = self._p(x) + (box - n * scale) // 2
        qy = self._p(y) + (box - n * scale) // 2
        for r, row in enumerate(matrix):
            for c_, v in enumerate(row):
                if v:
                    self.d.rectangle((qx + c_ * scale, qy + r * scale, qx + (c_ + 1) * scale - 1, qy + (r + 1) * scale - 1), fill=0)

    def result(self):
        return self.img.point(lambda p: 255 if p > 128 else 0, mode="1")


def _ttf_paths() -> tuple[str | None, str | None]:
    from pathlib import Path

    from app.services.wfm.worksheet_pdf import _FONT_CANDIDATES

    for regular, bold in _FONT_CANDIDATES:
        if Path(regular).exists() and Path(bold).exists():
            return regular, bold
    return None, None


# ── a közös rajzolás ────────────────────────────────────────────────────────────

def _fit(b, text: str, bold: bool, size_pt: float, min_pt: float, max_w: float | None) -> float:
    if not max_w:
        return size_pt
    while size_pt > min_pt and b.text_width(text, bold, size_pt) > max_w:
        size_pt -= 0.5
    return size_pt


def _draw_labeled(b, x: float, y: float, label: str, value: str, el: LayoutElement, max_w: float | None, white: bool = False) -> None:
    """„Kód 1234” — előtag félkövéren, érték az elem betűjével; egy sorban, beférve."""
    full = f"{label} {value}" if label else value
    size = _fit(b, full, el.bold or bool(label), el.size_pt, el.min_size_pt, max_w)
    if el.align == "center":
        total = (b.text_width(label + " ", True, size) if label else 0) + b.text_width(value, el.bold, size)
        x = x - total / 2
    if label:
        b.draw_text(x, y, label, True, size, white)
        x += b.text_width(label + " ", True, size)
    b.draw_text(x, y, value, el.bold, size, white)


def render_layout(b, lay: LabelLayout, item: dict) -> None:
    W, H = lay.width_mm, lay.height_mm
    if lay.frame.show:
        i = lay.frame.inset_mm
        b.round_rect(i, i, W - 2 * i, H - 2 * i, lay.frame.radius_mm, fill=False, stroke=True, line_mm=lay.frame.line_mm)
    for el, y in visible_elements(lay, item):
        if el.type == "qr":
            b.qr(str(item.get("url") or ""), el.x, y, el.size or 22)
            continue
        label, value = _resolve_text(el, item)
        if el.type == "box":
            w, h = el.w or 60, el.h or 6
            if el.inverse or el.border:
                b.round_rect(el.x, y, w, h, el.radius, fill=el.inverse, stroke=el.border and not el.inverse, line_mm=el.line_mm)
            if not value and not label:
                continue
            cx = el.x + w / 2 if el.align == "center" else el.x + 2
            # alapvonal: a doboz közepe + a betű kb. harmada
            base = y + h / 2 + (el.size_pt / PT_PER_MM) * 0.35
            _draw_labeled(b, cx, base, label, value, el, max(w - 4, 1), white=el.inverse)
            continue
        if not value and not label:
            continue
        cx = el.x + (el.w or 0) / 2 if el.align == "center" and el.w else el.x
        _draw_labeled(b, cx, y, label, value, el, el.w)


def render_layout_pdf(c, raw_layout: dict | None, item: dict) -> None:
    from app.services.wfm.worksheet_pdf import FONT, FONT_BOLD

    lay = normalize_layout(raw_layout)
    render_layout(_PdfBackend(c, lay.height_mm, FONT, FONT_BOLD), lay, item)


def render_layout_image(raw_layout: dict | None, item: dict, dpm: int = DPM):
    """1 bites PIL kép (szélesség × magasság = mm × dpm)."""
    lay = normalize_layout(raw_layout)
    b = _PilBackend(lay.width_mm, lay.height_mm, dpm)
    render_layout(b, lay, item)
    return b.result()


def ezpl_bitmap(raw_layout: dict | None, item: dict) -> bytes:
    """Godex EZPL: a teljes címke képe a Q minta-paranccsal — a Godex driver
    formátumában (CRLF parancsok, „Q0,0,bájt/sor,sor” + CR, nyers sorok, CRLF E)."""
    from PIL import ImageOps

    lay = normalize_layout(raw_layout)
    img = render_layout_image(raw_layout, item)
    W, H = img.size
    if W % 8:  # a sor bájthatárra igazítva
        from PIL import Image

        pad = Image.new("1", (W + 8 - W % 8, H), 1)
        pad.paste(img, (0, 0))
        img = pad
        W = img.size[0]
    data = ImageOps.invert(img.convert("L")).convert("1").tobytes()  # 1 = fekete
    assert len(data) == (W // 8) * H
    w_mm, h_mm = int(round(lay.width_mm)), int(round(lay.height_mm))
    head = "\r\n".join([
        f"^Q{h_mm},3", f"^W{w_mm}", "^H8", "^P1", "^S3", "^AT", "^C1", "^R0", "~Q+0", "^O0", "^D0", "^E12", "~R255", "^L",
    ]).encode("ascii") + b"\r\n" + f"Q0,0,{W // 8},{H}\r".encode("ascii")
    return head + data + b"\r\nE\r\n"


SAMPLE_ITEM: dict = {
    "url": "https://program.x-presso.hu/tamogatas/MINTA",
    "name": "Jura X8 Platinum",
    "barcode": "12345678901",
    "serial_number": "SN-2024-0042",
    "phone": "+36 1 700 4042",
    "partner_name": "Minta Kávézó",
    "customer_owned": False,
    "rented": False,
}
