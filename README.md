# bay-remote

The iPad remote for the sim: a page that sends keystrokes, taps and drags into GSPro over a
WebSocket, shows the minimap and rangefinder, the scoreboard, the floor projection's settings,
and, when GSPro asks where a ball that went out of bounds or into water should go, a
RELIEF view with one button per option.

Split out of bay-capture (`dashboard/ipad.html`, `ipad_server.py`, `relief_cards.py`) on
2026-11-18. It has **no database access**: what it knows about the round comes from
[bay-api](../bay-api) (`/v1/state`, and the round's scorecard). It needs
bay-capture (collectors and projector), bay-rules and bay-api running; its keys
work without them. The page reads the scorecard on the API's event stream (`/v1/events`: a shot, a hole, a round), on a
new round, and every 30 s in case an event was missed (every 2 s while the stream is down); the floor's settings only
while the FLOOR tab is open.

**Setting up:** with an AI agent, following [SETUP.md](../bay-capture/SETUP.md) in bay-capture.

## Run

```
python ipad_server.py            # page on http://<this PC>:7484/, WebSocket on 8765
python ipad_config.py            # what settings are in effect
python -m unittest discover -s tests -t .
```

`pip install -r requirements.txt` (Windows only: it finds the GSPro window and injects input).

| Where | What |
|---|---|
| `:7484/` | the page (also `/ipad`, the old name; bay-capture's `/ipad` redirects here) |
| `:7484/config` | the ports the page needs: its WebSocket, the API's, the floor's |
| `:7484/health` | whether the WebSocket is listening, clients, whether the API answers |
| `:8765` | WebSocket: keys, mouse, `subscribe` (minimap, rangefinder, onscreen), state pushed once a second |

## The RELIEF view

GSPro's OB / water / lateral / drop-zone / as-it-lies screen is a top-down map with numbered
options, answered with number keys and Return. It logs nothing while it is up, so the capture
project infers it (`relief_menu.py`: a shot at rest, 8 s with no `Selecting shot`) and the API
serves it as `dialog`, marked `inferred`; the page switches to its RELIEF tab and back by itself.

On the tablet: GSPro's banner, the course view (drag to pan; zoom, turn and Recenter under it),
one button per option with its cost and distance, and one large button that carries the words of
GSPro's own blue button (Preview Lie, Confirm Drop, Rehit, Take Mulligan, Play It As It Lies).
Further back and Closer show for the flag line; a preview shows the view from the drop with All
options. It works with the tablet upright or sideways.

`relief_cards.py` reads GSPro's own screen: it finds each option card by its fill, reads the
title by matching it against `relief_titles.json` (learned from real cards; one font), the cost
tag, the selected card and the blue button. A title it has not seen is shown as that card's own
picture, never guessed; when the screen cannot be read, the tablet shows GSPro's option list and
bottom bar to tap. A 4:3 picture between black bars on a wider screen is cut out first.

Checked against captures of GSPro 4.2.1 at 2560x1440 (16:9) and 1920x1440 (4:3, between black
bars), and against the same captures scaled down to 900 pixels high.

Relearn a title: put a capture in `local/learn/` (git-ignored), list it with its card titles in
`LEARN` in `relief_cards.py`, then `python relief_cards.py learn` (it rebuilds from every listed
capture, so it needs them all). `python relief_cards.py check FRAME.png` shows what is read.

## Configure

`config.example.toml` has the documented defaults; `config.toml` (git-ignored) this machine's
values. The screen regions (minimap, on-screen controls) follow GSPro's window, so they hold when
the monitors are rearranged; fixed desktop pixels can be given instead. A region that is not on a
screen is neither captured nor clicked, and the service's log says which. A tap or drag brings
GSPro to the front first.

## Setup: check the screen regions

Do this on every sim: the defaults came from one machine's GSPro, and another screen shape or
GSPro layout can move its panels.

1. Open GSPro in a round, at the ball, and keep it on top.
2. `python ipad_check.py` draws each region on a picture of GSPro's window
   (`local/regions.png`). The minimap box should frame the course map, below its header. C should
   frame the panel ending in "Shot Options". A, B and D sit over dialogs: check them with the
   dialog open (D is the concede confirmation).
3. For a box that misses, read its left, top, width and height off `local/window.png` and run
   `python ipad_check.py --frame local/window.png --box minimap LEFT TOP WIDTH HEIGHT`. Put the
   line it prints in `config.toml`, restart the service and run the check again.

Only the minimap and the Q BOMB button (C, then D) use these regions; keys, the rangefinder and
the RELIEF view follow GSPro's window by themselves.

## Network

Listens on your home network, with no password: anything on that network can send GSPro the remote's keys and clicks, and see its screen. Do not
forward the port or use guest or public Wi-Fi. Web pages outside the suite are refused
(`webguard.py`); see "Your home network only" in
[bay-capture](../bay-capture/README.md).

## Used by

[bay-ops](../bay-ops) starts and watches it (`[services.external.ipad]`). Reads bay-api
(`/v1/state`, `/v1/rounds/{id}/scorecard`) and the floor service (`/config`, `/state`).

## Licence

Copyright (C) 2026 hunbelievable.

Code: [GNU AGPL-3.0-or-later](LICENSE). Writing and measurements (this README and `docs/`): [CC BY-SA 4.0](LICENSE-DOCS).
Use it, change it, share it. Anything built from it must be released under the same terms, with its source,
including a modified copy that is run as a hosted service.

GSPro, Uneekor and SGT are trademarks of their respective owners. This project is
independent and not affiliated with or endorsed by any of them.
