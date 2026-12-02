"""
iPad companion WebSocket server — port 8765.
The iPad page is served by ipad_http.py (same process) at http://<PC-IP>:7484/.
This process handles real-time state push, keystroke injection, and
minimap screen capture (streamed to clients subscribed to the Map tab).

Protocol (server → client):
  {"type": "state",   "data": {...}}      every second
  {"type": "minimap", "img": "data:..."}  ~8fps to minimap subscribers

Protocol (client → server):
  {"type": "key",       "key": "i"}
  {"type": "key",       "key": "m", "ctrl": true}
  {"type": "subscribe", "topic": "minimap"}
  {"type": "subscribe", "topic": "minimap_off"}
"""
import asyncio, json, pathlib, threading, time, urllib.request
import win32gui, win32api, win32con
import pynput.keyboard as kb
import pynput.mouse    as mb
import websockets

import ipad_config as cfg  # noqa: E402
import gspro_window  # noqa: E402
import relief_cards  # noqa: E402
import ipad_http  # noqa: E402
import ipad_input  # noqa: E402
import ipad_regions  # noqa: E402
import webguard  # noqa: E402

WS_PORT   = cfg.get("server.ws_port")
HTTP_PORT = cfg.get("server.port")
API_URL   = "http://127.0.0.1:%d" % cfg.get("api.port")           # bay-api, on this PC
GSPRO_WIN = cfg.get("screen.gspro_window_title")

# ── Minimap capture config ([ipad] in config.toml) ───────────────────────────
# Where GSPro's minimap is: relative to GSPro's window, or fixed pixels (see
# ipad_regions.py and config.example.toml).
MINIMAP_REGION = dict(cfg.get("ipad.minimap_region"))
MINIMAP_FPS    = cfg.get("ipad.minimap_fps")
RF_FPS         = cfg.get("ipad.rangefinder_fps")    # rangefinder capture — needs to keep up with key-repeat movement
RF_CROP        = cfg.get("ipad.rangefinder_crop")   # crop this fraction from each edge (0.075 × 2 sides ≈ 15% zoom in)

# ── On-screen UI regions (no hotkey — tap-to-click via iPad) ─────────────────
# Each entry: (label, region). Order matters: the concede/confirm
# helpers below click into the third (C) and fourth (D) by position.
ONSCREEN_REGIONS = [(r["label"], dict(r)) for r in cfg.get("ipad.onscreen_regions")]
for _r in [MINIMAP_REGION] + [r for _label, r in ONSCREEN_REGIONS]:
    ipad_regions.resolve(_r, None)      # a misspelt anchor stops the start, not the first tap
ONSCREEN_FPS = cfg.get("ipad.onscreen_fps")

try:
    import mss as _mss_mod
    from PIL import Image as _PIL_Image
    import io as _io, base64 as _b64
    _minimap_ok = True
    print("[ipad] minimap capture ready (mss + Pillow)")
except ImportError as _err:
    _minimap_ok = False
    print(f"[ipad] minimap capture disabled ({_err}) — pip install mss Pillow")

def _capture_frame(sct) -> str | None:
    """Capture the MINIMAP_REGION and return a JPEG data URI."""
    rect = _rect_of("minimap", MINIMAP_REGION)
    if not rect:
        return None
    try:
        shot = sct.grab(rect)
        img  = _PIL_Image.frombytes("RGBA", shot.size, shot.bgra, "raw", "BGRA").convert("RGB")
        buf  = _io.BytesIO()
        img.save(buf, "JPEG", quality=70)
        return "data:image/jpeg;base64," + _b64.b64encode(buf.getvalue()).decode()
    except Exception:
        return None

def _rf_crop_rect() -> tuple[int,int,int,int] | None:
    """Return the cropped window rect (left, top, width, height) used for RF capture and coord mapping."""
    if not _hwnd:
        return None
    l, t, r, b = win32gui.GetWindowRect(_hwnd)
    w, h = r - l, b - t
    if w <= 0 or h <= 0:
        return None
    mx, my = int(w * RF_CROP), int(h * RF_CROP)
    return (l + mx, t + my, w - 2*mx, h - 2*my)

