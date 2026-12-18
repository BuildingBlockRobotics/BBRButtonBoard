#!/usr/bin/env python3
"""
A focus timer on a disp2, drawn like an LED cube: the minutes left in big dot-matrix digits, and an hourglass of dots
under them that drains as the session runs.

The same timer as ds_focus.py, which it imports, with a picture instead of a seg4. Nothing is stored on the tile:
every dot is drawn each pass and the canvas sends only the ones that changed, so a dot draining costs two small
frames and a minute ticking over a few dozen.

  digits   the minutes left, rounded up, as LED dots: amber while focusing, green on a break, white while ready.
           They blink while paused.
  label    READY, FOCUS, PAUSED or BREAK.
  sand     80 dots, lit for the part of the session still to run; they go out from the top, a row at a time.
  pips     the sessions done towards the next long break.

  timer key  press to start, pause, carry on, or skip a break (ds_focus.py's key, lit the same way).
  plus key   optional: while ready it steps the session through 5, 10, 25 and 60 minutes; while focusing it adds 5.

Install and run (the board in desk mode, the config website not connected to it):

    pip install bbr-buttonboard
    python ds_hourglass.py                              # timer key: the first mx1rgb, else the first lit key
    python ds_hourglass.py --key 2:0 --plus 2:2         # an mx3rgb's left key starts it, its right key adds time

    python ds_hourglass.py --demo                       # seconds instead of minutes, to show it off
    python ds_hourglass.py --mock --png zone.png        # no board: made-up presses, the panel as pictures
"""
import argparse
import queue
import signal
import sys
import time

from buttonboard import Board, BoardError, MockBoard
from buttonboard.draw import GLYPH_H, GLYPH_W

from ds_focus import (BREAK, FOCUS, HZ, IDLE, LIGHT, PAUSED, VAR, Timer, _mock, bound_elsewhere, parse_key,
                      pick_key, with_keys)

PLUS = "plus"                                   # the plus key's counter
PRESETS = (5, 10, 25, 60)                       # minutes the plus key steps through while ready
STEP = 5                                        # minutes the plus key adds while focusing
INK = {IDLE: "#E8E8E8", FOCUS: "#FFA028", PAUSED: "#FFA028", BREAK: "#38E08C"}
EMPTY = "#1C1C1C"                               # a sand dot that has run out: just visible, so the glass shows
PITCH, DOT = 7, 5                               # every dot is 5 px, on a 7 px grid
DIGITS_Y = 8
LABEL_Y = 60
SAND_COLS, SAND_ROWS, SAND_Y = 20, 4, 82
PIPS_Y = 116

FONT = {                                        # 5 x 7, a row per string
    "0": ("01110", "10001", "10011", "10101", "11001", "10001", "01110"),
    "1": ("00100", "01100", "00100", "00100", "00100", "00100", "01110"),
    "2": ("01110", "10001", "00001", "00010", "00100", "01000", "11111"),
    "3": ("11111", "00010", "00100", "00010", "00001", "10001", "01110"),
    "4": ("00010", "00110", "01010", "10010", "11111", "00010", "00010"),
    "5": ("11111", "10000", "11110", "00001", "00001", "10001", "01110"),
    "6": ("00110", "01000", "10000", "11110", "10001", "10001", "01110"),
    "7": ("11111", "00001", "00010", "00100", "01000", "01000", "01000"),
    "8": ("01110", "10001", "10001", "01110", "10001", "10001", "01110"),
    "9": ("01110", "10001", "10001", "01111", "00001", "00010", "01100"),
}


def dot(layer, x, y, colour):
    """A 5 px dot with its corners off, so a field of them reads as LEDs rather than squares."""
    layer.fill(x + 1, y, DOT - 2, DOT, colour)
    layer.fill(x, y + 1, DOT, DOT - 2, colour)


def draw_digits(layer, text, colour, px_w):
    """The minutes in 5 x 7 dots, a blank column between digits, centred. Unlit dots are not drawn at all."""
    layer.clear()
    cols = len(text) * 6 - 1
    x0 = (px_w - (cols * PITCH - (PITCH - DOT))) // 2
    for i, ch in enumerate(text):
        for r, row in enumerate(FONT[ch]):
            for c, bit in enumerate(row):
                if bit == "1":
                    dot(layer, x0 + (i * 6 + c) * PITCH, DIGITS_Y + r * PITCH, colour)


