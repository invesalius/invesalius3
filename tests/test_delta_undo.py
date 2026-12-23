import os

import numpy as np
import pytest

from invesalius.data.mask import DeltaHistoryNode, EditionHistory


@pytest.fixture
def history_buttons(monkeypatch):
    states = {}

    def send_message(topic, **kwargs):
        if topic in ("Enable undo", "Enable redo"):
            states[topic] = kwargs["value"]

    monkeypatch.setattr("invesalius.data.mask.Publisher.sendMessage", send_message)
    return states


@pytest.mark.parametrize(
    "edit_count,undo_count,expected_undo,expected_redo",
    [
        (0, 0, False, False),
        (1, 0, True, False),
        (1, 1, False, True),
        (2, 0, True, False),
        (2, 1, True, True),
        (2, 2, False, True),
    ],
)
def test_volume_history_buttons_after_visibility_change(
    history_buttons, edit_count, undo_count, expected_undo, expected_redo
):
    history = EditionHistory()
    matrix = np.zeros((2, 2, 2), dtype=np.uint8)
    for i in range(edit_count):
        previous = matrix.copy()
        matrix[i, 0, 0] = 255
        history.new_node(0, "VOLUME", matrix, previous, tool_id="BRUSH")
    for _ in range(undo_count):
        history.undo(matrix)

    history._config_undo_redo(False)
    assert history_buttons == {"Enable undo": False, "Enable redo": False}

    history._config_undo_redo(True)
    assert history_buttons == {"Enable undo": expected_undo, "Enable redo": expected_redo}

    # A restored Undo button must correspond to an edit that can be undone/redone.
    if expected_undo:
        edited = matrix.copy()
        history.undo(matrix)
        assert not np.array_equal(matrix, edited)
        history.redo(matrix)
        np.testing.assert_array_equal(matrix, edited)
        history._config_undo_redo(True)
        assert history_buttons == {"Enable undo": expected_undo, "Enable redo": expected_redo}


@pytest.mark.parametrize("undo_edit", [False, True])
def test_slice_history_buttons_preserve_initial_snapshot(history_buttons, undo_edit):
    history = EditionHistory()
    matrix = np.zeros((3, 3, 3), dtype=np.uint8)
    previous = matrix[1, 1:, 1:].copy()
    matrix[1, 1, 1] = 255
    history.new_node(0, "AXIAL", matrix[1, 1:, 1:].copy(), previous)
    if undo_edit:
        history.undo(matrix)

    history._config_undo_redo(False)
    assert history_buttons == {"Enable undo": False, "Enable redo": False}
    history._config_undo_redo(True)
    assert history_buttons == {"Enable undo": not undo_edit, "Enable redo": undo_edit}


def test_delta_history_node_sparse():
    # Create mock 3D matrix (e.g. 50x50x50)
    p_matrix = np.zeros((50, 50, 50), dtype=np.uint8)
    p_matrix[10:20, 10:20, 10:20] = 255

    # New matrix with a stroke applied (modifying 5x5x5 voxels)
    new_matrix = p_matrix.copy()
    new_matrix[12:17, 12:17, 12:17] = 0

    # Instantiate DeltaHistoryNode
    node = DeltaHistoryNode(0, "VOLUME", p_matrix, new_matrix)

    # Verify only modified voxels are stored
    num_changed = 5 * 5 * 5
    assert len(node.indices[0]) == num_changed
    assert len(node.old_values) == num_changed
    assert len(node.new_values) == num_changed

    # Test undo application on new_matrix
    test_matrix = new_matrix.copy()
    node.apply_undo(test_matrix)
    assert np.array_equal(test_matrix, p_matrix)

    # Test redo application on p_matrix
    node.apply_redo(test_matrix)
    assert np.array_equal(test_matrix, new_matrix)


def test_delta_history_node_serialization():
    p_matrix = np.zeros((30, 30, 30), dtype=np.uint8)
    new_matrix = p_matrix.copy()
    new_matrix[5:10, 5:10, 5:10] = 255

    node = DeltaHistoryNode(0, "VOLUME", p_matrix, new_matrix)

    # Serialize to disk
    node.serialize_to_disk()
    assert node.filename is not None
    assert os.path.exists(node.filename)
    assert node.indices is None  # Arrays cleared from RAM

    # Test in-memory restoration and undo/redo
    test_matrix = p_matrix.copy()
    node.apply_redo(test_matrix)
    assert np.array_equal(test_matrix, new_matrix)


def test_edition_history_volume_deltas():
    history = EditionHistory(size=10)
    matrix = np.zeros((40, 40, 40), dtype=np.uint8)

    # State 0 -> State 1
    orig_1 = matrix.copy()
    matrix[10:15, 10:15, 10:15] = 255
    history.new_node(0, "VOLUME", matrix.copy(), orig_1, clean=False)

    # State 1 -> State 2
    orig_2 = matrix.copy()
    matrix[12:18, 12:18, 12:18] = 0
    history.new_node(0, "VOLUME", matrix.copy(), orig_2, clean=False)

    assert len(history.history) == 2
    assert history.index == 1

    # Undo Stroke 2 -> should return to State 1
    history.undo(matrix)
    assert np.array_equal(matrix, orig_2)
    assert history.index == 0

    # Undo Stroke 1 -> should return to State 0
    history.undo(matrix)
    assert np.array_equal(matrix, orig_1)
    assert history.index == -1

    # Redo Stroke 1 -> should return to State 1
    history.redo(matrix)
    assert np.array_equal(matrix, orig_2)
    assert history.index == 0


def test_edition_history_jump_to():
    history = EditionHistory(size=10)
    matrix = np.zeros((30, 30, 30), dtype=np.uint8)

    # Initial state (State -1)
    state_init = matrix.copy()

    # Stroke 1: State -1 -> State 0
    matrix[5:10, 5:10, 5:10] = 255
    state_0 = matrix.copy()
    history.new_node(0, "VOLUME", state_0, state_init, clean=False, tool_id="BRUSH")

    # Stroke 2: State 0 -> State 1
    matrix[15:20, 15:20, 15:20] = 255
    state_1 = matrix.copy()
    history.new_node(0, "VOLUME", state_1, state_0, clean=False, tool_id="POLYGON")

    assert history.index == 1

    # Jump directly back to Initial State (index -1)
    history.jump_to(-1, matrix)
    assert history.index == -1
    assert np.array_equal(matrix, state_init)

    # Jump forward directly to State 1 (index 1)
    history.jump_to(1, matrix)
    assert history.index == 1
    assert np.array_equal(matrix, state_1)
