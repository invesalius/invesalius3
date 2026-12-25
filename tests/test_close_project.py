import numpy as np

from invesalius.data.mask import Mask
from invesalius.data.slice_ import Slice
from invesalius.pubsub import pub as Publisher


def test_close_project_disables_undo_redo_and_goto_coord() -> None:
    """Regression test for issues #1638 and #1616: closing a project must
    disable Undo/Redo and "Go to scanner coord" so using them afterwards
    can't crash with current_mask being None."""
    slc = Slice()

    mask = Mask()
    orig = np.zeros((10, 10, 10), dtype=np.uint8)
    edited = orig.copy()
    edited[2:5, 2:5, 2:5] = 255
    mask.history.new_node(0, "VOLUME", edited, orig, clean=False)
    assert mask.history.index == 0

    slc.current_mask = mask

    received: list[tuple[str, bool]] = []

    def on_undo(value):
        received.append(("undo", value))

    def on_redo(value):
        received.append(("redo", value))

    def on_goto_coord(status):
        received.append(("goto_coord", status))

    Publisher.subscribe(on_undo, "Enable undo")
    Publisher.subscribe(on_redo, "Enable redo")
    Publisher.subscribe(on_goto_coord, "Enable Go-to-Coord")
    try:
        slc.CloseProject()
    finally:
        Publisher.unsubscribe(on_undo, "Enable undo")
        Publisher.unsubscribe(on_redo, "Enable redo")
        Publisher.unsubscribe(on_goto_coord, "Enable Go-to-Coord")

    assert slc.current_mask is None
    assert ("undo", False) in received
    assert ("redo", False) in received
    assert ("goto_coord", False) in received


def test_undo_redo_edition_noop_without_current_mask() -> None:
    """Defence in depth: "Undo edition"/"Redo edition" firing with no current
    mask (e.g. a stray keyboard shortcut racing with project close) must not
    crash with AttributeError."""
    slc = Slice()
    slc.current_mask = None

    Publisher.sendMessage("Undo edition")
    Publisher.sendMessage("Redo edition")
