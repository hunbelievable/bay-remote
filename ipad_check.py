"""Setup: see whether the screen regions land on GSPro's controls, and set the ones that do not.

    python ipad_check.py                      # with GSPro open: boxes drawn on its window
    python ipad_check.py --frame shot.png     # on a picture of GSPro's whole window instead
    python ipad_check.py --box minimap 2188 822 338 544
                                              # a box read off that picture -> the config line

The picture is saved to local/regions.png (git-ignored: it shows the screen, player names
included). With GSPro open, keep it on top: the picture is of whatever is at its window.
"""
import argparse
import sys
from pathlib import Path

import ipad_config as cfg
import ipad_regions

OUT = Path(__file__).resolve().parent / "local" / "regions.png"
COLOURS = ("#ff3b30", "#ffd60a", "#32d74b", "#0a84ff", "#ff375f", "#bf5af2")


def configured():
    """{name: region}, in the order the service uses them."""
    out = {"minimap": cfg.get("ipad.minimap_region")}
    for r in cfg.get("ipad.onscreen_regions"):
        out[r["label"]] = r
    return out


def draw(picture, window, regions):
    """Draw each region on `picture` (GSPro's window, whose desktop rect is `window`). Returns
    [(name, rect in the picture's pixels, whether it is wholly inside the window)]."""
    from PIL import ImageDraw
    d = ImageDraw.Draw(picture)
    width = max(2, picture.width // 640)
    out = []
    for i, (name, region) in enumerate(regions.items()):
        r = ipad_regions.resolve(region, window)
        left, top = r["left"] - window["left"], r["top"] - window["top"]
        box = {"left": left, "top": top, "width": r["width"], "height": r["height"]}
        inside = left >= 0 and top >= 0 and left + r["width"] <= window["width"] and top + r["height"] <= window["height"]
        colour = COLOURS[i % len(COLOURS)]
        d.rectangle([left, top, left + r["width"] - 1, top + r["height"] - 1], outline=colour, width=width)
        d.text((left + width + 4, top + width + 2), name, fill=colour, font_size=max(14, picture.width // 80))
        out.append((name, box, inside))
    return out


def config_line(name, box, window):
    """The config setting for a box (left, top, width, height in the window's own pixels), kept
    at the place on the window its current setting names."""
    regions = configured()
    if name not in regions:
        raise SystemExit("no region %r: one of %s" % (name, ", ".join(regions)))
    current = regions[name]
    anchor = current.get("anchor") or ("bottom-right" if name == "minimap" else "center")
    rect = dict(zip(ipad_regions.KEYS, box))
    rect["left"] += window["left"]
    rect["top"] += window["top"]
    r = ipad_regions.relative(rect, window, anchor)
    body = 'anchor = "%s", x = %s, y = %s, width = %s, height = %s' % (
        anchor, r["x"], r["y"], r["width"], r["height"])
    if name == "minimap":
        return "minimap_region = { %s }" % body
    return "# region %s\n%s" % (name, body.replace(", ", "\n"))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--frame", help="a picture of GSPro's whole window")
    ap.add_argument("--box", nargs=5, metavar=("NAME", "LEFT", "TOP", "WIDTH", "HEIGHT"))
    args = ap.parse_args(argv)
    from PIL import Image

    window = None
    if not args.frame:
        import gspro_window
        window = gspro_window.find()
    if args.frame or (args.box and not window):
        source = args.frame or OUT.with_name("window.png")
        if not Path(source).is_file():
            raise SystemExit("GSPro is not open and there is no picture: use --frame")
        picture = Image.open(source).convert("RGB")
        window = {"left": 0, "top": 0, "width": picture.width, "height": picture.height}
    elif not window:
        raise SystemExit("GSPro is not open (or is minimised). Open it, or use --frame.")
    else:
        import mss
        with mss.MSS() as sct:
            shot = sct.grab({k: window[k] for k in ipad_regions.KEYS})
        picture = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")

    if args.box:
        name, *numbers = args.box
        print(config_line(name, [int(n) for n in numbers], window))
        print("\nPut it in config.toml under [ipad] (for A-D, copy every [[ipad.onscreen_regions]]\n"
              "entry from config.example.toml: the list is replaced as a whole), then run this again.")
        return 0

    OUT.parent.mkdir(exist_ok=True)
    picture.save(OUT.with_name("window.png"))            # clean copy, for reading boxes off
    results = draw(picture, window, configured())
    picture.save(OUT)
    print("GSPro window %dx%d" % (window["width"], window["height"]))
    for name, box, inside in results:
        print("  %-8s left %5d  top %5d  %4d x %4d%s" % (
            name, box["left"], box["top"], box["width"], box["height"], "" if inside else "   OUTSIDE THE WINDOW"))
    print("Boxes drawn on %s\nUnmarked picture: %s" % (OUT, OUT.with_name("window.png")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
