#!/usr/bin/env python3
"""
A focus timer on the pad: press a key to start 25 minutes of work, watch it count down on a seg4, and take a break
when it chimes.

Built on the bbr-buttonboard library (tools/buttonboard) for a board in desk mode (PROTOCOL.md 8.9), or any mode
with a config channel. In desk mode a key press goes to the computer as a keyboard key and the config channel never
hears of it, so the script borrows the board's counters (PROTOCOL.md 18): it puts a one-key `count` section into the
map, and each press of the timer key arrives as a `count` event. The map is only changed in the board's memory,
never saved, and it is put back as it was when the script stops.

  key      white, breathing: press to start a focus session.
           red: focusing. Press to pause; it blinks amber until pressed again.
           green: on a break. Press to skip the rest of it.
  seg4     the time left, minutes.seconds; blinks while paused. A seg2 shows whole minutes, and a disp1, disp2 or
           disp3 shows the time with FOCUS or BREAK over it and the sessions done.
  buzz1    optional: a chime when a session ends and when a break does.

After every fourth focus session the break is a long one. Use a key that sends nothing, or nothing you mind: a key
bound to a keyboard key in the config app still sends it as well as starting the timer.

Install and run (the config website not connected to the board):

    pip install bbr-buttonboard
    python ds_focus.py                                 # 25 minutes on, 5 off, 15 after every fourth
    python ds_focus.py --focus 50 --short 10 --key 3   # the mx1 at address 3; or 2:1 for an mx3rgb's middle key

    python ds_focus.py --demo                          # seconds instead of minutes, to show it off
    python ds_focus.py --mock                          # no board either: a made-up board and made-up presses
"""
import argparse
import copy
import queue
import signal
import sys
import time

from buttonboard import Board, BoardError, MockBoard
from buttonboard.sound import REST

HZ = 10
VAR = "focus"                                   # the counter the timer key adds to
IDLE, FOCUS, PAUSED, BREAK = "idle", "focus", "paused", "break"
LIGHT = {IDLE: ("FFFFFF", "breathe"), FOCUS: ("FF2000", None), PAUSED: ("FF8000", "blink"), BREAK: ("00C040", None)}
DONE_TUNE = [(2100, 120), (REST, 60), (2700, 120), (REST, 60), (3200, 260)]     # focus over: three notes up
BACK_TUNE = [(3200, 120), (REST, 60), (2400, 200)]                              # break over: two notes down


def with_keys(mapping, keys):
    """The board's map with each (name, addr, key) counting into a counter of that name, everything else kept."""
    m = copy.deepcopy(mapping)
    count = m.setdefault("count", {})
    for name, addr, key in keys:
        if any(v.get("name") == name for v in count.get("vars", [])):
            sys.exit(f"The board's map already has a counter called {name!r}: is another timer script running?")
        if any(k.get("addr") == addr and k.get("key") == key for k in count.get("keys", [])):
            sys.exit(f"Key {key} on the tile at address {addr} already counts something on this board: pick another.")
        count.setdefault("vars", []).append({"name": name})
        count.setdefault("keys", []).append({"addr": addr, "key": key, "do": [{"add": name, "n": 1}]})
    return m


def bound_elsewhere(node, addr, key):
    """True when the map uses (addr, key) for anything but a counter: then a press also sends that."""
    if isinstance(node, dict):
        if node.get("addr") == addr and node.get("key") == key and "do" not in node:
            return True
        return any(bound_elsewhere(v, addr, key) for k, v in node.items() if k != "count")
    if isinstance(node, list):
        return any(bound_elsewhere(v, addr, key) for v in node)
    return False


def parse_key(tiles, wanted):
    """(addr, key) from "ADDR" or "ADDR:KEY", checked against the tiles online."""
    online = {t["addr"]: t for t in tiles if t["state"] == "online"}
    addr, _, key = wanted.partition(":")
    addr, key = int(addr), int(key or 0)
    t = online.get(addr)
    if t is None or key >= t.get("keys", 0):
        sys.exit(f"No key {key} on an online tile at address {addr}.")
    return addr, key


def pick_key(tiles, wanted):
    """(addr, key) of the timer key: as given, else the first mx1 with a light, else key 0 of the first lit key tile."""
    online = {t["addr"]: t for t in tiles if t["state"] == "online"}
    if wanted:
        return parse_key(tiles, wanted)
    lit = sorted((t for t in online.values() if t.get("keys", 0) and t.get("leds", 0)), key=lambda t: t["addr"])
    if not lit:
        sys.exit("This needs a key tile with lights, an mx1rgb or mx3rgb say. Check its cable, or pass --key.")
    ones = [t for t in lit if t["keys"] == 1]
    return (ones or lit)[0]["addr"], 0


