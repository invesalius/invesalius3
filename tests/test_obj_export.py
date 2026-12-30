"""Tests for the surface formats exported by the volume viewer (OBJ and RIB)."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from vtkmodules.vtkFiltersSources import vtkSphereSource
from vtkmodules.vtkRenderingCore import (
    vtkActor,
    vtkPolyDataMapper,
    vtkRenderer,
    vtkRenderWindow,
)

import invesalius.constants as const
from invesalius.data import viewer_volume


@pytest.fixture
def viewer(monkeypatch):
    """Stand-in for the volume viewer, showing a sphere and opening no dialogs."""
    progress = Mock()
    progress.Update.return_value = (True, False)
    monkeypatch.setattr(viewer_volume.wx, "ProgressDialog", Mock(return_value=progress))
    monkeypatch.setattr(viewer_volume.wx, "MessageBox", Mock())
    monkeypatch.setattr(viewer_volume.wx, "MilliSleep", Mock())
    monkeypatch.setattr(viewer_volume.wx, "Yield", Mock())

    sphere = vtkSphereSource()
    mapper = vtkPolyDataMapper()
    mapper.SetInputConnection(sphere.GetOutputPort())
    actor = vtkActor()
    actor.SetMapper(mapper)
    renderer = vtkRenderer()
    renderer.AddActor(actor)
    window = vtkRenderWindow()
    window.SetOffScreenRendering(1)
    window.AddRenderer(renderer)

    return SimpleNamespace(
        interactor=SimpleNamespace(GetRenderWindow=lambda: window),
        ChangeRenderOrderToExportFile=Mock(),
        RestoreRenderOrderAfterExportFile=Mock(),
    )


@pytest.mark.parametrize("folder", ["exports", "Dr.Smith"])
@pytest.mark.parametrize("name", ["skull", "skull.v2"])
@pytest.mark.parametrize(
    "filetype, extensions",
    [(const.FILETYPE_OBJ, [".obj", ".mtl"]), (const.FILETYPE_RIB, [".rib"])],
)
def test_export_keeps_dots_in_path(
    viewer, monkeypatch, tmp_path: Path, folder, name, filetype, extensions
) -> None:
    export_dir = tmp_path / folder
    export_dir.mkdir()
    # A wrong path can be relative, so run from an empty folder to notice stray files.
    working_dir = tmp_path / "working_dir"
    working_dir.mkdir()
    monkeypatch.chdir(working_dir)

    filename = export_dir / f"{name}{extensions[0]}"
    viewer_volume.Viewer._export_surface(viewer, str(filename), filetype)

    exported = {path.name for path in export_dir.iterdir()}
    assert exported == {f"{name}{extension}" for extension in extensions}
    assert filename.stat().st_size > 0
    assert list(working_dir.iterdir()) == []