def draw_label(layer, text, colour, px_w):
    layer.clear()
    layer.text((px_w - len(text) * GLYPH_W) // 2, LABEL_Y, text, colour, "black")


def draw_sand(layer, fraction, colour, px_w):
    """SAND_COLS x SAND_ROWS dots, the last `fraction` of them lit: the sand runs out of the top row first."""
    layer.clear()
    n = SAND_COLS * SAND_ROWS
    lit = min(n, max(0, round(fraction * n)))
    x0 = (px_w - (SAND_COLS * PITCH - (PITCH - DOT))) // 2
    for i in range(n):
        r, c = divmod(i, SAND_COLS)
        dot(layer, x0 + c * PITCH, SAND_Y + r * PITCH, colour if i >= n - lit else EMPTY)


def draw_pips(layer, done, every, colour, px_w):
    layer.clear()
    x0 = (px_w - (every * 10 - 4)) // 2
    for i in range(every):
        layer.fill(x0 + i * 10, PIPS_Y, 6, 6, colour if i < done else EMPTY)


class ZoneTimer(Timer):
    """ds_focus.py's timer with a plus key."""

    def plus(self, now, unit):
        if self.state == IDLE:
            mins = self.lengths[FOCUS] / unit
            nxt = next((p for p in PRESETS if p > mins + 1e-9), PRESETS[0])
            self.lengths[FOCUS] = self.left = self.total = nxt * unit
        elif self.state == FOCUS:
            self.ends += STEP * unit
            self.total += STEP * unit
        elif self.state == PAUSED:
            self.left += STEP * unit
            self.total += STEP * unit


MOCK_TILES = [_mock(2, "mx3", "3A1102", keys=3, leds=3, caps=7),
              _mock(6, "disp2", "D2C0A9", caps=83, cols=13, rows=8, pxW=160, pxH=128, slots=32, draw=True),
              _mock(7, "buzz1", "B2201F", caps=35, sound=True)]
# pass number: (which key, what it does). Seconds for minutes, so the focus session is 25 s and the break 5 s.
MOCK_PRESSES = {10: (VAR, "start"), 100: (PLUS, "plus 5"), 150: (VAR, "pause"), 170: (VAR, "carry on")}
MOCK_SHOTS = {160: "paused", 200: "focus", 345: "break", 395: "ready"}


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--focus", type=float, default=25, help="minutes of focus (default: 25)")
    ap.add_argument("--short", type=float, default=5, help="minutes of a short break (default: 5)")
    ap.add_argument("--long", type=float, default=15, help="minutes of a long break (default: 15)")
    ap.add_argument("--every", type=int, default=4, help="a long break after this many sessions (default: 4)")
    ap.add_argument("--key", help="the timer key, ADDR or ADDR:KEY (default: the first mx1rgb, else the first lit key)")
    ap.add_argument("--plus", help="the plus key, ADDR:KEY (default: none)")
    ap.add_argument("--addr", type=int, help="the display's address (default: the first disp2 that draws)")
    ap.add_argument("--quiet", action="store_true", help="no chime, even with a buzz1 on the board")
    ap.add_argument("--port", help="the board's serial port (default: found by USB id)")
    ap.add_argument("--demo", action="store_true", help="seconds instead of minutes")
    ap.add_argument("--mock", action="store_true", help="no board: made-up presses (implies --demo)")
    ap.add_argument("--png", help="with --mock, write the panel in each state: zone.png gives zone-focus.png and so on")
    a = ap.parse_args()

    unit = 1 if a.demo or a.mock else 60
    every = max(1, a.every)
    timer = ZoneTimer(a.focus * unit, a.short * unit, a.long * unit, every)
    clock = time.monotonic
    if a.mock:
        ticks = iter(range(10 ** 9))
        clock = lambda: next(ticks) / HZ            # noqa: E731 -- made-up time, so --mock does not wait

    with (MockBoard(tiles=MOCK_TILES) if a.mock else Board.open(port=a.port)) as board:
        tiles = board.tiles()
        tile = next((t for t in tiles if t["state"] == "online"
                     and (t["addr"] == a.addr if a.addr else t["type"] == "disp2" and t.get("draw"))), None)
        if tile is None or (tile.get("pxW"), tile.get("pxH")) != (160, 128) or not tile.get("draw"):
            sys.exit(f"No {'disp2 at address ' + str(a.addr) if a.addr else 'disp2 that draws lines'} online. "
                     "Check its cable and its firmware, or pass --addr.")
        disp, px_w = tile["addr"], tile["pxW"]
        addr, key = pick_key(tiles, a.key)
        plus = parse_key(tiles, a.plus) if a.plus else ((2, 2) if a.mock else None)
        if plus == (addr, key):
            sys.exit("The plus key and the timer key are the same key: pick two.")
        buzz = None if a.quiet else next((t["addr"] for t in tiles if t["state"] == "online" and t.get("sound")), None)

        original = board.map_get()
        for k in [(addr, key)] + ([plus] if plus else []):
            if bound_elsewhere(original, *k):
                print(f"note: key {k[1]} on the tile at address {k[0]} is also bound in the config app, so each "
                      "press sends that too", file=sys.stderr, flush=True)
        board.map_set(with_keys(original, [(VAR, addr, key)] + ([(PLUS,) + plus] if plus else [])))

        presses = queue.Queue()
        board.on("count", lambda ev: ev.get("name") in (VAR, PLUS) and ev.get("v") and presses.put(ev["name"]))
        canvas = board.canvas(disp)
        digits, label, sand, pips = (canvas.layer() for _ in range(4))
        shown = {"light": None}

        def rejoined(ev):
            """A tile that drops off the bus comes back blank or dark: send it all again, not just what changed."""
            if ev.get("state") == "online":
                if ev.get("addr") == disp:
                    canvas.forget()
                if ev.get("addr") == addr:
                    shown["light"] = None
        board.on("tile", rejoined)

        print(f"drawing on the disp2 at {disp}; timer key: key {key} at address {addr}"
              + (f"; plus key: key {plus[1]} at address {plus[0]}" if plus else "")
              + (f"; chimes on the buzz1 at {buzz}" if buzz else "")
              + ("" if a.mock else ". Press it to start; Ctrl-C to stop"), flush=True)

        passes, log = 0, []
        try:
            while not a.mock or passes < 400:
                now = clock()
                if a.mock and passes in MOCK_PRESSES:
                    name, what = MOCK_PRESSES[passes]
                    board.press(*((addr, key) if name == VAR else plus))
                    log.append(what)
                got = []
                while not presses.empty():
                    got.append(presses.get())
                for name in set(got):
                    board.count_set(name, 0)              # so the next press is a change, and 255 is never reached
                for name in got:
                    timer.press(now) if name == VAR else timer.plus(now, unit)
                tune = timer.tick(now)
                ink = INK[timer.state]
                blink = timer.state == PAUSED and int(now * 2) % 2
                mins = min(99, max(0, int(-(-timer.left // unit))))
                lit = timer.done % every or (every if timer.done and timer.state == BREAK else 0)
                try:
                    if tune and buzz:
                        board.sound_play(buzz, tune)
                    light = LIGHT[timer.state]
                    if light != shown["light"]:
                        board.led_tile(addr, key, *light)
                        shown["light"] = light
                    draw_digits(digits, "" if blink else str(mins), ink, px_w)
                    draw_label(label, {IDLE: "READY", FOCUS: "FOCUS", PAUSED: "PAUSED", BREAK: "BREAK"}[timer.state],
                               ink, px_w)
                    draw_sand(sand, timer.left / timer.total if timer.total else 0, ink, px_w)
                    draw_pips(pips, lit, every, ink, px_w)
                    canvas.flush()
                except BoardError as e:     # a frame that failed did not land: start from a clear panel next time
                    canvas.forget()
                    shown["light"] = None
                    print(f"board: {e}", file=sys.stderr, flush=True)
                if a.mock and a.png and passes in MOCK_SHOTS:
                    path = a.png[:-4] if a.png.endswith(".png") else a.png
                    print("wrote", board.state.panel(disp).save(f"{path}-{MOCK_SHOTS[passes]}.png"), flush=True)
                passes += 1
                if not a.mock:
                    time.sleep(1.0 / HZ)
        finally:
            board.map_set(original)                   # the map as it was: the counters and their keys gone again
            board.led_reset()
        print(f"{passes} passes took {canvas.frames} frames on the bus", flush=True)
        if a.mock:
            print(f"pressed: {', '.join(log)}; {timer.done} session done, now {timer.state}", flush=True)


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, signal.default_int_handler)   # stopped by kill: tidy up as for Ctrl-C
    try:
        main()
    except KeyboardInterrupt:
        pass
