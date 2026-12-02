"""What the iPad may send into GSPro (ipad_input.py), and who may open its WebSocket. No key
or click reaches Windows here: the injectors are stubbed.

    python -m unittest discover -s tests -t .
"""
import asyncio
import json
import os
import re
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["GSPRO_IPAD_CONFIG"] = str(Path(__file__).parent / "no_such_override.toml")   # defaults only

import ipad_input  # noqa: E402
import ipad_server  # noqa: E402
import websockets  # noqa: E402

PAGE = (ROOT / "ipad.html").read_text(encoding="utf-8")


class Keys(unittest.TestCase):
    def test_every_key_the_page_sends_is_accepted(self):
        calls = re.findall(r"(?:key|startAim)\('([^']+)'(, true)?\)", PAGE)
        self.assertGreater(len(calls), 30)
        for k, ctrl in calls:
            self.assertTrue(ipad_input.key_allowed(k, bool(ctrl), False), (k, ctrl))

    def test_the_numbered_option_cards(self):
        for n in range(1, 10):
            self.assertTrue(ipad_input.key_allowed(str(n)))

    def test_nothing_else_is(self):
        for k, ctrl, shift in (("d", False, False), ("m", False, False), ("q", True, False),
                               ("f4", False, False), ("delete", False, False), ("T", False, False),
                               ("t", False, True), ("cmd", False, False), ("hello", False, False),
                               ("", False, False), (None, False, False), (["t"], False, False)):
            self.assertFalse(ipad_input.key_allowed(k, ctrl, shift), (k, ctrl, shift))


class Numbers(unittest.TestCase):
    def test_positions_are_held_inside_the_picture(self):
        c = ipad_input.clean({"type": "minimap_down", "rx": 40, "ry": -3})
        self.assertEqual((c["rx"], c["ry"]), (1.0, 0.0))
        c = ipad_input.clean({"type": "rf_delta", "dnx": 0.25, "dny": -9})
        self.assertEqual((c["dnx"], c["dny"]), (0.25, -1.0))
        self.assertEqual(ipad_input.clean({"type": "win_scroll", "ticks": 5000})["ticks"], 10)

    def test_what_is_not_a_number_is_ignored(self):
        for bad in (float("nan"), float("inf"), "0.5", None):
            self.assertIsNone(ipad_input.clean({"type": "rf_down", "rx": bad}), bad)
        for bad in ([], "key", 3, None):
            self.assertIsNone(ipad_input.clean(bad), bad)


class Socket(unittest.TestCase):
    def talk(self, origin, messages):
        """Open the real handler on a spare port, send the messages, and say which keys it
        would have typed and whether it answered."""
        typed = []

        async def run():
            async with websockets.serve(ipad_server.handler, "127.0.0.1", 0) as server:
                port = list(server.sockets)[0].getsockname()[1]
                kw = {"origin": origin} if origin else {}
                async with websockets.connect("ws://127.0.0.1:%d/" % port, **kw) as ws:
                    try:
                        first = json.loads(await asyncio.wait_for(ws.recv(), 5))
                        for m in messages:
                            await ws.send(json.dumps(m))
                        await asyncio.sleep(0.5)
                        return first["type"]
                    except websockets.ConnectionClosed:
                        return None

        with mock.patch.object(ipad_server, "get_state", lambda: {}), \
             mock.patch.object(ipad_server, "inject_key", lambda k, c=False, s=False: typed.append((k, c))):
            return asyncio.run(run()), typed

    KEYS = [{"type": "key", "key": "t", "ctrl": False, "shift": False},
            {"type": "key", "key": "d"},
            {"type": "key", "key": "m", "ctrl": True, "shift": False}]

    def test_the_ipad_page_types_its_keys_and_no_others(self):
        answered, typed = self.talk("http://127.0.0.1:%d" % ipad_server.HTTP_PORT, self.KEYS)
        self.assertEqual(answered, "state")
        self.assertEqual(typed, [("t", False), ("m", True)])

    def test_a_program_with_no_origin_may_connect(self):
        self.assertEqual(self.talk(None, [])[0], "state")

    def test_another_web_site_is_refused_and_types_nothing(self):
        for origin in ("http://evil.example", "http://127.0.0.1:3000"):
            self.assertEqual(self.talk(origin, self.KEYS), (None, []), origin)


if __name__ == "__main__":
    unittest.main()
