#!/usr/bin/env python3
"""
Show what's playing on a disp1, disp2 or disp3: the track, the artist, a progress bar and the time, from Spotify,
Apple Music or any player the computer knows about. The play key glows green while it plays.

Built on the bbr-buttonboard library (tools/buttonboard) for a board in desk mode (PROTOCOL.md 8.9), or any mode with
a config channel. The pad's own media keys do the playing, pausing and skipping, with no script at all; this is the
feedback. It writes to every display it finds, each in its own layout:

  disp2    drawn: the player's name, the title, the artist and the album, a progress bar with a dot on it, the time
           gone and the time left, and a play or pause sign. Spotify green, Apple Music pink, anything else blue.
  disp3    21 x 8 text: the title in double height, the artist and the album, then the bar and the times.
  disp1    21 x 4 text: the title, the artist, the bar and the times.

A title too long for its row scrolls. A key the config app maps to Play / pause is green while something plays and
amber, breathing, while it is paused. With nothing playing the displays say so and the key keeps its own colour.

  macOS    Spotify or Music, through AppleScript. Only a player that is already running is asked, so the script
           never starts one. macOS asks once whether the terminal may control it: allow it.
  Linux    any MPRIS player (Spotify, VLC, browsers), through playerctl.
  Windows  any player in the media overlay, through winsdk: pip install winsdk.

Install and run (the config website not connected to the board):

    pip install bbr-buttonboard
    python ds_nowplaying.py
    python ds_nowplaying.py --addr 6 --addr 11          # just these displays

    python ds_nowplaying.py --mock --png np.png          # no board and no player: made up, drawn into pictures
"""
import argparse
import platform
import shutil
import signal
import subprocess
import sys
import time

from buttonboard import Board, BoardError, MockBoard
from buttonboard.draw import GLYPH_H, GLYPH_W

HZ = 4                                          # the marquee's step, and how often the player is asked
ASK_EVERY = 2                                   # passes between asking the player; the clock runs on in between
PANELS = ("disp1", "disp2", "disp3")
W = 160
ACCENT = {"Spotify": "#1ED760", "Music": "#FA4D6A"}
OTHER = "#3AA0FF"
GREY, TRACK = "#9A9A9A", "#2A2A2A"
PLAYING_KEY, PAUSED_KEY = ("00C040", None), ("FF8000", "breathe")


# ---- the player: a dict {player, playing, title, artist, album, pos, length} or None ----------------------------

def _run(*cmd):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=3).stdout


MAC_SCRIPT = '''
tell application "%s"
    if player state is stopped then return ""
    set t to current track
    set d to duration of t
    if d > 10000 then set d to d / 1000
    return (player state as text) & tab & (name of t) & tab & (artist of t) & tab & (album of t) & tab & \
(player position as text) & tab & (d as text)
end tell
'''


def mac_player():
    """Spotify, then Music: the first one running that is playing, else the first one paused. Spotify's duration is
    in milliseconds and Music's in seconds, hence the d > 10000."""
    found = []
    for app in ("Spotify", "Music"):
        if subprocess.run(["pgrep", "-x", app], capture_output=True).returncode:
            continue                                # not running: asking would start it
        out = _run("osascript", "-e", MAC_SCRIPT % app).rstrip("\n")
        f = out.split("\t")
        if len(f) == 6:
            num = lambda s: float(s.replace(",", "."))      # noqa: E731 -- a comma where the locale says so
            found.append({"player": app, "playing": f[0] == "playing", "title": f[1], "artist": f[2],
                          "album": f[3], "pos": num(f[4]), "length": num(f[5])})
    return next((p for p in found if p["playing"]), found[0] if found else None)


def linux_player():
    if not shutil.which("playerctl"):
        sys.exit("Reading the player on Linux needs playerctl: sudo apt install playerctl")
    fmt = "{{playerName}}\t{{status}}\t{{title}}\t{{artist}}\t{{album}}\t{{position}}\t{{mpris:length}}"
    f = _run("playerctl", "metadata", "--format", fmt).rstrip("\n").split("\t")
    if len(f) != 7 or f[1] not in ("Playing", "Paused"):
        return None
    return {"player": f[0].capitalize(), "playing": f[1] == "Playing", "title": f[2], "artist": f[3],
            "album": f[4], "pos": int(f[5] or 0) / 1e6, "length": int(f[6] or 0) / 1e6}


