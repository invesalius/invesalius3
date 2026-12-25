from types import SimpleNamespace

from invesalius.utils import new_name_by_pattern, next_copy_name


def test_next_copy_name_first_copy():
    assert next_copy_name("Mask 1", ["Mask 1"]) == "Mask 1 copy"


def test_next_copy_name_numbered_copies():
    names = ["Mask 1", "Mask 1 copy"]
    assert next_copy_name("Mask 1 copy", names) == "Mask 1 copy#1"

    names.append("Mask 1 copy#1")
    assert next_copy_name("Mask 1 copy#1", names) == "Mask 1 copy#2"


def test_next_copy_name_non_numeric_suffix():
    # Used to raise NameError because the suffix was passed to eval().
    name = "Skull copy#final"
    assert next_copy_name(name, [name]) == "Skull copy#final copy"


def test_next_copy_name_does_not_evaluate_name(tmp_path):
    # Names come from untrusted .inv3 project files and must never be executed.
    marker = tmp_path / "marker"
    name = f"Mask 1 copy#1 and __import__('pathlib').Path({str(marker)!r}).write_text('x')"

    new_name = next_copy_name(name, [name])

    assert not marker.exists()
    assert new_name == f"{name} copy"


def _mock_project(mocker, mask_names=(), surface_names=()):
    project = SimpleNamespace(
        mask_dict={i: SimpleNamespace(name=n) for i, n in enumerate(mask_names)},
        surface_dict={i: SimpleNamespace(name=n) for i, n in enumerate(surface_names)},
    )
    mocker.patch("invesalius.project.Project", return_value=project)


def test_new_name_by_pattern_first_name(mocker):
    _mock_project(mocker)
    assert new_name_by_pattern("whole_brain") == "whole_brain_1"


def test_new_name_by_pattern_next_number(mocker):
    _mock_project(mocker, mask_names=["whole_brain_1", "whole_brain_2"])
    assert new_name_by_pattern("whole_brain") == "whole_brain_3"


def test_new_name_by_pattern_after_deleting_a_mask(mocker):
    # whole_brain_1 was deleted; counting the remaining names gave whole_brain_2 again.
    _mock_project(mocker, mask_names=["whole_brain_2"])
    assert new_name_by_pattern("whole_brain") == "whole_brain_3"


def test_new_name_by_pattern_checks_surface_names(mocker):
    # Used for surfaces too ("Remove non-visible faces"), but only mask names were checked.
    _mock_project(mocker, surface_names=["Skin", "Skin_removed_nonvisible_1"])
    assert new_name_by_pattern("Skin_removed_nonvisible") == "Skin_removed_nonvisible_2"


def test_new_name_by_pattern_ignores_longer_patterns(mocker):
    _mock_project(mocker, mask_names=["totalseg_liver_vessels_1", "totalseg_liver_x"])
    assert new_name_by_pattern("totalseg_liver") == "totalseg_liver_1"


def test_new_name_by_pattern_special_characters(mocker):
    _mock_project(mocker, mask_names=["Skin (1)+_1", "Skin (1)_7"])
    assert new_name_by_pattern("Skin (1)+") == "Skin (1)+_2"