def pick_display(tiles, wanted):
    """The display: as given, else the widest seven-segment tile, else the first text display."""
    online = [t for t in tiles if t["state"] == "online" and t.get("cols")]
    if wanted:
        t = next((t for t in online if t["addr"] == wanted), None)
        if t is None:
            sys.exit(f"No display tile online at address {wanted}.")
        return t
    segs = sorted((t for t in online if t.get("seg")), key=lambda t: -t["cols"])
    texts = [t for t in online if not t.get("seg") and t["cols"] >= 5]
    return (segs or texts or [None])[0]


def clock_text(left, cols, seg):
    """The time left for a display `cols` wide: 25.00 on a seg4, 25 on a seg2, 25:00 on a text panel."""
    m, s = divmod(max(0, int(left + 0.999)), 60)
    m = min(m, 99)
    if seg and cols < 4:
        return "%*d" % (cols, min(99, m + (s > 0)))
    return ("%2d.%02d" if seg else "%2d:%02d") % (m, s)


class Timer(object):
    """The sessions, as a state machine run off a clock. `press` is the key; `tick` returns the tune to play, if any."""

    def __init__(self, focus, short, long_, every):
        self.lengths, self.every = {FOCUS: focus, "short": short, "long": long_}, every
        self.state, self.done, self.ends, self.left = IDLE, 0, None, focus
        self.total = focus                              # the length of the session under way, for a host to scale by

    def press(self, now):
        if self.state == IDLE:
            self.state, self.ends = FOCUS, now + self.lengths[FOCUS]
            self.total = self.lengths[FOCUS]
        elif self.state == FOCUS:
            self.state, self.left = PAUSED, self.ends - now
        elif self.state == PAUSED:
            self.state, self.ends = FOCUS, now + self.left
        elif self.state == BREAK:                     # skip the rest of the break
            self.state, self.left = IDLE, self.lengths[FOCUS]
            self.total = self.left

    def tick(self, now):
        if self.state in (FOCUS, BREAK):
            self.left = self.ends - now
        if self.state == FOCUS and self.left <= 0:
            self.done += 1
            kind = "long" if self.done % self.every == 0 else "short"
            self.state, self.ends = BREAK, now + self.lengths[kind]
            self.left = self.total = self.lengths[kind]
            return DONE_TUNE
        if self.state == BREAK and self.left <= 0:
            self.state, self.left = IDLE, self.lengths[FOCUS]
            self.total = self.left
            return BACK_TUNE
        return None


def _mock(addr, kind, uid, **kw):
    t = {"addr": addr, "type": kind, "uid": uid, "fw": "0.5.2", "proto": 1, "keys": 0, "leds": 0, "enc": 0,
         "caps": 3, "state": "online", "crcErr": 0, "missed": 0, "lastSeen": 2, "pressed": [], "debounce": 5}
    t.update(kw)
    return t


MOCK_TILES = [_mock(2, "mx3", "3A1102", keys=3, leds=3, caps=7),
              _mock(3, "mx1", "3A1103", keys=1, leds=1, caps=7),
              _mock(4, "seg4", "5E4404", caps=19, cols=4, rows=1, seg=True),
              _mock(5, "buzz1", "B22005", caps=35, sound=True)]
