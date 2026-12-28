import pytest

from invesalius.reader.bitmap_reader import BitmapFiles


def sorted_names(names):
    bmp_files = BitmapFiles()
    for name in names:
        bmp_files.Add([b"", "", "png", 1, 1, "1 x 1", name, 0])
    return [item[6] for item in bmp_files.GetValues()]


def test_names_are_sorted_by_number():
    names = ["slice_10.png", "slice_2.png", "slice_1.png"]
    assert sorted_names(names) == ["slice_1.png", "slice_2.png", "slice_10.png"]


@pytest.mark.parametrize(
    "names",
    [
        ["cover.png", "slice_2.png", "slice_1.png"],
        ["slice_2.png", "cover.png", "slice_1.png"],
        ["slice_2.png", "slice_1.png", "cover.png"],
    ],
)
def test_name_without_number_goes_last(names):
    # used to raise TypeError
    assert sorted_names(names) == ["slice_1.png", "slice_2.png", "cover.png"]


def test_names_without_numbers_are_sorted_alphabetically():
    assert sorted_names(["b.png", "c.png", "a.png"]) == ["a.png", "b.png", "c.png"]