def _capture_rf_frame(sct) -> str | None:
    """Capture the cropped GSPro window and return a scaled JPEG data URI."""
    cr = _rf_crop_rect()
    if not cr:
        return None
    cl, ct, cw, ch = cr
    try:
        shot = sct.grab({"left": cl, "top": ct, "width": cw, "height": ch})
        img  = _PIL_Image.frombytes("RGBA", shot.size, shot.bgra, "raw", "BGRA").convert("RGB")
        max_w = 960
        if img.width > max_w:
            ratio = max_w / img.width
            img = img.resize((max_w, int(img.height * ratio)), _PIL_Image.LANCZOS)
        buf = _io.BytesIO()
        img.save(buf, "JPEG", quality=60)
        return "data:image/jpeg;base64," + _b64.b64encode(buf.getvalue()).decode()
    except Exception:
        return None

# GSPro's whole window as one more "region", after the configured ones. Its relief
# screen (OB, water, lateral, drop zone, as-it-lies) is a full-screen map with a
# numbered list, driven by number keys + Return, so the iPad reads the window
# itself, whatever its size (4:3 or 16:9), and sends keys. Found by the window
# (gspro_window.py), never by configured pixels.
_win_cache = {"t": 0.0, "rect": None}

def _gspro_rect() -> dict | None:
    now = time.time()
    if now - _win_cache["t"] > 3.0:
        _win_cache["t"] = now
        try:
            r = gspro_window.find()
        except Exception:
            r = None
        _win_cache["rect"] = ({k: r[k] for k in ("left", "top", "width", "height")}
                              if r else None)
    return _win_cache["rect"]

# Where GSPro's picture is inside its window, as (left, right) fractions of the window's
# width, from the last grab: a 4:3 picture on a wider screen has a black bar at each side.
_picture_x = {"v": (0.0, 1.0)}

def _picture_rect() -> dict | None:
    """GSPro's picture in desktop pixels: what the relief view's fractions are of."""
    reg = _gspro_rect()
    if not reg:
        return None
    x0, x1 = _picture_x["v"]
    return {"left": reg["left"] + round(x0 * reg["width"]), "top": reg["top"],
            "width": round((x1 - x0) * reg["width"]), "height": reg["height"]}

_off_screen: set = set()     # regions already reported, so the log says it once

def _point_on_a_screen(x: int, y: int) -> bool:
    return bool(win32api.MonitorFromPoint((x, y), 0))          # 0 = none: do not pick the nearest

def _rect_of(name: str, region: dict) -> dict | None:
    """Where a configured region is now, or None: no GSPro window to follow, or the
    region is not on a screen."""
    rect = ipad_regions.resolve(region, _gspro_rect())
    if not rect:
        return None
    if not ipad_regions.on_screen(rect, _point_on_a_screen):
        if name not in _off_screen:
            _off_screen.add(name)
            print(f"[ipad] region {name} is not on a screen ({rect}): not used. See config.example.toml.",
                  flush=True)
        return None
    _off_screen.discard(name)
    return rect

def _region_rect(idx: int) -> dict | None:
    """Pixel rect of onscreen region idx; the index past the configured ones is
    GSPro's window."""
    if 0 <= idx < len(ONSCREEN_REGIONS):
        label, region = ONSCREEN_REGIONS[idx]
        return _rect_of(label, region)
    if idx == len(ONSCREEN_REGIONS):
        return _gspro_rect()
    return None

# Where the relief screen's pieces sit, as fractions of GSPro's picture (GSPro 4.2.1, 4:3
# and 16:9 captures). Each is cropped out at a size a tablet can read.
#   banner = what happened (WATER HAZARD +1 STROKE) and the line under it, without the
#   keyboard hints; list = the numbered options and bar = GSPro's bottom bar, both shown and
#   tapped through only when the screen cannot be read.
#   map = the course view while choosing (clear of the list and bar; a drag pans it).
#   preview = the golfer's view from the drop: centred, down to below the ball.
WIN_CROPS = {
    "4x3":  {"banner": (0.265, 0.016, 0.735, 0.079), "list": (0.0225, 0.157, 0.2485, 0.520),
             "map":    (0.262, 0.115, 1.000, 0.922), "preview": (0.290, 0.115, 0.710, 0.975),
             "bar":    (0.32, 0.925, 0.90, 0.990)},
    "16x9": {"banner": (0.285, 0.017, 0.715, 0.088), "list": (0.0185, 0.179, 0.2145, 0.590),
             "map":    (0.225, 0.125, 1.000, 0.915), "preview": (0.250, 0.125, 0.750, 0.985),
             "bar":    (0.30, 0.915, 0.85, 0.990)},
}
CROP_WIDTH = {"banner": 800, "list": 450, "map": 960, "bar": 800}    # pixels, at most


