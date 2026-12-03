"""A live refresh must re-wire the board.

pulse.js swaps #projects-body with a plain replaceWith() when the fingerprint
moves. htmx only fires htmx:afterSettle for swaps it performed itself, and
projects.js (SortableJS) re-initialises on exactly that event -- so after the
first live refresh every card on the board was undraggable until the next real
htmx request. Seen in the browser on 2026-09-04: wired on load, unwired after
the 10s pulse. The fix dispatches the event after the swap, the way notes.js's
swapWall already did.
"""

from pathlib import Path

PULSE = Path(__file__).resolve().parents[1] / "app" / "static" / "pulse.js"


def test_the_pulse_swap_announces_itself_to_htmx_listeners():
    src = PULSE.read_text(encoding="utf-8")
    swap = src.index("live.replaceWith(fresh)")
    assert 'dispatchEvent(new CustomEvent("htmx:afterSettle"' in src[swap:], (
        "pulse.js replaces the body without firing htmx:afterSettle -- "
        "projects.js's Sortable wiring depends on it"
    )
