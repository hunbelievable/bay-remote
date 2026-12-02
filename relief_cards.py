"""Read GSPro's relief screen (OB, water, lateral, drop zone, as it lies) off a screen grab:
where each option card is, which option it is, whether it is the selected one, what it costs,
and where the screen's blue button is. The iPad draws its own buttons from this. Checked on
GSPro 4.2.1 captures at 16:9 and 4:3.

Titles are read the way hud_read.py reads the HUD: GSPro draws them in one font, so the
title line of each card is cut out, reduced to a small black-and-white picture and
compared with pictures learned from real cards (relief_titles.json). A title that is
not close to any learned one is returned as None, never guessed, and the iPad shows that
card's own picture instead.

Standard library + numpy + Pillow.

    python relief_cards.py check FRAME.png ...      # print what is read
    python relief_cards.py learn                    # rebuild relief_titles.json
"""
import json
import pathlib
import sys

import numpy as np
from PIL import Image

HERE = pathlib.Path(__file__).resolve().parent
TITLES = HERE / "relief_titles.json"
SIZE = (96, 16)          # a title is reduced to this many pixels wide x high
MAX_DIST = 0.16          # share of pixels that may differ from the closest learned title
MIN_GAP = 0.12           # the runner-up must be this much farther, or the title is unread

# Where things are, as fractions of GSPro's picture (see content_box). Measured on 4:3
# (1920x1440) and 16:9 (2560x1440) captures of GSPro 4.2.1.
LAYOUT = {
    "4x3": {
        "list_top": 0.157,                 # just above the first card
        "card_fill": (0.0255, 0.0310),     # card fill, left of the number circle (flat)
        "title_x": (0.057, 0.175),         # where a card's title can be (short of the cost tag)
        "badge_x": (0.168, 0.245),         # where the +1 / NO STROKE / NO PENALTY tag can be
        "free_width": 0.0529,              # a green tag wider than this says NO PENALTY
        "text_x": (0.057, 0.240),          # title, detail lines and tag
    },
    "16x9": {
        "list_top": 0.179,
        "card_fill": (0.0222, 0.0258),
        "title_x": (0.047, 0.150),
        "badge_x": (0.135, 0.212),
        "free_width": 0.0447,
        "text_x": (0.047, 0.209),
    },
}
REF_H = 2160             # the pixel sizes below are for a picture this high, and scale with it


def profile(img) -> str:
    return "16x9" if img.size[0] / img.size[1] > 1.5 else "4x3"


