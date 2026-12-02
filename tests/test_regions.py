"""Screen regions follow GSPro's window, and one that is off the screen is not used."""
import os
import sys
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import ipad_regions as regions  # noqa: E402

DEFAULTS = tomllib.loads((ROOT / "config.example.toml").read_text(encoding="utf-8"))["ipad"]


def window(left, top, width, height):
    return {"left": left, "top": top, "width": width, "height": height}


class Defaults(unittest.TestCase):
    def test_they_give_the_pixels_measured_on_a_4_3_screen_left_of_the_primary(self):
        w = window(-6720, 0, 2880, 2160)
        self.assertEqual(regions.resolve(DEFAULTS["minimap_region"], w), window(-4258, 1458, 379, 619))
        got = {r["label"]: regions.resolve(r, w) for r in DEFAULTS["onscreen_regions"]}
        self.assertEqual(got, {"A": window(-5721, 1512, 881, 255), "B": window(-4948, 379, 340, 426),
                               "C": window(-6686, 1499, 200, 393), "D": window(-5578, 1169, 594, 84)})

    def test_the_minimap_fits_what_was_measured_on_a_single_16_9_screen(self):
        got = regions.resolve(DEFAULTS["minimap_region"], window(0, 0, 2560, 1440))
        for key, measured in window(2188, 822, 338, 544).items():
            self.assertAlmostEqual(got[key], measured, delta=6, msg=key)    # measured by eye


class Resolve(unittest.TestCase):
    def test_a_relative_region_follows_the_window(self):
        r = {"anchor": "top-left", "x": 0.1, "y": 0.05, "width": 0.2, "height": 0.1}
        self.assertEqual(regions.resolve(r, window(100, 50, 1000, 750)), window(200, 100, 200, 100))
        self.assertEqual(regions.resolve(r, window(-1000, 0, 1000, 750)), window(-900, 50, 200, 100))

    def test_without_a_window_a_relative_region_is_nowhere(self):
        self.assertIsNone(regions.resolve(DEFAULTS["minimap_region"], None))

    def test_pixels_are_used_as_they_are(self):
        r = {"left": 10, "top": 20, "width": 30, "height": 40}
        self.assertEqual(regions.resolve(r, None), r)
        # a machine's pixels merged over the relative defaults still win
        self.assertEqual(regions.resolve({**DEFAULTS["minimap_region"], **r}, window(0, 0, 2880, 2160)), r)

    def test_a_misspelt_anchor_is_an_error(self):
        with self.assertRaises(ValueError):
            regions.resolve({"anchor": "bottom-rigth", "x": 0, "y": 0, "width": 1, "height": 1}, None)


class Setup(unittest.TestCase):
    def test_a_measured_box_comes_back_from_its_setting(self):
        w = window(-300, 40, 2560, 1440)
        box = window(-100, 500, 337, 541)
        for anchor in ("top-left", "top-center", "top-right", "center", "center-left",
                       "bottom-left", "bottom-center", "bottom-right"):
            setting = {"anchor": anchor, **regions.relative(box, w, anchor)}
            got = regions.resolve(setting, w)
            for key in box:
                self.assertAlmostEqual(got[key], box[key], delta=1, msg=(anchor, key))

    def test_the_check_draws_every_region_and_says_which_miss_the_window(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("Pillow not installed")
        os.environ["GSPRO_IPAD_CONFIG"] = str(Path(__file__).parent / "no_such_override.toml")
        import ipad_check
        picture = Image.new("RGB", (2560, 1440))
        found = {"minimap": DEFAULTS["minimap_region"],
                 "elsewhere": {"left": -4000, "top": 0, "width": 100, "height": 100}}
        got = {name: (box, inside) for name, box, inside in
               ipad_check.draw(picture, window(0, 0, 2560, 1440), found)}
        box, inside = got["minimap"]
        self.assertTrue(inside)
        self.assertNotEqual(picture.getpixel((box["left"], box["top"] + box["height"] // 2)), (0, 0, 0))
        self.assertFalse(got["elsewhere"][1])


class OnScreen(unittest.TestCase):
    @staticmethod
    def one_screen(x, y):
        return 0 <= x < 2560 and 0 <= y < 1440

    def test_inside(self):
        self.assertTrue(regions.on_screen(window(0, 0, 2560, 1440), self.one_screen))

    def test_off_or_hanging_over_an_edge(self):
        for rect in (window(-4258, 1458, 379, 619), window(2400, 100, 200, 100), window(10, 10, 0, 5)):
            self.assertFalse(regions.on_screen(rect, self.one_screen), rect)


if __name__ == "__main__":
    unittest.main()