def windows_player():
    import asyncio
    from winsdk.windows.media.control import \
        GlobalSystemMediaTransportControlsSessionManager as Manager    # pip install winsdk

    async def ask():
        session = (await Manager.request_async()).get_current_session()
        if session is None:
            return None
        props = await session.try_get_media_properties_async()
        line = session.get_timeline_properties()
        status = session.get_playback_info().playback_status     # 4 playing, 5 paused
        if status not in (4, 5):
            return None
        app = session.source_app_user_model_id.lower()
        return {"player": "Spotify" if "spotify" in app else "Music" if "music" in app else "Player",
                "playing": status == 4, "title": props.title, "artist": props.artist, "album": props.album_title,
                "pos": line.position.total_seconds(), "length": line.end_time.total_seconds()}
    return asyncio.run(ask())


def player_reader():
    system = platform.system()
    if system == "Darwin":
        return mac_player
    if system == "Linux":
        return linux_player
    if system == "Windows":
        try:
            import winsdk  # noqa: F401
        except ImportError:
            sys.exit("Reading the player on Windows needs winsdk: pip install winsdk")
        return windows_player
    sys.exit(f"Don't know how to find the player on {system}.")


# ---- what goes on the displays ----------------------------------------------------------------------------------

def ascii_only(text):
    """The tiles draw 0x20-0x7E: accents lose their marks, anything else becomes a space."""
    import unicodedata
    plain = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode()
    return "".join(c if " " <= c <= "~" else " " for c in plain).strip()


def mmss(seconds):
    s = max(0, int(seconds))
    return "%d:%02d" % divmod(s, 60)


HOLD = 2 * HZ                                   # steps a long title rests at its start before it scrolls


def marquee(text, width, step):
    """`text` in `width` characters. Longer, it rests at its start for HOLD steps, then scrolls a character a step
    round to its start again, with a gap before it repeats. `step` counts from when the track started."""
    if len(text) <= width:
        return text
    loop = text + "   "
    i = max(0, step % (HOLD + len(loop)) - HOLD)
    return (loop + loop)[i:i + width]


def draw_text_panel(screen, now, step):
    """disp1 (4 rows) and disp3 (8 rows): rows of text and a BAR."""
    cols, rows = screen.cols, screen.rows
    if now is None:
        lines = ["", "NOTHING PLAYING"] + [""] * (rows - 2)
        for r in range(rows):
            screen.text(r, lines[r].center(cols) if lines[r] else "")
        return screen.flush()
    title, artist, album = (ascii_only(now[k]) for k in ("title", "artist", "album"))
    frac = now["pos"] / now["length"] if now["length"] else 0
    times = ("> " if now["playing"] else "||") + " " + mmss(now["pos"])
    times = times + ("-" + mmss(now["length"] - now["pos"])).rjust(cols - len(times))
    if rows >= 8:
        screen.text(0, marquee(title, cols, step), double=True)
        screen.text(2, "")
        screen.text(3, marquee(artist, cols, step))
        screen.text(4, marquee(album, cols, step))
        screen.text(5, "")
        screen.bar(6, 0, cols, round(frac * 255))
        screen.text(7, times)
    else:
        screen.text(0, marquee(title, cols, step))
        screen.text(1, marquee(artist, cols, step))
        screen.bar(2, 0, cols, round(frac * 255))
        screen.text(3, times)
    return screen.flush()