def _shape(rect) -> str:
    return "16x9" if rect["width"] / rect["height"] > 1.5 else "4x3"


# What the last grab showed: a preview of the drop, or the options.
_view = {"preview": False}

_list_bottom = {"v": None}   # where the options panel really ends, from the last frame

def _crops_for(rect) -> dict:
    c = dict(WIN_CROPS[_shape(rect)])
    preview = c.pop("preview")
    if _view["preview"]:
        c["map"] = preview
    if _list_bottom["v"]:
        x0, y0, x1, _ = c["list"]
        c["list"] = (x0, y0, x1, _list_bottom["v"])
    if _bar_x["v"]:
        _, y0, _, y1 = c["bar"]
        c["bar"] = (_bar_x["v"][0], y0, _bar_x["v"][1], y1)
    return c

# The panel's height is its header plus one card per option, so its bottom is one of a
# few known places. A raw reading is snapped to the nearest, and the crop only changes
# once the same snapped value has been seen for 3 frames running: dragging the map moves
# the scenery behind the panel and made the raw reading jump (the list kept resizing).
# (bottom of a 4-option panel, height of one more option), as window fractions.
PANEL_STEP = {"4x3": (0.4167, 0.0634), "16x9": (0.473, 0.0718)}
# panel bottom -> last card's bottom edge, less a hair: the crop is the cards only
# (no "RELIEF OPTIONS" title, no panel frame, nothing of the course behind)
CARD_TRIM = {"4x3": 0.010, "16x9": 0.012}
_settle = {"cand": None, "n": 0, "miss": 0}

# The bottom bar moves with the screen: on the options view it sits left of centre and
# grows right (Flag Line adds FURTHER BACK / CLOSER); in a preview (ALL OPTIONS, FURTHER
# BACK, CLOSER, CONFIRM DROP) it sits against the right edge. So find its edges: its
# frame is a flat dark-navy band just above the buttons, the course behind is not.
# (y band inside the bar's top padding, as window fractions)
BAR_BAND = {"4x3": (0.9306, 0.9343), "16x9": (0.9205, 0.9255)}
_bar_x = {"v": None}
_bar_settle = {"cand": None, "n": 0, "miss": 0}

def _bar_edges(img, key):
    try:
        import numpy as np
        w, h = img.size
        y0, y1 = BAR_BAND[key]
        a = np.asarray(img.crop((0, int(y0 * h), w, max(int(y1 * h), int(y0 * h) + 2)))).astype("float32")
        m = a.mean(axis=0)                       # columns x rgb
        navy = (m.max(axis=1) < 60) & (m[:, 2] > m[:, 0] + 4) & (a.std(axis=0).max(axis=1) < 10)
        best, run, gap, start = (0, 0), 0, 0, 0
        for i, ok in enumerate(navy):
            if ok:
                if run == 0:
                    start = i
                run, gap = run + 1, 0
            elif run:
                gap += 1
                if gap > 12:
                    if i - gap - start > best[1] - best[0]:
                        best = (start, i - gap)
                    run = gap = 0
        if run and len(navy) - gap - start > best[1] - best[0]:
            best = (start, len(navy) - gap)
        if best[1] - best[0] < 0.15 * w:
            return None
        return (max(0.0, best[0] / w - 0.004), min(1.0, best[1] / w + 0.004))
    except Exception:
        return None

def _settle_bar(edges):
    if edges is None:
        _bar_settle["miss"] += 1
        if _bar_settle["miss"] >= 15:
            _bar_x["v"], _bar_settle["cand"], _bar_settle["n"] = None, None, 0
        return
    _bar_settle["miss"] = 0
    cand = (round(edges[0], 3), round(edges[1], 3))
    c = _bar_settle["cand"]
    if c and abs(c[0] - cand[0]) < 0.01 and abs(c[1] - cand[1]) < 0.01:
        _bar_settle["n"] += 1
    else:
        _bar_settle["cand"], _bar_settle["n"] = cand, 1
    if _bar_settle["n"] >= 3 or _bar_x["v"] is None:
        _bar_x["v"] = cand

def _settle_list_bottom(raw):
    if raw is None:
        _settle["miss"] += 1
        if _settle["miss"] >= 15:
            _list_bottom["v"], _settle["cand"], _settle["n"] = None, None, 0
        return
    _settle["miss"] = 0
    cand = round(raw + 0.002, 4)
    c = _settle["cand"]
    if c is not None and abs(c - cand) < 0.004:
        _settle["n"] += 1
    else:
        _settle["cand"], _settle["n"] = cand, 1
    if _settle["n"] >= 3 or _list_bottom["v"] is None:
        _list_bottom["v"] = cand

