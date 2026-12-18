#!/usr/bin/env python3
"""
Turn one knob into a four-control synth editor: an enc1 picks the value, its push picks the control, and a disp2
shows which control and where it is.

Built on the bbr-buttonboard library (tools/buttonboard) for a board in MIDI mode (PROTOCOL.md 8.10). The board
sends the knob as relative controller messages (64 + clicks) and the push as a note or controller of its own. This
script listens to both, keeps an absolute value from 0 to 127 for each of four controls, sends that value on to
your synth through a MIDI port of its own, and draws the control's name, value and a bar on the display.

The four controls are the MIDI sound controllers many synths answer by default: Cutoff (CC 74), Resonance (71),
Attack (73) and Release (72). Any synth with MIDI learn takes them too.

Set the board up in the config app first:
  1. Choose MIDI controller. Save, unplug and plug back in.
  2. Select the enc1's knob -> A controller, CC 20 (any number will do).
  3. Select the enc1's push -> Note, 60 (any note or controller will do). Save.

Install and run (the config website not connected to the board):

    pip install bbr-buttonboard mido python-rtmidi
    python ds_midi_knob.py               # macOS and Linux: makes a MIDI port "BBR Knob" for the synth to listen to
    python ds_midi_knob.py --out "loopMIDI Port"     # Windows cannot make one: create it in loopMIDI, name it here

    python ds_midi_knob.py --mock --png knob.png     # no board and no MIDI: made-up turns, drawn into a picture

Then, in the synth, choose "BBR Knob" (or the loopMIDI port) as its MIDI input. Do not also choose
"BBR Button Board": the knob's raw relative messages would reach it beside this script's absolute ones.
"""
import argparse
import platform
import sys
import time

from buttonboard import Board, BoardError, MockBoard

HZ = 50
W = 160                          # the disp2's panel, pixels across
BAR_X, BAR_Y, BAR_W, BAR_H = 8, 44, 144, 28
CHAR_W = 12                      # the tile's font: 12 x 16 per character
PORT_NAME = "BBR Button Board"   # the board's MIDI port (PROTOCOL.md 8.10); hosts may add to it
OUT_NAME = "BBR Knob"            # the port this script makes for the synth

# name, controller, bar colour
CONTROLS = [("CUTOFF", 74, "lime"), ("RESONANCE", 71, "yellow"), ("ATTACK", 73, "cyan"), ("RELEASE", 72, "magenta")]


def centred(text):
    return (W - CHAR_W * len(text)) // 2


def parse_action(action):
    """`note:60@2` -> ("note", 60, 2), channels 1-16. None for anything else."""
    try:
        kind, rest = action.split(":")
        num, _, chan = rest.partition("@")
        return (kind, int(num), int(chan or 1)) if kind in ("note", "cc") else None
    except (AttributeError, ValueError):
        return None


# ---- the board ---------------------------------------------------------------------------------------------------

def find_panel(board, addr=None):
    """The disp2 to draw on: the one at `addr`, or the first online that draws."""
    for t in board.tiles():
        if t["state"] == "online" and (t["addr"] == addr if addr else t["type"] == "disp2" and t.get("draw")):
            if not t.get("draw"):
                sys.exit(f"The tile at address {addr} cannot draw. This needs a disp2 on firmware 0.3.0 or newer.")
            return t["addr"]
    sys.exit(f"No {'tile at address ' + str(addr) if addr else 'disp2 that draws'} online. "
             "Check its cable and its firmware, or pass --addr.")


def find_controls(board, mock=False):
    """What the knob and its push send, from the board's map: (knob, push), each parse_action's tuple."""
    if not mock and board.hello().get("usb") != "midi":     # the mock is always frc
        print("note: the board is not in MIDI mode, so nothing will come from the knob. "
              "In the config app choose MIDI controller, save, and plug the board back in.", file=sys.stderr)
    m = board.map_get()
    knob = next((e for e in m.get("enc", []) if parse_action(e.get("midi"))), None)
    if knob is None:
        sys.exit("No knob sends a controller. In the config app select the knob, pick A controller, and save.")
    # The push is the encoder tile's own key: key 0 on an enc1, the encoder's number on an enc2 (PROTOCOL.md 15).
    btn = next((b["btn"] for b in m.get("bind", [])
                if b.get("addr") == knob["addr"] and b.get("key") == knob.get("idx", 0)), None)
    push = parse_action(m.get("midi", {}).get(str(btn))) if btn else None
    if push is None:
        print("note: the knob's push sends no note or controller, so it will not change the control. "
              "In the config app select the push and pick Note.", file=sys.stderr)
    return parse_action(knob["midi"]), push


# ---- MIDI: raw messages as lists of bytes, so --mock needs no MIDI library ------------------------------------------

def is_push(msg, push):
    """A press of the push: a Note On above velocity 0, or its controller above 0. Let go is ignored."""
    if not push or len(msg) != 3 or (msg[0] & 0x0F) + 1 != push[2]:
        return False
    status = 0x90 if push[0] == "note" else 0xB0
    return msg[0] & 0xF0 == status and msg[1] == push[1] and msg[2] > 0


def turned(msg, knob):
    """Clicks turned, clockwise positive, from the knob's relative controller (64 + clicks), else 0."""
    if len(msg) == 3 and msg[0] == 0xB0 | (knob[2] - 1) and msg[1] == knob[1]:
        return msg[2] - 64
    return 0