def draw_disp2(layers, now, step):
    """The disp2, drawn: every part on its own layer so only what changed goes out."""
    head, title, artist, album, bar, times, sign = layers
    for layer in layers:
        layer.clear()
    if now is None:
        msg = "NOTHING"
        title.text((W - len(msg) * GLYPH_W) // 2, 40, msg, GREY, "black")
        msg = "PLAYING"
        artist.text((W - len(msg) * GLYPH_W) // 2, 60, msg, GREY, "black")
        return
    accent = ACCENT.get(now["player"], OTHER)
    cols = W // GLYPH_W
    name = ascii_only(now["player"]).upper()[:cols]
    head.text(0, 2, name, accent, "black")
    title.text(0, 24, marquee(ascii_only(now["title"]), cols, step), "white", "black")
    artist.text(0, 44, marquee(ascii_only(now["artist"]), cols, step), accent, "black")
    album.text(0, 64, ascii_only(now["album"])[:cols], GREY, "black")
    # the bar: a track the full width, the played part over it, and a dot where it is now
    x0, x1, y = 6, W - 6, 92
    played = x0 + round((now["pos"] / now["length"] if now["length"] else 0) * (x1 - x0))
    bar.fill(x0, y, x1 - x0, 4, TRACK)
    if played > x0:
        bar.fill(x0, y, played - x0, 4, accent)
    bar.fill(max(x0, played - 3), y - 2, 7, 8, "white")
    gone, left = mmss(now["pos"]), "-" + mmss(now["length"] - now["pos"])
    times.text(0, 104, gone, GREY, "black")
    times.text(W - len(left) * GLYPH_W, 104, left, GREY, "black")
    # play or pause, centred between the times
    cx, cy = W // 2, 104 + GLYPH_H // 2
    if now["playing"]:
        for i in range(12):                         # a triangle pointing right, one column at a time
            h = 12 - i
            sign.fill(cx - 6 + i, cy - h // 2, 1, h, accent)
    else:
        sign.fill(cx - 6, cy - 6, 4, 12, accent)
        sign.fill(cx + 2, cy - 6, 4, 12, accent)


# ---- a made-up player for --mock -------------------------------------------------------------------------------

class FakePlayer(object):
    """A long title that has to scroll, paused halfway, then the next track."""

    def __init__(self, clock):
        self.clock = clock

    def __call__(self):
        t = self.clock()
        if t < 6:
            return {"player": "Spotify", "playing": True, "title": "Midnight City (Extended Mix)",
                    "artist": "M83", "album": "Hurry Up, We're Dreaming", "pos": 61 + t, "length": 243}
        if t < 9:
            return {"player": "Spotify", "playing": False, "title": "Midnight City (Extended Mix)",
                    "artist": "M83", "album": "Hurry Up, We're Dreaming", "pos": 67, "length": 243}
        if t < 13:
            return {"player": "Music", "playing": True, "title": "Clair de Lune", "artist": "Claude Debussy",
                    "album": "Suite bergamasque", "pos": 100 + t, "length": 302}
        return None


def _mock(addr, kind, uid, **kw):
    t = {"addr": addr, "type": kind, "uid": uid, "fw": "0.5.2", "proto": 1, "keys": 0, "leds": 0, "enc": 0,
         "caps": 19, "state": "online", "crcErr": 0, "missed": 0, "lastSeen": 2, "pressed": [], "debounce": 5}
    t.update(kw)
    return t


MOCK_TILES = [_mock(4, "disp1", "77BB01", cols=21, rows=4),
              _mock(6, "disp2", "D2C0A9", caps=83, cols=13, rows=8, pxW=160, pxH=128, slots=32, draw=True),
              _mock(11, "disp3", "F94F47", cols=21, rows=8)]
MOCK_SHOTS = {12: "playing", 30: "paused", 44: "music"}


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--addr", type=int, action="append",
                    help="a display's address; repeat for more (default: every disp1, disp2 and disp3 online)")
    ap.add_argument("--port", help="the board's serial port (default: found by USB id)")
    ap.add_argument("--mock", action="store_true", help="no board and no player: made up")
    ap.add_argument("--png", help="with --mock, the disp2 at each step: np.png gives np-playing.png and so on")
    a = ap.parse_args()

    clock = time.monotonic
    if a.mock:
        ticks = iter(range(10 ** 9))
        clock = lambda: next(ticks) / HZ            # noqa: E731 -- made-up time, so --mock does not wait
        read = FakePlayer(lambda: passes / HZ)
    else:
        read = player_reader()

    with (MockBoard(tiles=MOCK_TILES) if a.mock else Board.open(port=a.port)) as board:
        tiles = [t for t in board.tiles() if t["state"] == "online"
                 and (t["addr"] in a.addr if a.addr else t["type"] in PANELS)]
        if not tiles:
            sys.exit(f"No {'disp1, disp2 or disp3' if not a.addr else 'display at ' + ', '.join(map(str, a.addr))} "
                     "online. Check the cables, or pass --addr.")
        texts, drawn = {}, {}
        for t in tiles:
            if t.get("draw") and (t.get("pxW"), t.get("pxH")) == (160, 128):
                canvas = board.canvas(t["addr"])
                drawn[t["addr"]] = (canvas, [canvas.layer() for _ in range(7)])
            else:
                texts[t["addr"]] = board.screen(t["addr"])
        hid = board.map_get().get("hid", {})
        play_keys = sorted(int(b) for b, act in hid.items() if act in ("play_pause", "play"))
        shown = {"key": None}

        def rejoined(ev):
            """A tile that drops off the bus comes back blank: draw it all again, not just what changed."""
            if ev.get("state") == "online":
                if ev.get("addr") in drawn:
                    drawn[ev["addr"]][0].forget()
                if ev.get("addr") in texts:
                    texts[ev["addr"]].forget()
                shown["key"] = None
        board.on("tile", rejoined)
        print("showing what's playing on " + ", ".join(f"the {t['type']} at {t['addr']}" for t in tiles)
              + (f"; play key on button {', '.join(map(str, play_keys))}" if play_keys else "")
              + ("" if a.mock else "; Ctrl-C to stop"), flush=True)

        passes, now, asked_at = 0, None, 0.0
        track, started = None, 0                    # the marquees count from the start of each track
        try:
            while not a.mock or passes < 60:
                t = clock()
                if passes % ASK_EVERY == 0:
                    try:
                        now, asked_at = read(), t
                    except Exception as e:      # a player quitting mid-question: try again next time
                        print(f"player: {e}", file=sys.stderr, flush=True)
                        now = None
                elif now and now["playing"]:    # between questions the clock runs on by itself
                    now = dict(now, pos=min(now["length"], now["pos"] + (t - asked_at)))
                    asked_at = t
                if now and (now["title"], now["artist"]) != track:
                    track, started = (now["title"], now["artist"]), passes
                step = passes - started
                try:
                    for addr, screen in texts.items():
                        draw_text_panel(screen, now, step)
                    for addr, (canvas, layers) in drawn.items():
                        draw_disp2(layers, now, step)
                        canvas.flush()
                    key = None if now is None else PLAYING_KEY if now["playing"] else PAUSED_KEY
                    if key != shown["key"]:
                        if key is None:
                            board.led_reset()
                        for b in play_keys if key else []:
                            board.led(b, *key)
                        shown["key"] = key
                except BoardError as e:     # a frame that failed did not land: send everything again next pass
                    for canvas, _ in drawn.values():
                        canvas.forget()
                    for screen in texts.values():
                        screen.forget()
                    shown["key"] = None
                    print(f"board: {e}", file=sys.stderr, flush=True)
                if a.mock and a.png and passes in MOCK_SHOTS:
                    for addr in drawn:
                        path = a.png[:-4] if a.png.endswith(".png") else a.png
                        print("wrote", board.state.panel(addr).save(f"{path}-{MOCK_SHOTS[passes]}.png"), flush=True)
                    for addr in texts:
                        print(f"{next(x['type'] for x in tiles if x['addr'] == addr)} at {MOCK_SHOTS[passes]}:")
                        for line in board.state.screen_text(addr):
                            print("  |" + line + "|")
                passes += 1
                if not a.mock:
                    time.sleep(1.0 / HZ)
        finally:
            board.led_reset()
        frames = sum(c.frames for c, _ in drawn.values())
        print(f"{passes} passes took {frames} frames on the bus", flush=True)


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, signal.default_int_handler)   # stopped by kill: tidy up as for Ctrl-C
    try:
        main()
    except KeyboardInterrupt:
        pass