def _uri(img, q=65) -> str:
    buf = _io.BytesIO()
    img.save(buf, "JPEG", quality=q)
    return "data:image/jpeg;base64," + _b64.b64encode(buf.getvalue()).decode()

def _png(img) -> str:
    buf = _io.BytesIO()
    img.save(buf, "PNG")
    return "data:image/png;base64," + _b64.b64encode(buf.getvalue()).decode()

def _card_payload(img, cards) -> list:
    """What the iPad needs to draw one button per option: the title (None when not
    recognised: it then shows the card's own picture), the cost, which is selected, and a
    picture of the lines under the title (distance to pin...) or of the whole card, with
    that picture's height as a fraction of GSPro's."""
    out = []
    for c in cards:
        known = c["title"] is not None
        if known:
            pic = relief_cards.detail_image(img, c)
        else:
            pic = img.crop(relief_cards.text_box(img, c))
        out.append({"title": c["title"], "penalty": c["penalty"], "selected": c["selected"],
                    "img": None if pic is None else (_png(pic) if known else _uri(pic, 75)),
                    "h": 0 if pic is None else round(pic.height / img.height, 5)})
    return out

def _button_picture(img, box) -> tuple[str, str]:
    """(picture, fill colour) of GSPro's blue button, a few pixels in from its edge: the
    page shows its words on a button of the same colour."""
    inset = max(3, round(img.height / 360))
    x0, y0, x1, y1 = box
    c = img.crop((x0 + inset, y0 + inset, x1 - inset, y1 - inset))
    return _uri(c, 90), "#%02x%02x%02x" % c.getpixel((2, 2))[:3]

def _window_payload(img) -> dict:
    """What the iPad's relief view shows, from a grab of GSPro's window."""
    out = {"label": "GSPro", "img": None, "crops": {}, "cards": [], "primary": None,
           "preview": False, "recenter": False}
    box = relief_cards.content_box(img)
    _picture_x["v"] = (box[0] / img.width, box[2] / img.width)
    if box != (0, 0) + img.size:
        img = img.crop(box)
    w, h = img.size
    key = _shape({"width": w, "height": h})
    cards, button = relief_cards.read_screen(img)
    if button:
        _view["preview"] = relief_cards.is_preview(img, button)
        out["primary"], out["primary_fill"] = _button_picture(img, button)
    elif not cards:
        _view["preview"] = False
    out["preview"] = bool(cards) and _view["preview"]
    _settle_list_bottom(cards[-1]["bottom"] if cards else None)
    out["cards"] = _card_payload(img, cards)
    _settle_bar(_bar_edges(img, key))
    out["recenter"] = bool(button and not out["preview"] and _bar_x["v"])
    for name, (x0, y0, x1, y1) in _crops_for({"width": w, "height": h}).items():
        c = img.crop((int(x0 * w), int(y0 * h), int(x1 * w), int(y1 * h)))
        k = min(1.0, CROP_WIDTH[name] / c.width)
        if k < 1.0:
            c = c.resize((max(1, int(c.width * k)), max(1, int(c.height * k))),
                         _PIL_Image.BILINEAR, reducing_gap=2.0)
        out["crops"][name] = _uri(c, 68)
    return out

def _capture_window_frame(sct) -> dict:
    empty = {"label": "GSPro", "img": None, "crops": {}, "cards": [], "primary": None,
             "preview": False, "recenter": False}
    reg = _gspro_rect()
    if not reg:
        return empty
    try:
        shot = sct.grab(reg)
        return _window_payload(
            _PIL_Image.frombytes("RGBA", shot.size, shot.bgra, "raw", "BGRA").convert("RGB"))
    except Exception as e:
        print(f"[ipad] relief view: {e!r}", flush=True)
        return empty

def _capture_onscreen_frames(sct) -> list:
    """Capture all ONSCREEN_REGIONS, then GSPro's window; return list of {label, img}."""
    results = []
    for label, _region in ONSCREEN_REGIONS:
        # The configured strips (A-D) are no longer shown: the iPad's RELIEF tab uses only
        # GSPro's window (last entry). They stay in config for qbomb's clicks, so they are
        # kept in the list (the window's index follows them) but not captured.
        results.append({"label": label, "img": None})
    results.append(_capture_window_frame(sct))
    return results

