"""Tests that need neither GSPro nor the API: the HTTP surface, the state call with a
stub API, and the relief-card finder on a drawn frame.

    python -m unittest discover -s tests -t .
"""
import json
import os
import shutil
import subprocess
import sys
import threading
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ["GSPRO_IPAD_CONFIG"] = str(Path(__file__).parent / "no_such_override.toml")   # defaults only

import ipad_config  # noqa: E402
import ipad_http  # noqa: E402
import relief_cards  # noqa: E402
import gspro_window  # noqa: E402
from PIL import Image, ImageDraw  # noqa: E402


def serve(handler):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


class Config(unittest.TestCase):
    def test_defaults(self):
        self.assertEqual((ipad_config.get("server.port"), ipad_config.get("server.ws_port")), (7484, 8765))
        self.assertEqual(len(ipad_config.get("ipad.onscreen_regions")), 4)


class Http(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = serve(ipad_http.Handler)
        cls.port = cls.srv.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def get(self, path):
        return urllib.request.urlopen(f"http://127.0.0.1:{self.port}{path}", timeout=5)

    def test_the_page_is_served_at_the_root_and_at_the_old_name(self):
        for p in ("/", "/ipad"):
            self.assertIn(b"RELIEF", self.get(p).read())

    def test_config_gives_the_page_every_port_it_needs(self):
        c = json.loads(self.get("/config").read())
        self.assertEqual(c, {"ws_port": 8765, "api_port": 7486, "floor_port": 7483})

    def test_page_never_assumes_localhost_or_same_origin_data(self):
        html = self.get("/").read().decode()
        self.assertNotIn("fetch('/api/", html)               # data comes from the API, not here
        for old in ("/api/live", "/api/scoreboard", "datacollect", "7480", "up_next"):
            self.assertNotIn(old, html)
        self.assertNotRegex(html, r"//localhost|localhost:")   # a comment may say the word

    def test_health_comes_from_the_server_hook(self):
        ipad_http.HEALTH = lambda: {"ok": True, "ws_listening": True, "clients": 2}
        try:
            self.assertEqual(json.loads(self.get("/health").read())["clients"], 2)
        finally:
            ipad_http.HEALTH = lambda: {"ok": True}


class PageScript(unittest.TestCase):
    """The page is one big script: a stray brace stops all of it, and nothing above would
    notice (it happened once, mid-refactor). Syntax-check it with node when node is there."""

    def test_the_script_parses(self):
        import re
        import shutil
        import subprocess
        import tempfile
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        html = (Path(__file__).resolve().parent.parent / "ipad.html").read_text(encoding="utf-8")
        scripts = re.findall(r"<script>(.*?)</script>", html, re.S)
        self.assertTrue(scripts)
        with tempfile.TemporaryDirectory() as d:
            for i, js in enumerate(scripts):
                f = Path(d) / f"s{i}.js"
                f.write_text(js, encoding="utf-8")
                r = subprocess.run([node, "--check", str(f)], capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, r.stderr)


class State(unittest.TestCase):
    """get_state asks the API; with it down the iPad still gets an answer, not a crash."""

    @classmethod
    def setUpClass(cls):
        import ipad_server
        cls.s = ipad_server

    def ask(self, answer):
        asked = []

        class Api(BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def do_GET(self):
                asked.append(self.path)
                body = json.dumps(answer).encode()
                self.send_response(200); self.send_header("Content-Length", str(len(body))); self.end_headers()
                self.wfile.write(body)
        srv = serve(Api)
        old = self.s.API_URL
        self.s.API_URL = f"http://127.0.0.1:{srv.server_address[1]}"
        try:
            return self.s.get_state(), asked
        finally:
            self.s.API_URL = old
            srv.shutdown()

    def test_state_is_what_the_api_says_with_the_dialog_as_a_prompt(self):
        dialog = {"kind": "hazard", "player": None, "hole": None, "opened_at": 12.5, "inferred": True}
        st, asked = self.ask({"round": {"id": "abc"}, "dialog": dialog})
        self.assertEqual(asked, ["/v1/state"])
        self.assertEqual((st["round"]["id"], st["prompt"]), ("abc", {"id": "hazard@12.5", "kind": "hazard"}))
        self.assertTrue(self.s._health["api_ok"])
        self.assertEqual(self.ask({"round": None, "dialog": dialog})[0]["prompt"]["id"], "hazard@12.5")

    def test_no_dialog_no_prompt(self):
        self.assertIsNone(self.ask({"round": None, "dialog": None})[0]["prompt"])

    def test_state_with_the_api_down_is_an_error_value_not_an_exception(self):
        old = self.s.API_URL
        self.s.API_URL = "http://127.0.0.1:1"
        try:
            st = self.s.get_state()
            self.assertIn("API", st["error"])
            self.assertFalse(self.s._health["api_ok"])
        finally:
            self.s.API_URL = old


class Cards(unittest.TestCase):
    def frame(self, n, selected=0):
        """A 4:3 window with n option cards drawn where GSPro puts them."""
        W, H = 2880, 2160
        im = Image.new("RGB", (W, H), (60, 90, 40))            # course
        d = ImageDraw.Draw(im)
        d.rectangle([44, 264, 740, 264 + 60 + n * 137], fill=(11, 17, 29))   # the panel
        for i in range(n):
            top = int((0.1593 + i * 0.0634) * H)
            fill = (9, 52, 99) if i == selected else (24, 32, 53)
            d.rectangle([int(0.0236 * W), top, int(0.248 * W), top + 112], fill=fill)
        return im

    def test_finds_every_card_and_which_one_is_selected(self):
        for n in (2, 3, 4, 5):
            cards = relief_cards.find_cards(self.frame(n, selected=1 if n > 1 else 0))
            self.assertEqual(len(cards), n, n)
            self.assertEqual([c["selected"] for c in cards].index(True), 1)
            self.assertTrue(all(b["top"] > a["bottom"] for a, b in zip(cards, cards[1:])))

    def test_no_panel_means_no_cards(self):
        self.assertEqual(relief_cards.find_cards(Image.new("RGB", (2880, 2160), (60, 90, 40))), [])

    def test_a_card_with_no_learned_title_is_unread_not_guessed(self):
        cards = relief_cards.analyze(self.frame(2))
        self.assertTrue(all(c["title"] is None for c in cards))

    def test_cards_are_found_on_a_smaller_screen(self):
        for h in (1440, 1080, 900):
            im = self.frame(4, selected=1).resize((h * 4 // 3, h), Image.LANCZOS)
            cards = relief_cards.find_cards(im)
            self.assertEqual([c["selected"] for c in cards], [False, True, False, False], h)

    def test_a_4_3_picture_between_black_bars_is_cut_out(self):
        wide = Image.new("RGB", (3840, 2160), (0, 0, 0))
        wide.paste(self.frame(3), (480, 0))
        box = relief_cards.content_box(wide)
        self.assertEqual(box, (480, 0, 3360, 2160))
        self.assertEqual(len(relief_cards.find_cards(wide.crop(box))), 3)
        full = Image.new("RGB", (3840, 2160), (60, 90, 40))
        self.assertEqual(relief_cards.content_box(full), (0, 0, 3840, 2160))

    def bar(self, left, right, fill=(0, 127, 240)):
        im = self.frame(2)
        d = ImageDraw.Draw(im)
        d.rectangle([left, 2020, right, 2108], fill=fill)
        d.rectangle([left + 90, 2050, left + 200, 2078], fill=(255, 255, 255))    # its words
        return im

    def test_the_blue_button_and_whether_it_is_a_preview(self):
        for left, right, preview, fill in ((1440, 1940, False, (0, 127, 240)),
                                           (2360, 2810, True, (11, 80, 150))):     # dimmed
            im = self.bar(left, right, fill)
            box = relief_cards.primary_button(im)
            self.assertTrue(abs(box[0] - left) <= 2 and abs(box[2] - right) <= 3, box)
            self.assertEqual(relief_cards.is_preview(im, box), preview)
        self.assertIsNone(relief_cards.primary_button(self.frame(2)))

    def test_cards_with_no_title_and_no_button_are_not_a_relief_screen(self):
        self.assertEqual(relief_cards.read_screen(self.frame(2)), ([], None))
        cards, button = relief_cards.read_screen(self.bar(1440, 1940))
        self.assertEqual(len(cards), 2)
        self.assertIsNotNone(button)

    def test_the_wider_green_tag_is_no_penalty(self):
        for width, tag in ((147, "none"), (158, "free")):
            im = self.frame(2)
            top = int(0.1593 * 2160)
            ImageDraw.Draw(im).rectangle([690 - width, top + 40, 690, top + 76], fill=(35, 140, 80))
            self.assertEqual(relief_cards.analyze(im)[0]["penalty"], tag)


class ReliefTaps(unittest.TestCase):
    """Where a tap on the tablet lands on the desktop."""

    @classmethod
    def setUpClass(cls):
        import ipad_server
        cls.s = ipad_server

    def test_a_tap_lands_inside_a_4_3_picture_on_a_wide_screen(self):
        s = self.s
        old = s._gspro_rect, dict(s._picture_x), dict(s._view), s._list_bottom["v"], s._bar_x["v"]
        s._gspro_rect = lambda: {"left": 100, "top": 50, "width": 2560, "height": 1440}
        s._picture_x["v"] = (0.125, 0.875)
        s._view["preview"] = False
        s._list_bottom["v"] = s._bar_x["v"] = None
        try:
            self.assertEqual(s._win_point(0.0, 0.0, None), (420, 50))
            self.assertEqual(s._win_point(1.0, 1.0, None), (2340, 1490))
            x0, y0, _, _ = s.WIN_CROPS["4x3"]["map"]
            self.assertEqual(s._win_point(0.0, 0.0, "map"), (int(420 + x0 * 1920), int(50 + y0 * 1440)))
            s._view["preview"] = True            # a preview's picture is another part of the screen
            self.assertEqual(s._win_point(0.0, 0.0, "map")[0],
                             int(420 + s.WIN_CROPS["4x3"]["preview"][0] * 1920))
        finally:
            s._gspro_rect = old[0]
            s._picture_x.update(old[1])
            s._view.update(old[2])
            s._list_bottom["v"], s._bar_x["v"] = old[3], old[4]


class Window(unittest.TestCase):
    def test_profile_names_follow_window_convention(self):
        self.assertEqual(gspro_window.profile_name(2880, 2160), "4x3_2880x2160")
        self.assertEqual(gspro_window.profile_name(3840, 2160), "16x9_3840x2160")


class EventRefresh(unittest.TestCase):
    """The scorecard is read on bay-api's events and on a new round, not every 2 s."""

    def run_js(self, body):
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        html = (Path(__file__).resolve().parent.parent / "ipad.html").read_text(encoding="utf-8")
        code = html[html.index("function refreshCardSoon("):html.index("// The floor's settings only show on the FLOOR tab")]
        js = ("""
          const timers = [];
          globalThis.setTimeout = (f, ms) => { timers.push({ f, ms }); return timers.length; };
          const made = [];
          globalThis.EventSource = class { constructor(url) { this.url = url; this.on = {}; this.readyState = 0; made.push(this); }
            addEventListener(t, f) { this.on[t] = f; } close() { this.closed = true; } };
          EventSource.CLOSED = 2;
          let API = 'http://x:7486', reads = 0;
          async function refreshCard() { reads++; }
        """ + code + body)
        r = subprocess.run([node, "-e", js], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_events_and_a_new_round_read_the_card_and_the_safety_read_slows_with_the_stream(self):
        out = self.run_js("""
          (async () => {
            startCardReads();
            const es = made[0], first = timers.map(t => t.ms);          // the safety read now, then 2 s (no stream yet)
            await timers.shift().f(); timers.shift();
            es.onopen();                                                  // up: a catch-up read, and 30 s from here on
            es.on['hole.completed']({}); es.on['shot.recorded']({});     // a burst: one read
            const burst = timers.length; await timers.shift().f();
            noteRound('r1'); noteRound('r1');                             // the WebSocket says it each second: once
            const round = timers.length; await timers.shift().f();
            console.log(JSON.stringify({ url: es.url, types: Object.keys(es.on), first, burst, round, reads }));
          })();""")
        self.assertEqual(out["url"], "http://x:7486/v1/events")
        self.assertEqual(sorted(out["types"]), sorted(["round.started", "round.ended", "shot.recorded", "hole.completed"]))
        self.assertEqual(out["first"], [0, 2000])
        self.assertEqual((out["burst"], out["round"], out["reads"]), (1, 1, 3))

    def test_no_fixed_poll_of_the_scorecard_is_left(self):
        html = (Path(__file__).resolve().parent.parent / "ipad.html").read_text(encoding="utf-8")
        self.assertNotIn("setInterval(refreshRound", html)
        self.assertIn("streamUp ? 30000 : 2000", html)


if __name__ == "__main__":
    unittest.main()
