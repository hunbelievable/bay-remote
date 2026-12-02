"""What the iPad page may send into GSPro. The server types and clicks whatever it accepts,
so it accepts only what ipad.html sends: its own keys, and positions inside the picture
being touched. A new button's key goes in KEYS (a test reads the page and checks).

Standard library only.
"""
import math

KEYS = frozenset((
    "a b c e f g h i j k n o p q r t u v w y 5 - = "
    "up down left right enter backspace esc space tab f1 f3 f11 "
    "1 2 3 4 6 7 8 9"          # the relief view's option cards, numbered in order
).split())
CTRL_KEYS = frozenset(("m",))  # Mulligan, the only key sent with a modifier

# Numbers in a message, and the range each is held to.
RANGES = {"rx": (0.0, 1.0), "ry": (0.0, 1.0),        # a point in the picture
          "dnx": (-1.0, 1.0), "dny": (-1.0, 1.0),    # a drag, as a part of its size
          "ticks": (-10, 10)}                        # wheel ticks


def key_allowed(key, ctrl=False, shift=False) -> bool:
    if not isinstance(key, str) or shift:
        return False
    return key in (CTRL_KEYS if ctrl else KEYS)


def clean(cmd):
    """The message with its numbers held in range, or None if it must be ignored."""
    if not isinstance(cmd, dict):
        return None
    if cmd.get("type") == "key" and not key_allowed(cmd.get("key"), cmd.get("ctrl"), cmd.get("shift")):
        return None
    out = dict(cmd)
    for name, (low, high) in RANGES.items():
        if name not in out:
            continue
        value = out[name]
        if not isinstance(value, (int, float)) or not math.isfinite(value):
            return None
        out[name] = min(max(value, low), high)
    return out