def _click_region(region_idx: int, rx: float, ry: float):
    """Helper: move cursor to (rx,ry) within a region and left-click."""
    reg = _region_rect(region_idx)
    if not reg or not focus_gspro():     # never click whatever else is on top
        return
    x = int(reg["left"] + rx * reg["width"])
    y = int(reg["top"]  + ry * reg["height"])
    win32api.SetCursorPos((x, y))
    win32api.mouse_event(win32con.MOUSEEVENTF_LEFTDOWN, 0, 0)
    time.sleep(0.05)
    win32api.mouse_event(win32con.MOUSEEVENTF_LEFTUP, 0, 0)

def _win_point(rx: float, ry: float, crop: str | None) -> tuple[int, int] | None:
    """A desktop point from a tap on GSPro's picture (rx, ry in 0-1) or on one of its
    crops (map / list / bar)."""
    reg = _picture_rect()
    if not reg:
        return None
    if crop:
        box = _crops_for(reg).get(crop)
        if not box:
            return None
        x0, y0, x1, y1 = box
        rx, ry = x0 + rx * (x1 - x0), y0 + ry * (y1 - y0)
    return int(reg["left"] + rx * reg["width"]), int(reg["top"] + ry * reg["height"])

def win_click(rx: float, ry: float, crop: str | None = None):
    """GSPro's 4.1.9 overlays ignore a fast synthetic click (press tint, nothing fires):
    step the pointer there, hover, then press for a moment."""
    pt = _win_point(rx, ry, crop)
    if not pt:
        return
    focus_gspro()
    win32api.SetCursorPos(pt)
    time.sleep(0.3)
    win32api.mouse_event(win32con.MOUSEEVENTF_LEFTDOWN, 0, 0)
    time.sleep(0.2)
    win32api.mouse_event(win32con.MOUSEEVENTF_LEFTUP, 0, 0)
    print(f"[ipad] window click {crop or 'map'} {rx:.2f},{ry:.2f}")

def win_down(rx: float, ry: float, crop: str | None = None):
    pt = _win_point(rx, ry, crop)
    if pt:
        focus_gspro()
        win32api.SetCursorPos(pt)
        win32api.mouse_event(win32con.MOUSEEVENTF_LEFTDOWN, 0, 0)

def win_move(rx: float, ry: float, crop: str | None = None):
    pt = _win_point(rx, ry, crop)
    if pt:
        win32api.SetCursorPos(pt)

def win_up():
    win32api.mouse_event(win32con.MOUSEEVENTF_LEFTUP, 0, 0)

def win_scroll(ticks: int):
    """Zoom the 4.1.9 map: wheel ticks (+ in, - out) over the middle of the window."""
    pt = _win_point(0.5, 0.5, "map")
    if not pt:
        return
    focus_gspro()
    win32api.SetCursorPos(pt)
    win32api.mouse_event(win32con.MOUSEEVENTF_WHEEL, 0, 0, int(ticks) * 120)

# GSPro's RECENTER button has no key: its middle is this far right of the bottom bar's left
# edge, and this far down (fractions of the picture).
RECENTER = {"4x3": (0.1235, 0.956), "16x9": (0.106, 0.950)}

def win_recenter():
    """Click RECENTER (after a drag or zoom). Only on the options view, where it is."""
    reg = _picture_rect()
    if not reg or _view["preview"] or not _bar_x["v"]:
        return
    dx, y = RECENTER[_shape(reg)]
    win_click(_bar_x["v"][0] + 0.004 + dx, y)

def qbomb():
    """BOZ's Q BOMB — open shot options in C, select concede, confirm in D."""
    _click_region(2, 0.5, 0.9)   # bottom of C → open shot options
    time.sleep(0.6)
    _click_region(2, 0.5, 0.6)   # 60% down C → concede
    time.sleep(0.5)
    _click_region(3, 0.25, 0.5)  # left-centre of D → confirm
    print("[ipad] qbomb fired")

def onscreen_click(region_idx: int, rx: float, ry: float, crop: str | None = None):
    """Click at normalized (rx, ry) within the given ONSCREEN_REGIONS entry."""
    if region_idx < 0 or region_idx > len(ONSCREEN_REGIONS):
        return
    if region_idx == len(ONSCREEN_REGIONS):
        win_click(rx, ry, crop)
        return
    _click_region(region_idx, rx, ry)
    print(f"[ipad] onscreen click region={region_idx} rx={rx:.2f} ry={ry:.2f}")

