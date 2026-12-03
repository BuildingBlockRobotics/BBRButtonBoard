#!/usr/bin/env python3
"""
Show the robot's speed on a disp2 as a dial: a needle over a stored dial face, and the number under it.

Built on the bbr-buttonboard library (tools/buttonboard) and its Canvas (PROTOCOL.md 14.10). The dial face -- the
arc, the ticks, the numbers and a red band at the top of the range -- is drawn by this script and stored on the
tile once, in a picture slot (14.9). After that only the needle crosses the bus: moving it is two frames, one to
put back the part of the face it covered and one to draw it where it is now. --image stores a face of your own
instead; the needle turns about the panel's point (80, 66) and sweeps 240 degrees, zero at the lower left.

The robot has to publish its speed. In robotPeriodic(), for a WPILib drive:

    ChassisSpeeds v = drive.getChassisSpeeds();
    SmartDashboard.putNumber("Speed", Math.hypot(v.vxMetersPerSecond, v.vyMetersPerSecond));

The dial shows the size of the number, so a speed that goes negative in reverse reads the same as forwards.

Install and run (the board in frc mode, the config website not connected to it):

    pip install "bbr-buttonboard[networktables]"
    python ds_speed.py --team 1234
    python ds_speed.py --team 1234 --max 20 --units ft/s
    python ds_speed.py --team 1234 --image dial.png     # needs bbr-buttonboard[pictures]

    python ds_speed.py --demo                        # a made-up speed rising and falling
    python ds_speed.py --mock --png speed.png        # no board either: draw it into a picture
"""
import argparse
import math
import sys
import time

from buttonboard import Board, BoardError, MockBoard, crc16_ccitt_false, picture_bytes
from buttonboard.companion import DEFAULT_STALE_AFTER, MappingSource, NetworkTablesSource
from buttonboard.draw import GLYPH_H, GLYPH_W, Framebuffer, rgb565

HZ = 20
CX, CY = 80, 66                  # the needle's pivot, in the panel's pixels
SWEEP = 240                      # degrees from zero to full scale
START = 210                      # zero's direction: counter-clockwise from pointing right
RADIUS = 58                      # the face's outer arc
NEEDLE = 46                      # pivot to tip
STEP_DEG = 2                     # the needle moves in steps this size, so noise does not redraw it
READOUT_Y = 104                  # the number and units, under the dial between the arc's ends


def find_panel(board, addr=None):
    """The disp2 to draw on: the one at `addr`, or the first online that draws lines."""
    for t in board.tiles():
        if t["state"] == "online" and (t["addr"] == addr if addr else t["type"] == "disp2" and t.get("draw")):
            if not t.get("draw"):
                sys.exit(f"The tile at address {addr} does not draw lines. This needs a disp2 on current firmware.")
            return t
    sys.exit(f"No {'tile at address ' + str(addr) if addr else 'disp2 that draws lines'} online. "
             "Check its cable and its firmware, or pass --addr.")


def at(degrees, r):
    """The panel point `r` pixels from the pivot in direction `degrees` (counter-clockwise, y up)."""
    a = math.radians(degrees)
    return CX + r * math.cos(a), CY - r * math.sin(a)


def angle(fraction):
    return START - SWEEP * min(1.0, max(0.0, fraction))


def label(value):
    return f"{value:g}" if value == int(value) or value >= 10 else f"{value:.1f}"


def dial_face(px_w, px_h, top, majors=5, minors=2):
    """The face as RGB565 bytes for a slot, drawn with the library's Framebuffer -- the tile's own line stepping
    and font, so no Pillow is needed and the stored face matches the preview."""
    fb = Framebuffer(px_w, px_h)
    white, grey, red = rgb565("white"), rgb565("#808080"), rgb565("red")

    def line(p, q, colour):
        fb.line(int(round(p[0])), int(round(p[1])), int(round(q[0])), int(round(q[1])), colour)

    def arc(r, f0, f1, colour, steps=54):
        n = max(2, int(steps * (f1 - f0)) + 1)
        pts = [at(angle(f0 + (f1 - f0) * i / (n - 1)), r) for i in range(n)]
        for p, q in zip(pts, pts[1:]):
            line(p, q, colour)

    arc(RADIUS, 0.0, 1.0, white)
    for r in range(RADIUS - 5, RADIUS - 1):          # the last fifth of the range, a red band inside the arc
        arc(r, 0.8, 1.0, red)
    for i in range(majors * minors + 1):
        a = angle(i / (majors * minors))
        major = i % minors == 0
        line(at(a, RADIUS - (10 if major else 6)), at(a, RADIUS), white if major else grey)
        if major:
            text = label(top * i / (majors * minors))
            x, y = at(a, RADIUS - 26)
            x, y = int(round(x - len(text) * GLYPH_W / 2)), int(round(y - GLYPH_H / 2))
            if 0 <= x and x + len(text) * GLYPH_W <= px_w and 0 <= y and y + GLYPH_H <= px_h:
                fb.text(x, y, text, white, 0)
    return bytes(b for v in fb.px for b in (v >> 8, v & 0xFF))


def store_face(board, addr, slot, data):
    """Put the face in the slot, unless it is already there: a slot's CRC says which picture it holds, so only a
    new face -- a different --max or --image -- costs the few seconds it takes to load."""
    info = board.disp_slot_info(addr, slot)
    if info and info["len"] == len(data) and info["crc"] == crc16_ccitt_false(data):
        return
    print(f"storing the dial face in slot {slot} (once)...", flush=True)
    board.disp_slot_store(addr, slot, data, "rgb565",
                          on_progress=lambda done, total: print(f"\r  {100 * done // total}%", end="", flush=True))
    print(flush=True)


