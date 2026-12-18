#!/usr/bin/env python3
"""
Show how hard the computer is working on a disp2: a scrolling CPU graph, memory, and network down and up. A bar16
beside it, if there is one, is a CPU meter you can read from across the room.

Built on the bbr-buttonboard library (tools/buttonboard) and its Canvas (PROTOCOL.md 14.10). No picture is stored:
every graph column and bar cell is drawn every pass, lit or dark, so a change is a fill over what it replaces and
nothing has to be erased. Heights are kept to steps of 4 px, so a steady machine costs the bus almost nothing. Any
USB mode with a config channel works; it is built for desk mode (PROTOCOL.md 8.9), beside a streaming or editing
setup where dropped frames start with a busy CPU.

  CPU      the last 30 seconds as a graph, newest on the right, and the reading over it: green, amber from 50 %,
           red from 80 %.
  MEM      memory in use, the same colours from 70 % and 90 %.
  DN, UP   the network, bytes a second, on a log scale from 1 KB/s to 100 MB/s.
  bar16    the CPU, in the tile's own green, yellow and red.

Install and run (the config website not connected to the board):

    pip install bbr-buttonboard psutil
    python ds_sysmon.py
    python ds_sysmon.py --addr 6 --bar 9               # the disp2 and the bar16 by address

    python ds_sysmon.py --mock --png sysmon.png        # no board: a made-up busy minute, drawn into a picture
"""
import argparse
import math
import signal
import sys
import time
from collections import deque

from buttonboard import Board, BoardError, MockBoard
from buttonboard.draw import GLYPH_W

HZ = 1
W = 160
COLS, COL_PITCH, COL_W = 30, 5, 4                 # the graph: 30 one-second columns
GRAPH_X, GRAPH_Y, GRAPH_H, STEP = 5, 19, 40, 4
CELLS, CELL_PITCH, CELL_W, BAR_X = 18, 4, 3, 40   # the rows' bars
ROW_Y = {"MEM": 66, "DN": 88, "UP": 110}
GREEN, AMBER, RED = "#38E08C", "#FFA028", "#FF3B30"
DOWN, UP = "#3AA0FF", "#B07CFF"
DARK = "#1C1C1C"                                  # a cell that is off: just visible, so the bar's length shows


def level(pct, amber, red):
    return RED if pct >= red else AMBER if pct >= amber else GREEN


def rate_text(bps):
    """Bytes a second in four characters or fewer: 0, 980, 12K, 1.2M, 34M."""
    for div, suffix in ((1e6, "M"), (1e3, "K")):
        if bps >= div:
            v = bps / div
            return ("%.1f%s" % (v, suffix)) if v < 10 else ("%d%s" % (min(999, round(v)), suffix))
    return "%d" % bps


def rate_fraction(bps):
    return min(1.0, max(0.0, math.log10(max(bps, 1e3) / 1e3) / 5))      # 1 KB/s to 100 MB/s


def draw_cpu(layer, history, now_pct):
    """The title row and the graph: each column a lit part from the floor and a dark part over it, both drawn."""
    layer.clear()
    colour = level(now_pct, 50, 80)
    layer.text(0, 0, "CPU", "white", "black")
    text = "%3d%%" % round(now_pct)
    layer.text(W - len(text) * GLYPH_W, 0, text, colour, "black")
    pad = [None] * (COLS - len(history)) + list(history)
    for i, pct in enumerate(pad):
        x = GRAPH_X + i * COL_PITCH
        h = 0 if pct is None else min(GRAPH_H, max(STEP if pct > 0 else 0, round(pct / 100 * GRAPH_H / STEP) * STEP))
        if h < GRAPH_H:
            layer.fill(x, GRAPH_Y, COL_W, GRAPH_H - h, "black" if pct is None else DARK)
        if h:
            layer.fill(x, GRAPH_Y + GRAPH_H - h, COL_W, h, level(pct, 50, 80))


def draw_row(layer, name, fraction, colour, value):
    """A label, CELLS cells lit up to `fraction` and dark after, and the value right-aligned."""
    layer.clear()
    y = ROW_Y[name]
    layer.text(0, y, name, "white", "black")
    lit = round(fraction * CELLS)
    for i in range(CELLS):
        layer.fill(BAR_X + i * CELL_PITCH, y + 3, CELL_W, 10, colour if i < lit else DARK)
    text = value.rjust(4)
    layer.text(W - len(text) * GLYPH_W, y, text, colour, "black")


class Machine(object):
    """The computer: CPU and memory in percent, the network in bytes a second since the last look."""

    def __init__(self):
        try:
            import psutil                             # pip install psutil
        except ImportError:
            sys.exit("Reading the computer needs psutil: pip install psutil")
        self.ps = psutil
        self.ps.cpu_percent(None)                     # the first call only starts the count
        self.last = (time.monotonic(), self.ps.net_io_counters())

    def read(self):
        now, net = time.monotonic(), self.ps.net_io_counters()
        dt = max(1e-3, now - self.last[0])
        down = (net.bytes_recv - self.last[1].bytes_recv) / dt
        up = (net.bytes_sent - self.last[1].bytes_sent) / dt
        self.last = (now, net)
        return self.ps.cpu_percent(None), self.ps.virtual_memory().percent, max(0, down), max(0, up)


