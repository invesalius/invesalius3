from types import SimpleNamespace
from unittest.mock import Mock, call


class _FakeButton:
    def __init__(self, value=False, enabled=True, colour="GREY"):
        self.value = value
        self.enabled = enabled
        self.colour = colour

    def GetValue(self):
        return self.value

    def SetValue(self, value):
        self.value = bool(value)

    def Enable(self, enabled):
        self.enabled = bool(enabled)

    def SetBackgroundColour(self, colour):
        self.colour = colour


def _load_target_mode_method():
    """Extract ViewerNavigation.SetTargetMode without requiring full VTK/wx runtime."""
    import ast
    from pathlib import Path

    source = Path("invesalius/data/viewer_navigation.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    cls = next(
        n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "NavigationView"
    )
    fn = next(n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == "SetTargetMode")
    mod = ast.Module(body=[fn], type_ignores=[])
    ns = {}
    exec(compile(mod, "viewer_navigation.py", "exec"), ns)
    return ns["SetTargetMode"]


def _load_methods(rel_path, class_name, method_names, extra_globals=None):
    import ast
    from pathlib import Path

    source = Path(rel_path).read_text(encoding="utf-8")
    tree = ast.parse(source)
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == class_name)
    funcs = [n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name in method_names]
    mod = ast.Module(body=funcs, type_ignores=[])
    ns = dict(extra_globals or {})
    exec(compile(mod, rel_path, "exec"), ns)
    return ns


def test_set_target_mode_disables_all_scenes_even_without_target_coord():
    set_target_mode = _load_target_mode_method()
    s1, s2 = object(), object()
    viewer = SimpleNamespace(
        target_coord=None,
        scene=s1,
        scenes=[s1, s2],
        EnableTargetMode=Mock(),
        DisableTargetMode=Mock(),
    )

    set_target_mode(viewer, enabled=True)
    viewer.EnableTargetMode.assert_not_called()
    viewer.DisableTargetMode.assert_not_called()

    set_target_mode(viewer, enabled=False)
    viewer.EnableTargetMode.assert_not_called()
    assert viewer.DisableTargetMode.call_args_list == [call(s1), call(s2)]


def _make_nav_panel_harness():
    publisher = SimpleNamespace(sendMessage=Mock())
    ns = _load_methods(
        "invesalius/gui/task_navigator.py",
        "ControlPanel",
        {
            "UpdateToggleButton",
            "EnableToggleButton",
            "UpdateTargetButton",
            "PressTargetModeButton",
            "OnTargetButton",
            "UnsetTarget",
            "OnTrackObjectButton",
            "EnableTrackObjectButton",
        },
        extra_globals={"Publisher": publisher},
    )

    panel = SimpleNamespace(
        GREEN_COLOR="GREEN",
        RED_COLOR="RED",
        GREY_COLOR="GREY",
        target_selected=True,
        _track_object_enabled=True,
        navigation=SimpleNamespace(track_coil=True, SetLockToTarget=Mock()),
        eeg_electrodes=SimpleNamespace(registration_active=False),
        track_object_button=_FakeButton(value=True, enabled=True, colour="GREEN"),
        target_mode_button=_FakeButton(value=True, enabled=True, colour="GREEN"),
        lock_to_target_button=_FakeButton(value=True, enabled=True, colour="GREEN"),
    )

    for name, fn in ns.items():
        if callable(fn):
            setattr(panel, name, fn.__get__(panel))

    return panel, publisher


def test_unset_target_resets_target_mode_and_lock_buttons():
    panel, publisher = _make_nav_panel_harness()

    panel.UnsetTarget(marker=object())

    assert panel.target_selected is False
    assert panel.target_mode_button.GetValue() is False
    assert panel.target_mode_button.enabled is False
    assert panel.target_mode_button.colour == "GREY"
    assert panel.lock_to_target_button.GetValue() is False
    assert panel.lock_to_target_button.enabled is False
    assert panel.lock_to_target_button.colour == "GREY"
    panel.navigation.SetLockToTarget.assert_called_once_with(False)
    assert call("Set target mode", enabled=False) in publisher.sendMessage.call_args_list


def test_turning_off_track_object_disables_target_mode_and_keeps_grey_disabled_state():
    panel, publisher = _make_nav_panel_harness()
    panel.track_object_button.SetValue(False)

    def fake_send(topic, **kwargs):
        if topic == "Track object":
            panel.navigation.track_coil = kwargs["enabled"]
            panel.UpdateTargetButton()
        elif topic == "Press target mode button":
            panel.PressTargetModeButton(kwargs["pressed"])

    publisher.sendMessage.side_effect = fake_send

    panel.OnTrackObjectButton()

    assert panel.target_mode_button.GetValue() is False
    assert panel.target_mode_button.enabled is False
    assert panel.target_mode_button.colour == "GREY"
    assert call("Track object", enabled=False) in publisher.sendMessage.call_args_list
    assert call("Press target mode button", pressed=False) in publisher.sendMessage.call_args_list
    assert call("Set target mode", enabled=False) in publisher.sendMessage.call_args_list


def test_turning_off_track_object_when_target_button_already_off_still_disables_scene():
    panel, publisher = _make_nav_panel_harness()
    panel.track_object_button.SetValue(False)
    panel.target_mode_button.SetValue(False)

    panel.OnTrackObjectButton()

    assert call("Set target mode", enabled=False) in publisher.sendMessage.call_args_list


def _make_actor(visible=True):
    actor = SimpleNamespace(_visible=bool(visible))
    actor.GetVisibility = lambda: actor._visible
    actor.SetVisibility = lambda v: setattr(actor, "_visible", bool(v))
    return actor


def test_show_coil_uses_toggled_state_for_target_coil():
    publisher = SimpleNamespace(sendMessage=Mock())
    ns = _load_methods(
        "invesalius/data/visualization/coil_visualizer.py",
        "CoilVisualizer",
        {"ShowCoil"},
        extra_globals={"Publisher": publisher},
    )
    show_coil = ns["ShowCoil"]

    vis = SimpleNamespace(
        coils={
            "coil_a": {"actor": _make_actor(True), "center_actor": _make_actor(True)},
            "coil_b": {"actor": _make_actor(True), "center_actor": _make_actor(True)},
        },
        target_model_coil_name="coil_a",
        target_coil_actor=_make_actor(True),
        last_target_coil_visibility=True,
        is_navigating=True,
    )

    # Toggle non-target coil: target_coil_actor should stay unchanged.
    show_coil(vis, state=True, coil_name="coil_b")
    assert vis.coils["coil_b"]["actor"].GetVisibility() is False
    assert vis.target_coil_actor.GetVisibility() is True
    assert vis.last_target_coil_visibility is True

    # Toggle target coil off even if stale `state=True` was passed.
    show_coil(vis, state=True, coil_name="coil_a")
    assert vis.coils["coil_a"]["actor"].GetVisibility() is False
    assert vis.target_coil_actor.GetVisibility() is False
    assert vis.last_target_coil_visibility is False
    publisher.sendMessage.assert_any_call("Press show-coil button", pressed=False)

    # Hide/show all coils updates target coil visibility directly.
    show_coil(vis, state=True, coil_name=None)
    assert vis.target_coil_actor.GetVisibility() is True
    assert vis.last_target_coil_visibility is True
