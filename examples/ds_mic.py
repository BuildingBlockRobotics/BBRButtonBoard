#!/usr/bin/env python3
"""
A mic mute key: press it to mute the computer's microphone, and it glows red for as long as the mic is muted.

Built on the bbr-buttonboard library (tools/buttonboard) for a board in desk mode (PROTOCOL.md 8.9), or any mode with
a config channel. It is the computer's own microphone mute, not one app's, so a call in Teams, Zoom, Meet or Discord
hears nothing while the key is red, whichever app it is. The light follows the mic, not the key: mute it from the
menu bar or the keyboard and the key turns red too.

The press reaches the script the way ds_focus.py's does, through the board's counters (PROTOCOL.md 18): a one-key
`count` section is put into the map in the board's memory, never saved, and taken out again when the script stops.
With --watch-only the map is left alone and the key only shows the state, for a key that already sends an app's own
mute shortcut.

  red      muted.
  green    live (--live off leaves the key dark instead).

  macOS    muting sets the input volume to 0 and unmuting puts back what it was, which is what the menu bar does.
  Linux    PipeWire (wpctl) or PulseAudio (pactl), the default source.
  Windows  needs pycaw: pip install pycaw.

Install and run (the config website not connected to the board):

    pip install bbr-buttonboard
    python ds_mic.py                        # the first mx1rgb, else the first key with a light
    python ds_mic.py --key 2:2              # an mx3rgb's right-hand key
    python ds_mic.py --key 4 --watch-only   # a key the config app already maps to Teams' Ctrl+Shift+M

    python ds_mic.py --mock                 # no board and no mic: a made-up one, pressed twice
"""
import argparse
import platform
import queue
import re
import signal
import subprocess
import sys
import time

from buttonboard import Board, BoardError, MockBoard

from ds_focus import _mock, bound_elsewhere, pick_key, with_keys

HZ = 5                                          # osascript takes tens of milliseconds a call
VAR = "mic"
MUTED, LIVE = "FF0000", "00A040"


# ---- the computer's microphone: muted() -> True, False, or None when it cannot be read; toggle() ----------------

def _run(*cmd):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=2).stdout


class MacMic(object):
    """macOS has no input mute an AppleScript can reach, so muted is an input volume of 0, as the menu bar does it."""

    def __init__(self):
        self.level = 75                             # what unmuting puts back if the mic was muted at the start

    def muted(self):
        v = re.search(r"input volume:(\d+)", _run("osascript", "-e", "get volume settings"))
        if not v:                                   # "missing value": an input with no volume control
            return None
        if int(v.group(1)):
            self.level = int(v.group(1))
        return int(v.group(1)) == 0

    def toggle(self):
        level = self.level if self.muted() else 0
        _run("osascript", "-e", f"set volume input volume {level}")


class LinuxMic(object):
    def muted(self):
        try:                                        # PipeWire: "Volume: 0.50 [MUTED]"
            out = _run("wpctl", "get-volume", "@DEFAULT_AUDIO_SOURCE@")
            if "Volume" in out:
                return "MUTED" in out
        except FileNotFoundError:
            pass
        m = re.search(r"Mute:\s*(yes|no)", _run("pactl", "get-source-mute", "@DEFAULT_SOURCE@"))
        return m.group(1) == "yes" if m else None

    def toggle(self):
        try:
            if "Volume" in _run("wpctl", "get-volume", "@DEFAULT_AUDIO_SOURCE@"):
                _run("wpctl", "set-mute", "@DEFAULT_AUDIO_SOURCE@", "toggle")
                return
        except FileNotFoundError:
            pass
        _run("pactl", "set-source-mute", "@DEFAULT_SOURCE@", "toggle")


class WindowsMic(object):
    def __init__(self):
        from pycaw.pycaw import AudioUtilities      # pip install pycaw
        mic = AudioUtilities.GetMicrophone()
        ep = getattr(mic, "EndpointVolume", None)   # pycaw 2025 and later
        if ep is None:                              # older pycaw: activate the interface by hand
            from ctypes import POINTER, cast
            from comtypes import CLSCTX_ALL
            from pycaw.pycaw import IAudioEndpointVolume
            ep = cast(mic.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None), POINTER(IAudioEndpointVolume))
        self.ep = ep

    def muted(self):
        return bool(self.ep.GetMute())

    def toggle(self):
        self.ep.SetMute(not self.ep.GetMute(), None)