class Demo(object):
    """A made-up busy minute: an export that loads the CPU, memory creeping up, an upload in the middle."""

    def __init__(self):
        self.t = 0

    def read(self):
        t, self.t = self.t, self.t + 1
        cpu = 18 + 8 * math.sin(t / 3) + (60 if 12 <= t < 34 else 0) + 6 * math.sin(t * 1.7)
        mem = 52 + min(30, t * 0.6)
        down = 4e4 * (1 + math.sin(t / 2) ** 2) + (2.5e7 if 20 <= t < 26 else 0)
        up = 3e3 + (6e6 if 28 <= t < 50 else 0)
        return max(0, min(100, cpu)), mem, down, up


def _mock(addr, kind, uid, **kw):
    t = {"addr": addr, "type": kind, "uid": uid, "fw": "0.5.2", "proto": 1, "keys": 0, "leds": 0, "enc": 0,
         "caps": 3, "state": "online", "crcErr": 0, "missed": 0, "lastSeen": 2, "pressed": [], "debounce": 5}
    t.update(kw)
    return t


MOCK_TILES = [_mock(6, "disp2", "D2C0A9", caps=83, cols=13, rows=8, pxW=160, pxH=128, slots=32, draw=True),
              _mock(9, "bar16", "BA1609", caps=23, leds=16, cols=16, rows=1, ledbar=True)]


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--port", help="the board's serial port (default: found by USB id)")
    ap.add_argument("--addr", type=int, help="the display's address (default: the first disp2 that draws)")
    ap.add_argument("--bar", type=int, help="the bar16's address (default: the first LED bar, if any)")
    ap.add_argument("--mock", action="store_true", help="no board: a made-up busy minute")
    ap.add_argument("--png", help="with --mock, write the finished panel to this file")
    a = ap.parse_args()

    source = Demo() if a.mock else Machine()
    with (MockBoard(tiles=MOCK_TILES) if a.mock else Board.open(port=a.port)) as board:
        tiles = [t for t in board.tiles() if t["state"] == "online"]
        tile = next((t for t in tiles if (t["addr"] == a.addr if a.addr else t["type"] == "disp2" and t.get("draw"))),
                    None)
        if tile is None or (tile.get("pxW"), tile.get("pxH")) != (160, 128) or not tile.get("draw"):
            sys.exit(f"No {'disp2 at address ' + str(a.addr) if a.addr else 'disp2 that draws lines'} online. "
                     "Check its cable and its firmware, or pass --addr.")
        addr = tile["addr"]
        bar = next((t for t in tiles if (t["addr"] == a.bar if a.bar else t.get("ledbar"))), None)
        canvas = board.canvas(addr)
        cpu_layer, mem_layer, down_layer, up_layer = (canvas.layer() for _ in range(4))
        shown = {"bar": None}

        def rejoined(ev):
            """A tile that drops off the bus comes back blank: draw it all again, not just what changed."""
            if ev.get("state") == "online":
                if ev.get("addr") == addr:
                    canvas.forget()
                if bar and ev.get("addr") == bar["addr"]:
                    shown["bar"] = None
        board.on("tile", rejoined)
        print(f"drawing on the disp2 at {addr}" + (f", the CPU on the bar16 at {bar['addr']}" if bar else "")
              + ("" if a.mock else "; Ctrl-C to stop"), flush=True)

        history, passes = deque(maxlen=COLS), 0
        while not a.mock or passes < 60:
            cpu, mem, down, up = source.read()
            history.append(cpu)
            try:
                draw_cpu(cpu_layer, history, cpu)
                draw_row(mem_layer, "MEM", mem / 100, level(mem, 70, 90), "%d%%" % round(mem))
                draw_row(down_layer, "DN", rate_fraction(down), DOWN, rate_text(down))
                draw_row(up_layer, "UP", rate_fraction(up), UP, rate_text(up))
                canvas.flush()
                value = round(cpu / 100 * 255)
                if bar and value != shown["bar"]:
                    board.disp_bar(bar["addr"], 0, 0, bar["cols"], value)
                    board.disp_show(bar["addr"])
                    shown["bar"] = value
            except BoardError as e:     # a frame that failed did not land: start from a clear panel next time
                canvas.forget()
                shown["bar"] = None
                print(f"board: {e}", file=sys.stderr, flush=True)
            passes += 1
            if not a.mock:
                time.sleep(1.0 / HZ)
        print(f"{passes} passes took {canvas.frames} frames on the bus", flush=True)
        if a.png:
            print("wrote", board.state.panel(addr).save(a.png), flush=True)


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, signal.default_int_handler)   # stopped by kill: tidy up as for Ctrl-C
    try:
        main()
    except KeyboardInterrupt:
        pass