# ── GSPro window focus ────────────────────────────────────────────────────────

_hwnd = None

def find_gspro():
    global _hwnd
    hwnd = win32gui.FindWindow(None, GSPRO_WIN)
    if hwnd:
        _hwnd = hwnd
        print(f"[ipad] GSPro: hwnd={hwnd:#010x}")
    else:
        print(f"[ipad] WARNING: GSPro window not found; will retry on first keystroke")

def focus_gspro() -> bool:
    global _hwnd
    if not _hwnd:
        _hwnd = win32gui.FindWindow(None, GSPRO_WIN)
    if _hwnd:
        try:
            win32gui.SetForegroundWindow(_hwnd)
            time.sleep(0.05)
            return True
        except Exception:
            _hwnd = None
    print("[ipad] Could not focus GSPro")
    return False

# ── Keystroke injection ───────────────────────────────────────────────────────

_kb    = kb.Controller()
_mouse = mb.Controller()

SPECIAL = {
    "left": kb.Key.left, "right": kb.Key.right,
    "up":   kb.Key.up,   "down":  kb.Key.down,
    "esc":  kb.Key.esc,  "space": kb.Key.space,
    "backspace": kb.Key.backspace, "tab": kb.Key.tab,
    "enter": kb.Key.enter,
    **{f"f{n}": getattr(kb.Key, f"f{n}") for n in range(1, 13)},
}

def _minimap_coords(rx: float, ry: float) -> tuple[int, int] | None:
    rect = _rect_of("minimap", MINIMAP_REGION)
    if not rect:
        return None
    return (
        int(rect["left"] + rx * rect["width"]),
        int(rect["top"]  + ry * rect["height"]),
    )

_minimap_held = False    # the button is down on the map: only then move or release it

def minimap_down(rx: float, ry: float):
    global _minimap_held
    pt = _minimap_coords(rx, ry)
    if not pt or not focus_gspro():
        return
    win32api.SetCursorPos(pt)
    win32api.mouse_event(win32con.MOUSEEVENTF_LEFTDOWN, 0, 0)
    _minimap_held = True

def minimap_move(rx: float, ry: float):
    pt = _minimap_coords(rx, ry)
    if pt and _minimap_held:
        win32api.SetCursorPos(pt)

def minimap_up():
    global _minimap_held
    if _minimap_held:
        win32api.mouse_event(win32con.MOUSEEVENTF_LEFTUP, 0, 0)
        _minimap_held = False

def _rf_coords(rx: float, ry: float) -> tuple[int, int] | None:
    cr = _rf_crop_rect()
    if not cr:
        return None
    cl, ct, cw, ch = cr
    return (int(cl + rx * cw), int(ct + ry * ch))

def rf_down(rx: float, ry: float):
    c = _rf_coords(rx, ry)
    if not c:
        return
    focus_gspro()
    win32api.SetCursorPos(c)
    _mouse.press(mb.Button.left)

def rf_delta(dnx: float, dny: float):
    """Send relative mouse movement while button is held (drag delta)."""
    cr = _rf_crop_rect()
    if not cr:
        return
    _, _, cw, ch = cr
    dx = int(dnx * cw)
    dy = int(dny * ch)
    win32api.mouse_event(win32con.MOUSEEVENTF_MOVE, dx, dy)

def rf_up():
    _mouse.release(mb.Button.left)

def inject_key(k: str, ctrl: bool = False, shift: bool = False):
    if not focus_gspro():
        return
    key = SPECIAL.get(k.lower(), k)
    mods = ([kb.Key.ctrl] if ctrl else []) + ([kb.Key.shift] if shift else [])
    if mods:
        with _kb.pressed(*mods):
            _kb.tap(key)
    else:
        _kb.tap(key)
    label = ("ctrl+" if ctrl else "") + ("shift+" if shift else "") + k
    print(f"[ipad] key: {label}")

# ── Game state ──────────────────────────────────────────────────────────────
# From bay-api's /v1/state: the round, the turn, the last shot, and the GSPro dialog
# waiting on a tap (hazard options, a scramble pick, or a relief menu the capture project
# infers from the log). This service has no database of its own.

_health = {"ws_listening": False, "api_ok": None}