MOCK_PRESSES = {5: "start", 60: "pause", 80: "resume", 300: "skip the break"}     # pass number: what it does


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--focus", type=float, default=25, help="minutes of focus (default: 25)")
    ap.add_argument("--short", type=float, default=5, help="minutes of a short break (default: 5)")
    ap.add_argument("--long", type=float, default=15, help="minutes of a long break (default: 15)")
    ap.add_argument("--every", type=int, default=4, help="a long break after this many sessions (default: 4)")
    ap.add_argument("--key", help="the timer key, ADDR or ADDR:KEY (default: the first mx1rgb, else the first lit key)")
    ap.add_argument("--display", type=int, help="the display's address (default: a seg4, a seg2 or a text display)")
    ap.add_argument("--quiet", action="store_true", help="no chime, even with a buzz1 on the board")
    ap.add_argument("--port", help="the board's serial port (default: found by USB id)")
    ap.add_argument("--demo", action="store_true", help="seconds instead of minutes")
    ap.add_argument("--mock", action="store_true", help="no board: a made-up one and made-up presses (implies --demo)")
    a = ap.parse_args()

    unit = 1 if a.demo or a.mock else 60
    timer = Timer(a.focus * unit, a.short * unit, a.long * unit, max(1, a.every))
    clock = time.monotonic
    if a.mock:
        ticks = iter(range(10 ** 9))
        clock = lambda: next(ticks) / HZ            # noqa: E731 -- made-up time, so --mock does not wait

    with (MockBoard(tiles=MOCK_TILES) if a.mock else Board.open(port=a.port)) as board:
        tiles = board.tiles()
        addr, key = pick_key(tiles, a.key)
        disp = pick_display(tiles, a.display)
        buzz = None if a.quiet else next((t["addr"] for t in tiles if t["state"] == "online" and t.get("sound")), None)
        original = board.map_get()
        if bound_elsewhere(original, addr, key):
            print(f"note: key {key} on the tile at address {addr} is also bound in the config app, so each press "
                  "sends that too", file=sys.stderr, flush=True)
        board.map_set(with_keys(original, [(VAR, addr, key)]))

        presses = queue.Queue()
        board.on("count", lambda ev: ev.get("name") == VAR and ev.get("v") and presses.put(ev["v"]))
        # A seg tile is written straight, not through board.screen: its merged decimal point takes no cell, and the
        # Screen would clip "25.00" to the tile's four columns as five characters.
        screen = board.screen(disp["addr"]) if disp and not disp.get("seg") else None
        shown = {"light": None, "seg": None}

        def rejoined(ev):
            """A tile that drops off the bus comes back dark: send it all again, not just what changed."""
            if ev.get("state") == "online":
                if disp and ev.get("addr") == disp["addr"]:
                    shown["seg"] = None
                    if screen:
                        screen.forget()
                if ev.get("addr") == addr:
                    shown["light"] = None
        board.on("tile", rejoined)

        print(f"timer key: key {key} on the tile at address {addr}"
              + (f"; time on the {disp['type']} at {disp['addr']}" if disp else "; no display, so the key alone")
              + (f"; chimes on the buzz1 at {buzz}" if buzz else "")
              + ("" if a.mock else ". Press it to start; Ctrl-C to stop"), flush=True)

        passes, log = 0, []
        try:
            while not a.mock or passes < 400:
                now = clock()
                if a.mock and passes in MOCK_PRESSES:
                    board.press(addr, key)
                    log.append(MOCK_PRESSES[passes])
                n = 0
                while not presses.empty():
                    presses.get()
                    n += 1
                if n:
                    board.count_set(VAR, 0)               # so the next press is a change, and 255 is never reached
                    for _ in range(n):
                        timer.press(now)
                tune = timer.tick(now)
                try:
                    if tune and buzz:
                        board.sound_play(buzz, tune)
                    light = LIGHT[timer.state]
                    if light != shown["light"]:
                        board.led_tile(addr, key, *light)
                        shown["light"] = light
                    if disp:
                        blink = timer.state == PAUSED and int(now * 2) % 2
                        text = "" if blink else clock_text(timer.left, disp["cols"], disp.get("seg"))
                        if disp.get("seg"):
                            if text != shown["seg"]:
                                board.disp_text(disp["addr"], 0, text.ljust(disp["cols"]))
                                board.disp_show(disp["addr"])
                                shown["seg"] = text
                        else:
                            screen.text(0, {IDLE: "READY", FOCUS: "FOCUS", PAUSED: "PAUSED", BREAK: "BREAK"}
                                        [timer.state])
                            screen.text(1, text)
                            if disp.get("rows", 1) > 2:
                                screen.text(2, "DONE %d" % timer.done)
                            screen.flush()
                except BoardError as e:     # a frame that failed did not land: send everything again next pass
                    shown["light"] = shown["seg"] = None
                    if screen:
                        screen.forget()
                    print(f"board: {e}", file=sys.stderr, flush=True)
                passes += 1
                if not a.mock:
                    time.sleep(1.0 / HZ)
        finally:
            board.map_set(original)                   # the map as it was: the counter and its key gone again
            board.led_reset()
            if disp:
                board.disp_clear(disp["addr"])
                board.disp_show(disp["addr"])
        if a.mock:
            print(f"pressed: {', '.join(log)}; {timer.done} session done, now {timer.state}", flush=True)


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, signal.default_int_handler)   # stopped by kill: tidy up as for Ctrl-C
    try:
        main()
    except KeyboardInterrupt:
        pass
