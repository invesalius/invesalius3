import sys
from types import ModuleType

# Marker serialization does not use image utilities, but the production module
# imports them (and their optional imaging dependencies) at import time.
sys.modules.setdefault(
    "invesalius.data.imagedata_utils", ModuleType("invesalius.data.imagedata_utils")
)

session_stub = ModuleType("invesalius.session")
sys.modules.setdefault("invesalius.session", session_stub)
pubsub_stub = ModuleType("invesalius.pubsub")
pubsub_stub.pub = type("Publisher", (), {"sendMessage": staticmethod(lambda *args, **kwargs: None)})
sys.modules.setdefault("invesalius.pubsub", pubsub_stub)
for module_name, class_name in (
    ("invesalius.data.markers.grid_generator", "GridGenerator"),
    ("invesalius.data.markers.marker_transformator", "MarkerTransformator"),
):
    module_stub = ModuleType(module_name)
    setattr(
        module_stub,
        class_name,
        type(class_name, (), {"__init__": lambda self, *args, **kwargs: None}),
    )
    sys.modules.setdefault(module_name, module_stub)

from invesalius.data.markers.marker import Marker
from invesalius.navigation.markers import MarkersControl


def make_control(monkeypatch, markers):
    MarkersControl.instance = None
    control = MarkersControl(navigation=None)
    for marker_id, marker in enumerate(markers):
        marker.marker_id = marker_id
    control.list = markers
    control._delete_undo_stack = []
    monkeypatch.setattr(control, "SaveState", lambda: None)
    return control


def test_undo_single_delete(monkeypatch):
    control = make_control(monkeypatch, [Marker(label="one"), Marker(label="two")])

    control.DeleteMarker(0)

    assert [marker.label for marker in control.list] == ["two"]
    assert control.UndoDelete() is True
    assert [marker.label for marker in control.list] == ["two", "one"]


def test_undo_delete_multiple(monkeypatch):
    control = make_control(
        monkeypatch,
        [Marker(label="one"), Marker(label="two"), Marker(label="three")],
    )

    control.DeleteMultiple([0, 2])

    assert [marker.label for marker in control.list] == ["two"]
    assert control.UndoDelete() is True
    assert [marker.label for marker in control.list] == ["two", "one", "three"]


def test_undo_clear(monkeypatch):
    control = make_control(monkeypatch, [Marker(label="one"), Marker(label="two")])

    control.Clear()

    assert control.list == []
    assert control.UndoDelete() is True
    assert [marker.label for marker in control.list] == ["one", "two"]


def test_undo_delete_empty_stack(monkeypatch):
    control = make_control(monkeypatch, [])

    assert control.UndoDelete() is False


def test_undo_deleted_target_preserves_current_target(monkeypatch):
    control = make_control(
        monkeypatch,
        [Marker(label="A", is_target=True), Marker(label="B")],
    )
    control.navigation = type("Navigation", (), {"UnsetTarget": lambda self: None})()

    control.DeleteMarker(0)
    control.list[0].is_target = True

    assert control.UndoDelete() is True

    marker_a = next(marker for marker in control.list if marker.label == "A")
    marker_b = next(marker for marker in control.list if marker.label == "B")
    assert marker_a.label == "A"
    assert marker_a.is_target is False
    assert marker_b.label == "B"
    assert marker_b.is_target is True
    assert sum(marker.is_target for marker in control.list) == 1