def get_state() -> dict:
    """The API's /v1/state, plus `prompt`: its open dialog with an id that stays the same
    while it is open, which the page follows. {"error": ...} when the API does not answer."""
    try:
        with urllib.request.urlopen(API_URL + "/v1/state", timeout=2) as r:
            state = json.loads(r.read())
    except Exception as e:
        _health["api_ok"] = False
        return {"error": "API: %s" % e}
    _health["api_ok"] = True
    d = state.get("dialog")
    state["prompt"] = {"id": "%s@%s" % (d["kind"], d["opened_at"]), "kind": d["kind"]} if d else None
    return state


# ── WebSocket handler ─────────────────────────────────────────────────────────

_clients:          set = set()
_minimap_clients:  set = set()   # clients currently on the Map tab
_rf_clients:       set = set()   # clients with rangefinder overlay open
_onscreen_clients: set = set()   # clients on the UI tab

def ws_refusal(ws) -> str | None:
    """Why this WebSocket is refused: only the iPad page (or a program, which sends no
    Origin) may drive GSPro."""
    request = getattr(ws, "request", None)                       # websockets 14+
    headers = request.headers if request else ws.request_headers  # older releases
    return webguard.refusal(headers.get_all("Host"), headers.get_all("Origin"), (HTTP_PORT,))

async def handler(ws):
    why = ws_refusal(ws)
    if why:
        print(f"[webguard] refused WebSocket: {why}", flush=True)
        await ws.close(1008, "refused")
        return
    _clients.add(ws)
    print(f"[ipad] connected ({len(_clients)})")
    try:
        state = await asyncio.get_event_loop().run_in_executor(None, get_state)
        await ws.send(json.dumps({"type": "state", "data": state}))
        async for raw in ws:
            try:
                cmd = json.loads(raw)
            except Exception:
                continue
            cmd = ipad_input.clean(cmd)
            if cmd is None:
                print(f"[ipad] ignored a message the page does not send: {raw[:120]!r}", flush=True)
                continue
            t = cmd.get("type")
            if t == "key":
                await asyncio.get_event_loop().run_in_executor(
                    None, inject_key,
                    cmd.get("key", ""),
                    bool(cmd.get("ctrl")),
                    bool(cmd.get("shift")),
                )
            elif t == "minimap_down":
                await asyncio.get_event_loop().run_in_executor(
                    None, minimap_down,
                    float(cmd.get("rx", 0.5)),
                    float(cmd.get("ry", 0.5)),
                )
            elif t == "minimap_move":
                await asyncio.get_event_loop().run_in_executor(
                    None, minimap_move,
                    float(cmd.get("rx", 0.5)),
                    float(cmd.get("ry", 0.5)),
                )
            elif t == "minimap_up":
                await asyncio.get_event_loop().run_in_executor(None, minimap_up)
            elif t == "rf_down":
                await asyncio.get_event_loop().run_in_executor(
                    None, rf_down,
                    float(cmd.get("rx", 0.5)),
                    float(cmd.get("ry", 0.5)),
                )
            elif t == "rf_delta":
                await asyncio.get_event_loop().run_in_executor(
                    None, rf_delta,
                    float(cmd.get("dnx", 0)),
                    float(cmd.get("dny", 0)),
                )
            elif t == "rf_up":
                await asyncio.get_event_loop().run_in_executor(None, rf_up)
            elif t == "macro":
                name = cmd.get("name", "")
                if name == "qbomb":
                    await asyncio.get_event_loop().run_in_executor(None, qbomb)
            elif t == "onscreen_click":
                await asyncio.get_event_loop().run_in_executor(
                    None, onscreen_click,
                    int(cmd.get("region", 0)),
                    float(cmd.get("rx", 0.5)),
                    float(cmd.get("ry", 0.5)),
                    cmd.get("crop") or None,
                )
            elif t == "win_down":
                await asyncio.get_event_loop().run_in_executor(
                    None, win_down, float(cmd.get("rx", 0.5)), float(cmd.get("ry", 0.5)), "map")
            elif t == "win_move":
                await asyncio.get_event_loop().run_in_executor(
                    None, win_move, float(cmd.get("rx", 0.5)), float(cmd.get("ry", 0.5)), "map")
            elif t == "win_up":
                await asyncio.get_event_loop().run_in_executor(None, win_up)
            elif t == "win_recenter":
                await asyncio.get_event_loop().run_in_executor(None, win_recenter)
            elif t == "win_scroll":
                await asyncio.get_event_loop().run_in_executor(
                    None, win_scroll, int(cmd.get("ticks", 0)))
            elif t == "subscribe":
                topic = cmd.get("topic", "")
                if topic == "minimap":
                    _minimap_clients.add(ws)
                elif topic == "minimap_off":
                    _minimap_clients.discard(ws)
                elif topic == "rf":
                    _rf_clients.add(ws)
                elif topic == "rf_off":
                    _rf_clients.discard(ws)
                elif topic == "onscreen":
                    _onscreen_clients.add(ws)
                elif topic == "onscreen_off":
                    _onscreen_clients.discard(ws)
    except Exception:
        pass
    finally:
        _clients.discard(ws)
        _minimap_clients.discard(ws)
        _rf_clients.discard(ws)
        _onscreen_clients.discard(ws)
        print(f"[ipad] disconnected ({len(_clients)})")

