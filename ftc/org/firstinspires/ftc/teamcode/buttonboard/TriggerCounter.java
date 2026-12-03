package org.firstinspires.ftc.teamcode.buttonboard;

/**
 * A counter the Button Board keeps, read from an xinput trigger (PROTOCOL.md §18.6,
 * rev 0.60).
 *
 * <p>The board can keep small tallies itself: keys add to them and a display shows
 * them, with no robot code at all (§18). A variable whose map entry has
 * {@code "trigger": "rt"} or {@code "lt"} also puts its value on that trigger, so
 * the OpMode can read it:
 *
 * <pre>
 * TriggerCounter tips = new TriggerCounter();
 * while (opModeIsActive()) {
 *     if (tips.update(gamepad2.right_trigger) &amp;&amp; tips.value() &gt;= 4) ...   // the board's gamepad
 * }
 * </pre>
 *
 * <p>Unlike {@link TriggerKnob}, the value is <em>absolute</em>: the trigger carries
 * the count itself, 0..255, not a click count that wraps. A loop that misses a
 * report loses nothing, because the next one carries the whole value, and there is
 * nothing to zero. To start a match at zero, send the code the map gives
 * {@code {"count":"reset"}} from {@code start()} with {@link ButtonBoard#sendCode(int)}.
 *
 * <p>The value is raw: a counter kept in tenths (a map {@code "unit": 10}) reads
 * here in tenths too. Divide with {@link #in(int)}.
 *
 * <p>Platform-free, so it is tested on a desktop JDK with the rest of the library.
 */
public final class TriggerCounter {
    private int value;
    private boolean seen;

    /** Feed this loop's trigger reading; true when the value changed (and on the first read). */
    public boolean update(float trigger) {
        int v = TriggerKnob.rawOf(trigger);
        boolean changed = !seen || v != value;
        value = v;
        seen = true;
        return changed;
    }

    /** The counter's value as of the last {@link #update}, 0..255; 0 before the first. */
    public int value() {
        return value;
    }

    /** The value in a map's units, rounded down: {@code in(10)} for a counter kept in tenths. */
    public int in(int unit) {
        if (unit < 1) throw new IllegalArgumentException("unit must be at least 1, not " + unit);
        return value / unit;
    }
}
