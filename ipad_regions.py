"""Where a configured region of GSPro's screen is now, in virtual-desktop pixels.

A region is normally given relative to GSPro's window, so it follows the window to any screen and
size: GSPro's panels keep their place against an edge or the middle and scale with the window's
width. `anchor` names that place (top, center or bottom, then left, center or right: "bottom-right";
"center" alone is the middle of both); `x`, `y`, `width` and `height` are fractions of the window's
WIDTH. Against an edge, x / y is the gap to it; on a centred axis it is how far the region's centre
is from the window's (positive right / down).

A region with `left` and `top` is instead fixed pixels on the desktop, whatever the window does.

Standard library only.
"""

VERTICAL = ("top", "center", "bottom")
HORIZONTAL = ("left", "center", "right")
KEYS = ("left", "top", "width", "height")


def _axis(side, start, size, gap, length, first, last):
    if side == first:
        return start + gap
    if side == last:
        return start + size - gap - length
    return round(start + size / 2 + gap - length / 2)


def anchor_of(region):
    """(vertical, horizontal), or ValueError."""
    name = region.get("anchor", "")
    if name == "center":
        return "center", "center"
    v, _, h = str(name).partition("-")
    if v not in VERTICAL or h not in HORIZONTAL:
        raise ValueError("a region's anchor is like \"bottom-right\" or \"center\", not %r" % name)
    return v, h


def resolve(region, window):
    """{left, top, width, height} in pixels, or None when the region follows GSPro's window and
    there is none."""
    if "left" in region and "top" in region:
        return {k: int(region[k]) for k in KEYS}
    v, h = anchor_of(region)
    if not window:
        return None
    unit = window["width"]
    width, height = round(region["width"] * unit), round(region["height"] * unit)
    gap_x, gap_y = region["x"] * unit, region["y"] * unit
    if h != "center":
        gap_x = round(gap_x)
    if v != "center":
        gap_y = round(gap_y)
    return {"left": _axis(h, window["left"], window["width"], gap_x, width, "left", "right"),
            "top": _axis(v, window["top"], window["height"], gap_y, height, "top", "bottom"),
            "width": width, "height": height}


def relative(rect, window, anchor):
    """The window-relative x, y, width and height that put a region at `rect` (desktop pixels):
    what resolve() reads back. For setting a region from a measured box."""
    v, h = anchor_of({"anchor": anchor})

    def gap(side, start, size, at, length, first, last):
        if side == first:
            return at - start
        if side == last:
            return start + size - at - length
        return at + length / 2 - (start + size / 2)

    unit = window["width"]
    x = gap(h, window["left"], window["width"], rect["left"], rect["width"], "left", "right")
    y = gap(v, window["top"], window["height"], rect["top"], rect["height"], "top", "bottom")
    return {k: round(n / unit, 6) for k, n in
            (("x", x), ("y", y), ("width", rect["width"]), ("height", rect["height"]))}


def on_screen(rect, point_is_on_a_screen):
    """True when all four corners of the rect are on a screen. A region that is not (measured on
    another screen setup) must not be used: Windows would move a click to the nearest edge, onto
    whatever is there."""
    if rect["width"] <= 0 or rect["height"] <= 0:
        return False
    xs = (rect["left"], rect["left"] + rect["width"] - 1)
    ys = (rect["top"], rect["top"] + rect["height"] - 1)
    return all(point_is_on_a_screen(x, y) for x in xs for y in ys)