_last_prompt = None

async def broadcast():
    while True:
        await asyncio.sleep(1)
        if not _clients:
            continue
        state = await asyncio.get_event_loop().run_in_executor(None, get_state)
        global _last_prompt
        pr = state.get("prompt") if isinstance(state, dict) else None
        pid = pr["id"] if pr else None
        if pid != _last_prompt:
            print(f"[ipad] relief/prompt {'OPEN ' + str(pr) if pr else 'closed'} "
                  f"(clients {len(_clients)}, error {state.get('error') if isinstance(state, dict) else None})", flush=True)
            _last_prompt = pid
        msg = json.dumps({"type": "state", "data": state})
        for ws in list(_clients):
            try:
                await ws.send(msg)
            except Exception:
                pass

async def broadcast_minimap():
    if not _minimap_ok:
        return
    interval = 1.0 / MINIMAP_FPS
    sct = _mss_mod.MSS()
    try:
        while True:
            await asyncio.sleep(interval)
            if not _minimap_clients:
                continue
            frame = await asyncio.get_event_loop().run_in_executor(None, _capture_frame, sct)
            if frame is None:
                continue
            msg = json.dumps({"type": "minimap", "img": frame})
            for ws in list(_minimap_clients):
                try:
                    await ws.send(msg)
                except Exception:
                    _minimap_clients.discard(ws)
    finally:
        sct.close()

async def broadcast_rf():
    if not _minimap_ok:
        return
    interval = 1.0 / RF_FPS
    sct = _mss_mod.MSS()
    try:
        while True:
            await asyncio.sleep(interval)
            if not _rf_clients:
                continue
            frame = await asyncio.get_event_loop().run_in_executor(None, _capture_rf_frame, sct)
            if frame is None:
                continue
            msg = json.dumps({"type": "rf", "img": frame})
            for ws in list(_rf_clients):
                try:
                    await ws.send(msg)
                except Exception:
                    _rf_clients.discard(ws)
    finally:
        sct.close()

async def broadcast_onscreen():
    if not _minimap_ok:
        return
    interval = 1.0 / ONSCREEN_FPS
    sct = _mss_mod.MSS()
    try:
        while True:
            await asyncio.sleep(interval)
            if not _onscreen_clients:
                continue
            frames = await asyncio.get_event_loop().run_in_executor(None, _capture_onscreen_frames, sct)
            msg = json.dumps({"type": "onscreen", "frames": frames})
            for ws in list(_onscreen_clients):
                try:
                    await ws.send(msg)
                except Exception:
                    _onscreen_clients.discard(ws)
    finally:
        sct.close()

async def main():
    gspro_window.dpi_aware()     # window and cursor positions in physical pixels, from the start
    find_gspro()
    ipad_http.HEALTH = lambda: {"ok": True, **_health, "clients": len(_clients)}
    threading.Thread(target=ipad_http.serve, args=(HTTP_PORT,), daemon=True, name="ipad-http").start()
    import socket
    hostname = socket.gethostname()
    addrs    = socket.getaddrinfo(hostname, None, socket.AF_INET)
    ips      = sorted({a[4][0] for a in addrs} | {"127.0.0.1"})
    print("[ipad] Listening on all interfaces -- open on the iPad using your WiFi IP:", flush=True)
    for ip in ips:
        print(f"[ipad]   http://{ip}:{HTTP_PORT}/", flush=True)
    async with websockets.serve(handler, "0.0.0.0", WS_PORT):
        _health["ws_listening"] = True
        await asyncio.gather(broadcast(), broadcast_minimap(), broadcast_rf(), broadcast_onscreen())

if __name__ == "__main__":
    asyncio.run(main())