def draw_needle(layer, fraction, colour):
    """A tapered needle, five lines from a short base behind the pivot meeting at the tip -- one LINE frame -- and
    a hub over its root."""
    layer.clear()
    if fraction is None:
        return
    a = round(angle(fraction) / STEP_DEG) * STEP_DEG
    tip, tail = at(a, NEEDLE), at(a + 180, 6)
    dx, dy = math.cos(math.radians(a + 90)), -math.sin(math.radians(a + 90))
    for k in (-2, -1, 0, 1, 2):
        layer.line(tail[0] + k * dx, tail[1] + k * dy, tip[0], tip[1], colour)
    layer.fill(CX - 2, CY - 2, 5, 5, "#C0C0C0")


def draw_readout(layer, speed, units, px_w):
    """The number and its units, the same width every time, so each one covers the last and costs one frame."""
    layer.clear()
    number, fg = ("--.-", "#808080") if speed is None else (f"{min(speed, 99.9):4.1f}", "white")
    text = f"{number} {units}" if units else number
    layer.text(px_w // 2 - len(text) * GLYPH_W // 2, READOUT_Y, text, fg, "black")


def demo_speed(t, top):
    """Up to near full scale and back, with a little wobble, the way a robot accelerating and braking looks."""
    return max(0.0, top * (0.5 - 0.48 * math.cos(t / 2)) + top * 0.02 * math.sin(t * 7))


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--team", type=int, help="team number, to find the robot")
    ap.add_argument("--server", help="NetworkTables server address instead of the team's robot")
    ap.add_argument("--key", default="Speed",
                    help="the entry to show: a name under /SmartDashboard, or a full path starting with /")
    ap.add_argument("--max", type=float, default=5.0, help="full scale (default: 5)")
    ap.add_argument("--units", default="m/s", help="after the number, up to 4 characters; '' for none (default: m/s)")
    ap.add_argument("--colour", default="#FF8000", help="the needle's colour (default: orange)")
    ap.add_argument("--image", help="a dial face of your own instead of the drawn one, the panel's shape")
    ap.add_argument("--slot", type=int, default=0, help="the picture slot the face is kept in (default: 0)")
    ap.add_argument("--port", help="the board's serial port (default: found by USB id)")
    ap.add_argument("--addr", type=int, help="the display's address (default: the first disp2 that draws)")
    ap.add_argument("--demo", action="store_true", help="a made-up speed rising and falling, no robot needed")
    ap.add_argument("--mock", action="store_true", help="no board: draw into memory (implies --demo)")
    ap.add_argument("--png", help="with --mock, write the finished panel to this file")
    a = ap.parse_args()
    if a.max <= 0:
        sys.exit("--max must be more than 0.")
    if len(a.units) > 4:
        sys.exit("--units is at most 4 characters: more would run into the dial's arc.")

    clock = time.monotonic
    if a.mock:
        ticks = iter(range(10 ** 9))
        clock = lambda: next(ticks) / HZ            # noqa: E731 -- made-up time, so --mock does not wait
    if a.demo or a.mock:
        source = MappingSource(lambda: {a.key: demo_speed(clock(), a.max)})
    elif a.team or a.server:
        source = NetworkTablesSource(team=a.team, server=a.server, identity="bbr-ds-speed")
    else:
        sys.exit("Give --team (or --server), so the script can find the robot. Or try --demo.")
    source.names([a.key])

    with (MockBoard() if a.mock else Board.open(port=a.port)) as board:
        tile = find_panel(board, a.addr)
        addr, px_w, px_h = tile["addr"], tile["pxW"], tile["pxH"]
        if not tile.get("slots"):
            sys.exit(f"The tile at address {addr} has no picture store, so it cannot keep the dial face.")
        face = picture_bytes(a.image, px_w, px_h, "rgb565") if a.image else dial_face(px_w, px_h, a.max)
        store_face(board, addr, a.slot, face)
        canvas = board.canvas(addr, slot=a.slot)
        readout = canvas.layer()
        needle = canvas.layer()                     # made last, so it is drawn over the number if they meet
        # A tile that drops off the bus comes back blank: draw it all again, not just what changed.
        board.on("tile", lambda ev: ev.get("addr") == addr and canvas.forget())
        print(f"drawing on the display at address {addr}" + ("" if a.mock else "; Ctrl-C to stop"), flush=True)

        last_good, speed, passes = None, None, 0
        while not a.mock or passes < 100:
            now = clock()
            v = (source.poll() or {}).get(a.key)
            if isinstance(v, (int, float)) and not isinstance(v, bool) and not math.isnan(v):
                last_good, speed = now, abs(float(v))
            fresh = last_good is not None and now - last_good <= DEFAULT_STALE_AFTER
            try:
                draw_needle(needle, speed / a.max if fresh else None, a.colour)
                draw_readout(readout, speed if fresh else None, a.units, px_w)
                canvas.flush()
            except BoardError as e:     # a frame that failed did not land: start from a clear panel next time
                canvas.forget()
                print(f"display {addr}: {e}", file=sys.stderr, flush=True)
            passes += 1
            if not a.mock:
                time.sleep(1.0 / HZ)
        print(f"{passes} passes took {canvas.frames} frames on the bus", flush=True)
        if a.png:
            print("wrote", board.state.panel(addr).save(a.png), flush=True)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