class MockMic(object):
    def __init__(self):
        self.state = False

    def muted(self):
        return self.state

    def toggle(self):
        self.state = not self.state


def microphone():
    system = platform.system()
    if system == "Darwin":
        return MacMic()
    if system == "Linux":
        return LinuxMic()
    if system == "Windows":
        try:
            return WindowsMic()
        except ImportError:
            sys.exit("Reading the microphone on Windows needs pycaw: pip install pycaw")
    sys.exit(f"Don't know how to reach the microphone on {system}.")


MOCK_TILES = [_mock(2, "mx3", "3A1102", keys=3, leds=3, caps=7), _mock(3, "mx1", "3A1103", keys=1, leds=1, caps=7)]
MOCK_PRESSES = (10, 30)                         # pass numbers: mute, then unmute


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--key", help="the mute key, ADDR or ADDR:KEY (default: the first mx1rgb, else the first lit key)")
    ap.add_argument("--watch-only", action="store_true",
                    help="only light the key; it mutes nothing itself (for a key that sends an app's mute shortcut)")
    ap.add_argument("--live", default=LIVE, help=f"the key's colour while the mic is live, hex or off (default: {LIVE})")
    ap.add_argument("--port", help="the board's serial port (default: found by USB id)")
    ap.add_argument("--mock", action="store_true", help="no board and no mic: a made-up one, pressed twice")
    a = ap.parse_args()

    mic = MockMic() if a.mock else microphone()
    if mic.muted() is None:
        sys.exit("This input has no volume control, so its mute cannot be read. Pick another microphone.")

    with (MockBoard(tiles=MOCK_TILES) if a.mock else Board.open(port=a.port)) as board:
        tiles = board.tiles()
        addr, key = pick_key(tiles, a.key)
        original = None if a.watch_only else board.map_get()
        if original is not None:
            if bound_elsewhere(original, addr, key):
                print(f"note: key {key} on the tile at address {addr} is also bound in the config app, so each press "
                      "sends that too. Use --watch-only if that is an app's own mute.", file=sys.stderr, flush=True)
            board.map_set(with_keys(original, [(VAR, addr, key)]))
        presses = queue.Queue()
        board.on("count", lambda ev: ev.get("name") == VAR and ev.get("v") and presses.put(ev["v"]))
        shown = {"light": None}
        board.on("tile", lambda ev: ev.get("addr") == addr and ev.get("state") == "online"
                 and shown.update(light=None))      # back on the bus dark: light it again
        print(f"mic key: key {key} on the tile at address {addr}"
              + (", lighting only" if a.watch_only else ", press to mute")
              + ("" if a.mock else "; Ctrl-C to stop"), flush=True)

        passes, changes = 0, []
        try:
            while not a.mock or passes < 50:
                if a.mock and passes in MOCK_PRESSES:
                    board.press(addr, key)
                n = 0
                while not presses.empty():
                    presses.get()
                    n += 1
                if n:
                    board.count_set(VAR, 0)               # so the next press is a change, and 255 is never reached
                if n % 2:                                 # two presses between looks cancel out
                    mic.toggle()
                muted = mic.muted()
                try:
                    light = MUTED if muted else a.live
                    if muted is not None and light != shown["light"]:
                        board.led_tile(addr, key, light)
                        shown["light"] = light
                        changes.append("muted" if muted else "live")
                except BoardError as e:
                    shown["light"] = None
                    print(f"board: {e}", file=sys.stderr, flush=True)
                passes += 1
                if not a.mock:
                    time.sleep(1.0 / HZ)
        finally:
            if original is not None:
                board.map_set(original)               # the map as it was: the counter and its key gone again
            board.led_reset()
        if a.mock:
            print(f"the key went {', then '.join(changes)}", flush=True)


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, signal.default_int_handler)   # stopped by kill: tidy up as for Ctrl-C
    try:
        main()
    except KeyboardInterrupt:
        pass
