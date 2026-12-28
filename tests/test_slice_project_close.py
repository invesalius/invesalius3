from types import SimpleNamespace
from unittest.mock import patch

from invesalius.data.slice_ import Slice


def test_close_project_disables_undo_redo():
    slc = SimpleNamespace(current_mask=object())

    with patch("invesalius.data.slice_.Publisher.sendMessage") as send_message:
        Slice.CloseProject(slc)

    assert slc.current_mask is None

    send_message.assert_any_call("Enable undo", value=False)
    send_message.assert_any_call("Enable redo", value=False)


def test_undo_without_current_mask():
    slc = SimpleNamespace(current_mask=None)

    assert Slice._Slice__undo_edition(slc) is None


def test_redo_without_current_mask():
    slc = SimpleNamespace(current_mask=None)

    assert Slice._Slice__redo_edition(slc) is None