def content_box(img):
    """(left, top, right, bottom) of GSPro's picture in a grab of its window. A 4:3 picture on
    a wider screen sits between two black bars; every fraction in this file is of the picture."""
    w, h = img.size
    edge = (w - h * 4 // 3) // 2
    if edge > 0.02 * w:
        bars = (img.crop((0, 0, edge - 2, h)), img.crop((w - edge + 2, 0, w, h)))
        if all(np.asarray(b)[::4, ::4].max() < 8 for b in bars):
            return edge, 0, w - edge, h
    return 0, 0, w, h


def _is_card(rows_mean, rows_flat):
    r, g, b = rows_mean[:, 0], rows_mean[:, 1], rows_mean[:, 2]
    # Card fill: a flat blue-navy (unselected about 24,32,53; selected about 9,52,99; both
    # shift a little with the scene behind). Dark scenery (green, brown, red-black water) is not.
    return rows_flat & (r < 42) & (g < 68) & (b > 38) & (b < 118) & (b - r > 18)


def find_cards(img):
    """[{top, bottom (fractions of the picture's height), selected, rows (pixel top, bottom)}]
    top to bottom, or [] when no panel is up. Cards are separated by ~24 px of panel
    (their borders and the gap); the panel's own end is a longer stretch."""
    key = profile(img)
    lay = LAYOUT[key]
    w, h = img.size
    k = h / REF_H
    y0 = int(lay["list_top"] * h)
    y1 = int(0.66 * h)
    x0, x1 = (int(f * w) for f in lay["card_fill"])
    a = np.asarray(img.crop((x0, y0, x1, y1))).astype("float32")
    mean = a.mean(axis=1)
    flat = a.std(axis=1).max(axis=1) < 6
    card = _is_card(mean, flat)
    runs, start, gap = [], None, 0
    for i, ok in enumerate(card):
        if ok:
            if start is None:
                start = i
            last, gap = i, 0
        elif start is not None:
            gap += 1
            if gap >= max(3, round(8 * k)):
                runs.append((start, last))
                start, gap = None, 0
            if gap > 40 * k:
                break
    if start is not None:
        runs.append((start, last))
    runs = [(s, e) for s, e in runs if e - s >= 60 * k]   # a card is ~120 px tall
    # the first card must start near the top of the list, or this is not the panel
    if not runs or runs[0][0] > 40 * k:
        return []
    out = []
    for s, e in runs:
        m = mean[s:e + 1].mean(axis=0)
        out.append({
            "top": (y0 + s) / h, "bottom": (y0 + e) / h,
            "rows": (y0 + s, y0 + e),
            "selected": bool(m[2] > 68 and m[1] > 36),
        })
    return out


def _title_band(img, card, key):
    """(grey pixels of the title's column, first row, last row) of a card's title line, rows
    counted from the card's top; None when there is no such line."""
    lay = LAYOUT[key]
    w, h = img.size
    k = h / REF_H
    t, b = card["rows"]
    xa, xb = (int(f * w) for f in lay["title_x"])
    g = np.asarray(img.crop((xa, t, xb, b)).convert("L")).astype("float32")
    rows = np.where((g > 205).sum(axis=1) >= max(2, round(3 * k)))[0]
    if len(rows) == 0:
        return None
    # the first band of rows with white pixels (allow a small break) is the title line
    top = end = rows[0]
    for r in rows[1:]:
        if r - end > max(1, round(3 * k)):
            break
        end = r
    if end - top < 14 * k:
        return None
    return g, int(top), int(end)


def _title_bits(img, card, key):
    """The card's title line as a SIZE black-and-white array and its box aspect, or None."""
    band = _title_band(img, card, key)
    if band is None:
        return None
    g, top, end = band
    cols = np.where((g[top:end + 1] > 205).any(axis=0))[0]
    if len(cols) == 0:
        return None
    c0, c1 = cols[0], cols[-1]
    crop = g[top:end + 1, c0:c1 + 1]
    im = Image.fromarray(crop.astype("uint8")).resize(SIZE, Image.BILINEAR)
    bits = np.asarray(im) > 128
    aspect = (c1 - c0 + 1) / (end - top + 1)
    return bits, aspect


_templates = None


def load_templates():
    global _templates
    if _templates is None:
        try:
            raw = json.loads(TITLES.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = {}
        _templates = {k: [(np.array(v["bits"], dtype=bool).reshape(SIZE[1], SIZE[0]), v["aspect"])
                          for v in vs] for k, vs in raw.items()}
    return _templates


def read_title(img, card, key):
    tb = _title_bits(img, card, key)
    if tb is None:
        return None
    bits, aspect = tb
    scores = []
    for label, vs in load_templates().items():
        best = min((float(np.mean(bits != tb2)) for tb2, asp in vs if abs(asp - aspect) / asp < 0.3),
                   default=None)
        if best is not None:
            scores.append((best, label))
    if not scores:
        return None
    scores.sort()
    if scores[0][0] > MAX_DIST:
        return None
    if len(scores) > 1 and scores[1][0] - scores[0][0] < MIN_GAP:
        return None
    return scores[0][1]


def _tag_pixels(a):
    """(red, green) masks of the cost tag's two fills in an RGB array."""
    r, g, b = a[..., 0], a[..., 1], a[..., 2]
    red = (r > 150) & (g < 90) & (b < 90)
    green = (g > 105) & (r < 90) & (b < 130) & (g - r > 50) & (g - b > 25)
    return red, green


def _penalty(img, card, key):
    """'+1' for a red tag; for a green one 'none' (NO STROKE) or 'free' (NO PENALTY, the
    wider tag); None when there is no tag."""
    lay = LAYOUT[key]
    w, h = img.size
    k = h / REF_H
    t, b = card["rows"]
    xa, xb = (int(f * w) for f in lay["badge_x"])
    red, green = _tag_pixels(np.asarray(img.crop((xa, t, xb, b))).astype("int16"))
    enough = 150 * k * k
    if red.sum() > enough and red.sum() > green.sum():
        return "+1"
    if green.sum() > enough:
        cols = np.where(green.sum(axis=0) >= max(3, round(6 * k)))[0]
        if len(cols) and (cols[-1] - cols[0] + 1) / w > lay["free_width"]:
            return "free"
        return "none"
    return None


def analyze(img):
    """The relief panel on a picture of GSPro: [{top, bottom, selected, title, penalty}]."""
    key = profile(img)
    cards = find_cards(img)
    for c in cards:
        c["title"] = read_title(img, c, key)
        c["penalty"] = _penalty(img, c, key)
    return cards


def read_screen(img):
    """(cards, blue button or None) on a picture of GSPro, or ([], None) when this is not the
    relief screen: the shot screen's own panels can look like cards, but then no title is
    read and there is no button."""
    cards = analyze(img)
    button = primary_button(img) if cards else None
    if button is None and not any(c["title"] for c in cards):
        return [], None
    return cards, button


def text_box(img, card):
    """Pixel box (x0, y0, x1, y1) of a card's text and tag."""
    key = profile(img)
    w, _ = img.size
    xa, xb = (int(f * w) for f in LAYOUT[key]["text_x"])
    return xa, card["rows"][0], xb, card["rows"][1]


def detail_image(img, card):
    """The lines under a card's title (lie, distance to pin) as pale text on a clear
    background, cut to the text; None when there are none to cut."""
    key = profile(img)
    k = img.size[1] / REF_H
    band = _title_band(img, card, key)
    if band is None:
        return None
    a = np.asarray(img.crop(text_box(img, card))).astype("int16")
    red, green = _tag_pixels(a)
    tag = red | green
    lum = a.mean(axis=2)
    if tag.sum() > 150 * k * k:                       # blank the tag, its white letters too
        ys, xs = np.where(tag)
        pad = max(2, round(4 * k))
        lum[max(0, ys.min() - pad):ys.max() + pad + 1, max(0, xs.min() - pad):xs.max() + pad + 1] = 0
    lum = lum[band[2] + max(2, round(5 * k)):max(0, lum.shape[0] - max(2, round(5 * k)))]
    if lum.size == 0:
        return None
    base = float(np.median(lum))
    alpha = np.clip((lum - base - 12) / max(1.0, 165 - base - 12), 0, 1)
    ys, xs = np.where(alpha > 0.4)
    if len(ys) == 0:
        return None
    alpha = alpha[max(0, ys.min() - 2):ys.max() + 3, max(0, xs.min() - 2):xs.max() + 3]
    out = np.zeros(alpha.shape + (4,), dtype="uint8")
    out[..., :3] = (196, 204, 216)
    out[..., 3] = (alpha * 255).astype("uint8")
    return Image.fromarray(out, "RGBA")


def primary_button(img):
    """Pixel box of the blue button in GSPro's bottom bar (PREVIEW LIE, CONFIRM DROP, REHIT,
    TAKE MULLIGAN, PLAY IT AS IT LIES), or None. It is the widest solid blue block there."""
    w, h = img.size
    y0, y1 = int(0.90 * h), int(0.995 * h)
    a = np.asarray(img.crop((0, y0, w, y1))).astype("int16")
    r, g, b = a[..., 0], a[..., 1], a[..., 2]
    blue = (r < 60) & (b > 110) & (b - r > 70) & (b - g > 35)
    cols = np.where(blue.sum(axis=0) >= 0.2 * blue.shape[0])[0]
    if len(cols) == 0:
        return None
    runs = np.split(cols, np.where(np.diff(cols) > max(2, w // 400))[0] + 1)
    run = max(runs, key=lambda c: c[-1] - c[0])
    left, right = int(run[0]), int(run[-1]) + 1
    if right - left < 0.06 * w:
        return None
    rows = np.where(blue[:, left:right].mean(axis=1) > 0.5)[0]
    if len(rows) == 0:
        return None
    top, bottom = int(rows[0]), int(rows[-1]) + 1
    if bottom - top < 0.025 * h or blue[top:bottom, left:right].mean() < 0.6:
        return None
    return left, y0 + top, right, y0 + bottom


def is_preview(img, button) -> bool:
    """In a preview GSPro's bar sits against the right edge; on the options it is centred."""
    return button[2] > 0.92 * img.size[0]


# ---------------------------------------------------------------------------

# What the cards say in each picture used to learn, top to bottom. The pictures are captures
# of GSPro in local/learn (git-ignored), so titles are relearned on the machine that has them,
# or after taking new ones and listing them here.
LEARN_DIR = HERE / "local" / "learn"
LEARN = [
    ("16x9_water_lateral.png",       ["LATERAL DROP", "FLAG LINE", "REHIT", "MULLIGAN"]),
    ("16x9_water_mulligan.png",      ["LATERAL DROP", "FLAG LINE", "REHIT", "MULLIGAN"]),
    ("16x9_as_it_lies.png",          ["LATERAL DROP", "PLAY IT AS IT LIES", "FLAG LINE", "REHIT", "MULLIGAN"]),
    ("16x9_drop_zone.png",           ["DROP ZONE", "REHIT", "MULLIGAN"]),
    ("16x9_ob.png",                  ["REHIT", "MULLIGAN"]),
    ("4x3_as_it_lies.png",           ["LATERAL DROP", "PLAY IT AS IT LIES", "FLAG LINE", "REHIT", "MULLIGAN"]),
    ("4x3_as_it_lies_preview.png",   ["PLAY IT AS IT LIES", "FLAG LINE", "REHIT", "MULLIGAN"]),
    ("4x3_water.png",                ["FLAG LINE", "REHIT", "MULLIGAN"]),
    ("4x3_ob.png",                   ["REHIT", "MULLIGAN"]),
]
LEARN_SCALES = (1.0, 0.75, 0.625)       # each picture is also learned as a smaller screen shows it


def _picture(path):
    img = Image.open(path).convert("RGB")
    return img.crop(content_box(img))


def learn():
    missing = [name for name, _ in LEARN if not (LEARN_DIR / name).is_file()]
    if missing:                      # never rewrite the learned titles from part of the set
        raise SystemExit("not in %s: %s" % (LEARN_DIR, ", ".join(missing)))
    out = {}
    for name, labels in LEARN:
        full = _picture(LEARN_DIR / name)
        for scale in LEARN_SCALES:
            img = full if scale == 1.0 else full.resize(
                (round(full.width * scale), round(full.height * scale)), Image.LANCZOS)
            key = profile(img)
            cards = find_cards(img)
            if len(cards) != len(labels):
                print(f"  {name} x{scale}: found {len(cards)} cards, expected {len(labels)}: skipped")
                continue
            for card, label in zip(cards, labels):
                tb = _title_bits(img, card, key)
                if tb is None:
                    print(f"  {name} x{scale}: no title for {label}")
                    continue
                bits, aspect = tb
                sample = {"bits": bits.astype(int).ravel().tolist(), "aspect": round(float(aspect), 3)}
                if sample not in out.setdefault(label, []):
                    out[label].append(sample)
    TITLES.write_text(json.dumps(out), encoding="utf-8")
    print("learned", {k: len(v) for k, v in out.items()})


def check(paths):
    for p in paths:
        img = _picture(p)
        cards, button = read_screen(img)
        print(p, "%dx%d" % img.size, "" if not button else
              "button %.3f-%.3f%s" % (button[0] / img.width, button[2] / img.width,
                                      " (preview)" if is_preview(img, button) else ""))
        for c in cards:
            print("   ", f"{c['top']:.3f}-{c['bottom']:.3f}", "SEL" if c["selected"] else "   ",
                  c["title"], c["penalty"])


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "learn":
        learn()
    elif len(sys.argv) > 2 and sys.argv[1] == "check":
        check(sys.argv[2:])
    else:
        print(__doc__)