def open_midi(out_name):
    """(the board's input, the synth's output). The output is a port of our own unless one is named."""
    try:
        import mido
    except ImportError:
        sys.exit("This needs mido and python-rtmidi: pip install mido python-rtmidi")
    names = [n for n in mido.get_input_names() if PORT_NAME in n]
    if not names:
        sys.exit(f"No MIDI input called {PORT_NAME!r}. Is the board plugged in and in MIDI mode? "
                 f"Inputs: {', '.join(mido.get_input_names()) or 'none'}")
    if out_name:
        outs = [n for n in mido.get_output_names() if out_name in n]
        if not outs:
            sys.exit(f"No MIDI output called {out_name!r}. Outputs: {', '.join(mido.get_output_names()) or 'none'}")
        out = mido.open_output(outs[0])
    elif platform.system() == "Windows":
        sys.exit("Windows cannot make a MIDI port. Create one in loopMIDI and pass its name with --out.")
    else:
        out = mido.open_output(OUT_NAME, virtual=True)
    inp = mido.open_input(names[0])
    return (lambda: [m.bytes() for m in inp.iter_pending()]), (lambda b: out.send(mido.Message.from_bytes(b)))


def demo_midi(knob, push):
    """Made-up input for --mock: turn the first control up, push, turn the second down, push, and so on."""
    script = []
    for i, d in enumerate((4, -3, 2, 5, 6)):
        script += [[[0xB0 | (knob[2] - 1), knob[1], 64 + d]]] * 6
        if push and i < 4:
            on = [0x90 | (push[2] - 1), push[1], 127] if push[0] == "note" else [0xB0 | (push[2] - 1), push[1], 127]
            script += [[on], [on[:2] + [0]]]
    it = iter(script)
    return lambda: next(it, None)


# ---- the panel ---------------------------------------------------------------------------------------------------

def draw(layers, page, values):
    bar, label = layers
    bar.clear()
    label.clear()
    name, cc, colour = CONTROLS[page]
    value = values[page]
    label.text(centred(name), 8, name, "white")
    width = round((BAR_W - 4) * value / 127)
    if width:
        bar.fill(BAR_X + 2, BAR_Y + 2, width, BAR_H - 4, colour)
    text = f"{value}"
    label.text(centred(text), 84, text, "white")
    # one mark per control along the bottom, the current one filled
    for i, (_, _, c) in enumerate(CONTROLS):
        x = W // 2 - 2 * 14 + i * 14 + 2
        (bar.fill if i == page else bar.rect)(x, 112, 10, 8, c if i == page else "#606060")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--port", help="the board's serial port (default: found by USB id)")
    ap.add_argument("--addr", type=int, help="the display's address (default: the first disp2)")
    ap.add_argument("--out", help="send to this MIDI output instead of making one (Windows: a loopMIDI port)")
    ap.add_argument("--channel", type=int, default=1, choices=range(1, 17), metavar="1-16",
                    help="the MIDI channel to send the controls on (default 1)")
    ap.add_argument("--mock", action="store_true", help="no board and no MIDI: made-up turns, drawn into memory")
    ap.add_argument("--png", help="with --mock, write the finished panel to this file")
    a = ap.parse_args()

    with (MockBoard() if a.mock else Board.open(port=a.port)) as board:
        addr = find_panel(board, a.addr)
        if a.mock:                  # the set-up the docstring asks for: a knob on CC 20 and its push on note 60
            board.map_set(dict(board.map_get(), bind=[{"btn": 1, "addr": 3, "key": 0}],
                               midi={"1": "note:60"}, enc=[{"addr": 3, "idx": 0, "cw": 2, "ccw": 3,
                                                           "midi": "cc:20"}]))
        knob, push = find_controls(board, a.mock)
        if a.mock:
            sent = []
            read, send = demo_midi(knob, push), sent.append
        else:
            pending, send = open_midi(a.out)
            # read() gives one batch of messages per pass, None when there will be no more (only --mock ends)
            read = pending

        canvas = board.canvas(addr)
        frame = canvas.layer()
        frame.rect(BAR_X, BAR_Y, BAR_W, BAR_H, "white")
        layers = (canvas.layer(), canvas.layer())
        # A tile that drops off the bus comes back blank: draw it all again, not just what changed.
        board.on("tile", lambda ev: ev.get("addr") == addr and canvas.forget())
        print(f"knob on CC {knob[1]}, display at address {addr}"
              + ("" if a.mock else f", sending to {a.out or OUT_NAME}; Ctrl-C to stop"), flush=True)

        page, values, passes, dirty = 0, [64] * len(CONTROLS), 0, True
        while True:
            batch = read()
            if batch is None:
                break
            for msg in batch:
                if is_push(msg, push):
                    page, dirty = (page + 1) % len(CONTROLS), True
                elif turned(msg, knob):
                    v = max(0, min(127, values[page] + turned(msg, knob)))
                    if v != values[page]:
                        values[page], dirty = v, True
                        send([0xB0 | (a.channel - 1), CONTROLS[page][1], v])
            if dirty:
                try:
                    draw(layers, page, values)
                    canvas.flush()
                    dirty = False
                except BoardError as e:     # a frame that failed did not land: start from a clear panel next time
                    canvas.forget()
                    print(f"board: {e}", file=sys.stderr, flush=True)
            passes += 1
            if not a.mock:
                time.sleep(1.0 / HZ)
        print(f"{passes} passes took {canvas.frames} frames on the bus", flush=True)
        if a.mock:
            print(f"sent {len(sent)} controller messages; ended at "
                  + ", ".join(f"{n.lower()} {v}" for (n, _, _), v in zip(CONTROLS, values)), flush=True)
        if a.png:
            print("wrote", board.state.panel(addr).save(a.png), flush=True)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
