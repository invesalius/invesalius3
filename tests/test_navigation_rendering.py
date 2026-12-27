import queue
import threading
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from invesalius.data import viewer_slice
from invesalius.navigation import navigation


@pytest.mark.parametrize("duration", [0.01, 0.05])
@pytest.mark.parametrize("slice_render", [False, True])
def test_dispatch_limits_slice_updates_and_yields_after_slow_frames(
    monkeypatch, duration, slice_render
):
    state = SimpleNamespace(view_tracts=False, peel_loaded=False, _dispatch_pending=True)
    state.event = threading.Event()
    send = Mock()
    monkeypatch.setattr(navigation.Publisher, "sendMessage", send)
    monkeypatch.setattr(navigation.time, "monotonic", Mock(side_effect=[1.0, 1.0 + duration]))
    navigation.UpdateNavigationScene._dispatch_updates(
        state,
        update_pose=True,
        render=True,
        slice_render=slice_render,
        coord=[1, 2, 3],
        probe_visible=True,
        head_visible=True,
        probe_coord=[1, 2, 3],
        probe_m_img=None,
        coil_visible=False,
        main_coil="coil",
        coords={},
        m_imgs={},
        tracts_payload=None,
        trigger_on=False,
        enorm_data=None,
    )
    assert (
        call("Update slices position", position=[1, 2, 3]) in send.call_args_list
    ) == slice_render
    assert (call("Update slice viewer") in send.call_args_list) == slice_render
    assert not state._dispatch_pending
    expected_ready = 1.0 + duration + (1 / 120 if duration >= 1 / 30 else 0)
    assert state._dispatch_ready_at == pytest.approx(expected_ready)


@pytest.mark.parametrize("pending, ready_at", [(True, 0), (False, 2), (False, 0)])
def test_run_only_consumes_efield_and_advances_cadence_when_dispatching(
    monkeypatch, pending, ready_at
):
    monkeypatch.setattr(
        navigation,
        "Navigation",
        lambda: SimpleNamespace(main_coil="coil", track_coil=True, e_field_loaded=True),
    )
    event = threading.Event()
    queues = [queue.Queue() for _ in range(5)]
    queues[0].put(
        (
            {"probe": [0, 0, 0], "coil": [1, 2, 3]},
            [True, True, True],
            {"probe": None, "coil": None},
        )
    )
    queues[3].put("field")
    worker = navigation.UpdateNavigationScene(queues, [False] * 5, event, 0, None)
    worker._dispatch_pending = pending
    worker._dispatch_ready_at = ready_at
    monkeypatch.setattr(navigation, "sleep", lambda _: event.set())
    monkeypatch.setattr(navigation.time, "monotonic", lambda: 1.0)
    dispatch = Mock()
    monkeypatch.setattr(navigation.wx, "CallAfter", dispatch)

    worker.run()

    dispatched = not pending and ready_at <= 1.0
    assert dispatch.call_count == int(dispatched)
    assert queues[3].qsize() == int(not dispatched)
    assert worker._last_slice_render == (1.0 if dispatched else 0.0)
    assert queues[0].unfinished_tasks == 0


@pytest.mark.parametrize("nav_status", [False, True])
def test_scroll_updates_are_synchronous_during_navigation(monkeypatch, nav_status):
    state = SimpleNamespace(nav_status=nav_status, orientation="AXIAL")
    send, defer = Mock(), Mock()
    monkeypatch.setattr(viewer_slice.Publisher, "sendMessage", send)
    monkeypatch.setattr(viewer_slice.wx, "CallAfter", defer)
    viewer_slice.Viewer.ScrollSlice(state, [1, 2, 3])
    if nav_status:
        assert send.call_args_list == [
            call(("Set scroll position", "SAGITAL"), index=1),
            call(("Set scroll position", "CORONAL"), index=2),
        ]
        defer.assert_not_called()
    else:
        assert defer.call_args_list == [
            call(send, ("Set scroll position", "SAGITAL"), index=1),
            call(send, ("Set scroll position", "CORONAL"), index=2),
        ]
        send.assert_not_called()
