"""Exercise the Refine dialog with its VTK pipeline and headless controls."""

from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest
from scipy.spatial.distance import pdist
from vtkmodules.util.numpy_support import vtk_to_numpy
from vtkmodules.vtkFiltersSources import vtkSphereSource
from vtkmodules.vtkRenderingCore import vtkRenderer

from invesalius.gui import dialogs


@pytest.fixture
def dialog(monkeypatch):
    cls = dialogs.ICPCorregistrationDialog
    d = SimpleNamespace()
    for name, method in vars(cls).items():
        if callable(method) and not name.startswith("__"):
            setattr(d, name, method.__get__(d))
    for name in (
        "timer",
        "cont_point",
        "create_point",
        "btn_apply_icp",
        "btn_check",
        "fit_summary",
        "collect_points",
        "coverage_bar",
        "coverage_label",
        "btn_reset",
        "Layout",
        "btn_ok",
        "hint",
        "guided",
        "vertex_button",
        "combo_surface_name",
        "interactor",
        "progress",
        "GetCurrentCoord",
        "IsShown",
    ):
        setattr(d, name, Mock())
    d.guided.GetValue.side_effect = lambda: d.guided.SetValue.call_args.args[0]
    d.hint_width = 232
    d.summary_width = 600
    d.rows = [(Mock(), Mock()) for _ in range(7)]
    d.region_names = list("ABCDEFG")
    d.guidance_requested = True
    d.region_ids = []
    d.actors_transformed_points = []
    d.icp_mode = 2
    d.ren = vtkRenderer()
    d.r_stylus = None
    d.probe_actor = dialogs.ProbeVisualizer.create_actor()
    d._surface_locators = {}
    d.landmarks = np.array([[-80.0, 0.0, 0.0], [80.0, 0.0, 0.0], [0.0, -90.0, 0.0]])
    sphere = vtkSphereSource()
    sphere.SetRadius(80)
    sphere.SetThetaResolution(60)
    sphere.SetPhiResolution(50)
    sphere.Update()
    d.raw = sphere.GetOutput()
    d.proj = SimpleNamespace(surface_dict={0: SimpleNamespace(polydata=d.raw)})
    d.combo_surface_name.GetSelection.return_value = 0
    d.filtered = d.raw.NewInstance()
    d.filtered.DeepCopy(d.raw)
    d.filter = Mock(return_value=d.filtered)
    monkeypatch.setattr(dialogs.pu, "RemoveNonVisibleFaces", d.filter)
    monkeypatch.setattr(dialogs, "scanner_affine", lambda: np.diag([1.0, -1.0, 1.0, 1.0]))
    monkeypatch.setattr(dialogs.wx, "CallAfter", lambda fn, *args: fn(*args))
    monkeypatch.setattr(dialogs.wx, "MessageBox", Mock())
    return d


@pytest.mark.parametrize("radius", [45, 80])
def test_suggested_rings_fit_each_region_without_overlap(dialog, radius):
    d = dialog
    d.landmarks *= radius / 80
    vtk_to_numpy(d.filtered.GetPoints().GetData())[:] *= radius / 80
    d.filtered.GetPoints().Modified()
    d._select_surface(0)
    labels, centers, _ = zip(*d.overlay.targets)
    counts = np.bincount(labels, minlength=dialogs.sampling.OTHER)
    if radius == 80:
        np.testing.assert_array_equal(counts, dialogs.sampling.GOALS)
    else:
        assert np.any(counts < dialogs.sampling.GOALS)
        assert np.all(counts <= dialogs.sampling.GOALS)
    assert d.obj_actor.GetMapper().GetScalarVisibility()
    outer_radius = 0
    for label, center, ring in d.overlay.targets:
        assert d.ren.HasViewProp(ring) and ring.GetVisibility()
        ring.GetMapper().Update()
        points = vtk_to_numpy(ring.GetMapper().GetInput().GetPoints().GetData())
        assert np.all(d.overlay.regions.classify(points) == label)
        outer_radius = max(outer_radius, np.linalg.norm(points - center, axis=1).max())
    assert pdist(centers).min() > 2 * outer_radius


def test_suggested_rings_follow_samples_inliers_reset_and_freehand(dialog):
    d = dialog
    d._select_surface(0)
    region, center, ring = d.overlay.targets[0]
    d.GetCurrentCoord.return_value = center * 1.1
    d.CreatePoint()
    assert d.region_ids == [region] and not ring.GetVisibility()
    assert all(other.GetVisibility() for _, _, other in d.overlay.targets[1:])
    d._update_regions(np.array([False]))
    assert ring.GetVisibility()
    d._invalidate_fit()
    assert not ring.GetVisibility()
    d.OnResetPoints(None)
    assert d.ren.HasViewProp(ring) and ring.GetVisibility()
    d.guided.SetValue(False)
    d._toggle_guidance(None)
    assert not any(actor.GetVisibility() for _, _, actor in d.overlay.targets)
    d.guided.SetValue(True)
    d._toggle_guidance(None)
    assert ring.GetVisibility()
    d._prepare_regions([0, 0, 80])
    assert not d.ren.HasViewProp(ring)


def test_guidance_uses_prepared_mesh_and_resets_on_reselect(dialog):
    d = dialog
    d._select_surface(0)
    assert d.overlay.mesh.GetPoints() is d.filtered.GetPoints()
    assert d.surface is d.filtered and d.locator.GetDataSet() is d.filtered
    assert d.overlay.available.all()
    for p in ([0, 0, -80], [0, 0, 80], [1, 0, 80], [-80, 0, 0], [80, 0, 0]):
        d.GetCurrentCoord.return_value = np.array(p, dtype=float)
        d.CreatePoint()
    assert d.region_ids == [6, 1, 2]
    assert len(d.point_coord) == 3
    d.rows[6][1].SetLabel.assert_called_with("1 / 6")
    d.coverage_bar.SetValue.assert_called_with(6)
    d.collect_points.SetLabel.assert_called_with("Points collected: 3")
    d._update_regions(np.array([False, True, True]))
    d.coverage_bar.SetValue.assert_called_with(4)
    assert "Inlier coverage" in d.coverage_label.SetLabel.call_args.args[0]
    d.rows[6][1].SetLabel.assert_called_with("0 / 6")
    d._invalidate_fit()
    d.rows[6][1].SetLabel.assert_called_with("1 / 6")
    d._select_surface(0)
    assert not d.point_coord and not d.region_ids
    d.filter.assert_called_once()
    d.rows[6][1].SetLabel.assert_called_with("0 / 6")
    d.coverage_bar.SetValue.assert_called_with(0)
    d.collect_points.SetLabel.assert_called_with("Points collected: 0")
    d.btn_reset.Enable.assert_called_with(False)


def test_tracking_warning_and_spacing_hint_preserve_coverage(dialog):
    d = dialog
    d._select_surface(0)
    d.GetCurrentCoord.return_value = None
    d.CreatePoint()
    d.hint.SetLabel.assert_called_with("Probe or head not visible.")
    assert not d.point_coord
    d.GetCurrentCoord.return_value = np.array([0.0, 0.0, 80.0])
    d.CreatePoint()
    d.hint.SetLabel.assert_called_with("Next: A")
    d.btn_reset.Enable.assert_called_with(True)
    d.CreatePoint()
    assert "Move at least 3 mm." in d.hint.SetLabel.call_args.args[0]
    d.coverage_bar.SetValue.assert_called_with(2)
    assert len(d.point_coord) == 1


def test_freehand_and_crown_without_orientation(dialog, monkeypatch):
    d = dialog
    monkeypatch.setattr(dialogs, "scanner_affine", lambda: None)
    d._select_surface(0)
    assert d.overlay is None and not d.guided.GetValue()
    d.GetCurrentCoord.return_value = np.array([0.0, 0.0, 80.0])
    d.CreatePoint()
    d.CreatePoint()
    d._set_vertex(None)
    assert len(d.point_coord) == 1 and d.overlay is None
    d.OnResetPoints(None)
    d._set_vertex(None)
    assert not d.point_coord and d.overlay is not None and d.guided.GetValue()
    d.guided.SetValue(False)
    d._toggle_guidance(None)
    assert not d.obj_actor.GetMapper().GetScalarVisibility()
    d.coverage_bar.Disable.assert_called()
    d.coverage_bar.SetValue.assert_called_with(0)
    d.hint.SetLabel.assert_called_with("Freehand mode.")
    d.GetCurrentCoord.return_value = np.array([0.0, 0.0, -80.0])
    d.CreatePoint()
    assert len(d.point_coord) == 1 and not d.region_ids


def test_reversed_ears_do_not_produce_an_inverted_map(dialog):
    d = dialog
    d.landmarks = d.landmarks[[1, 0, 2]]
    d._select_surface(0)
    assert d.overlay is None and not d.guided.GetValue()
    d.vertex_button.Enable.assert_not_called()


def test_master_icp_and_check_point_do_not_add_samples(dialog):
    d = dialog
    d._select_surface(0)
    cloud = vtk_to_numpy(d.surface.GetPoints().GetData())[2:].reshape(60, 48, 3)
    for p in cloud[::6, 6:22:5].reshape(-1, 3):
        d.GetCurrentCoord.return_value = p + [1.0, -2.0, 2.0]
        d.CreatePoint()
    n = len(d.point_coord)
    assert n == len(d.region_ids) and n > 20
    d.OnICP(None)
    assert d.m_icp is not None and d.final_error < d.prev_error
    d.fit_summary.Show.assert_called_once()
    d.progress.Show.assert_called_with(False)
    d.GetCurrentCoord.return_value = cloud[7, 5]
    d.OnCheckPoint(None)
    d.GetCurrentCoord.return_value = cloud[11, 12]
    d.OnCheckPoint(None)
    assert len(d.check_distances) == 2
    assert "Mean over 2 checks" in dialogs.wx.MessageBox.call_args.args[0]
    assert len(d.region_ids) == len(d.point_coord) == n
    d.OnResetPoints(None)
    d.fit_summary.Hide.assert_called()
    assert not d.check_distances
    assert not d.region_ids and d.m_icp is None
    assert d.obj_actor.GetMapper().GetScalarVisibility()


def test_live_probe_follows_tip_without_collecting_points(dialog):
    d = dialog
    d._select_surface(0)
    d.IsShownOnScreen = Mock(return_value=True)
    d.tracker = Mock()
    d.m_change = np.eye(4)
    d.ref_mode_id = 0
    read = d.tracker.TrackerCoordinates.GetCoordinates
    raw = np.array([[10.0, 80.0, 5.0, 0.0, 0.0, 0.0]])
    read.return_value = raw, [True]
    d._update_probe(None)
    assert d.probe_actor.GetVisibility()
    tip = d.probe_actor.GetUserMatrix().MultiplyPoint((0, 0, 0, 1))[:3]
    np.testing.assert_allclose(tip, [10, -80, -5])
    np.testing.assert_allclose(d.ren.GetActiveCamera().GetFocalPoint(), tip)
    read.return_value = raw, [False]
    d._update_probe(None)
    assert not d.probe_actor.GetVisibility()
    assert not d.point_coord and not d.region_ids


def test_tracker_requires_reference_only_in_dynamic_mode(dialog):
    d = dialog
    d.tracker = Mock()
    d.m_change = np.eye(4)
    read = d.tracker.TrackerCoordinates.GetCoordinates
    get_coord = dialogs.ICPCorregistrationDialog.GetCurrentCoord
    read.return_value = np.zeros((1, 6)), [True]
    d.ref_mode_id = 0
    assert np.isfinite(get_coord(d)).all()
    d.ref_mode_id = 1
    assert get_coord(d) is None
    read.return_value = np.zeros((2, 6)), [True, False]
    assert get_coord(d) is None
    read.return_value = np.full((2, 6), np.nan), [True, True]
    assert get_coord(d) is None


def test_excluded_point_is_orange_and_removed_on_reset(dialog):
    d = dialog
    d._select_surface(0)
    d.point_coord = list(np.eye(3) * 80) + list(-np.eye(3) * 80) + [[90, 0, 0]]
    d._fit = Mock(return_value=np.eye(4))
    d._distance = lambda point: abs(np.linalg.norm(point) - 80)
    d.OnICP(None)
    assert len(d._fit.call_args.args[0]) == 6
    assert d.actors_transformed_points[-1].GetProperty().GetColor() == (1, 0.5, 0)
    d.OnResetPoints(None)
    assert not d.actors_transformed_points


@pytest.mark.skipif(not dialogs.wx.App.IsDisplayAvailable(), reason="Needs a desktop display")
def test_refine_native_layout(monkeypatch):
    """Exercise native controls and sizers without needing an OpenGL context or tracker."""
    import wx

    import invesalius.project as prj

    class Viewport(wx.Panel):
        def GetRenderWindow(self):
            return Mock()

    app = wx.GetApp() or wx.App(False)
    project = Mock()
    project.surface_dict = {0: SimpleNamespace(name="Scalp " * 80)}
    project.GetScalpSurface.return_value = None
    monkeypatch.setattr(prj, "Project", lambda: project)
    monkeypatch.setattr(dialogs, "wxVTKRenderWindowInteractor", Viewport)
    monkeypatch.setattr(dialogs.ICPCorregistrationDialog, "_select_surface", Mock())
    nav = Mock(all_fiducials=np.zeros((6, 3)))
    with dialogs.ICPCorregistrationDialog(nav, Mock()) as window:
        assert app is wx.GetApp()
        assert window.mode_choice.GetSelection() == 2
        assert window.combo_surface_name.GetSelection() == 0
        assert window.GetMinSize().width < window.FromDIP(1200)
        for size in (window.GetMinSize(), window.FromDIP(wx.Size(1024, 720))):
            window.SetSize(size)
            window.Layout()
            mode = window.mode_choice
            assert mode.GetSize().width >= mode.GetBestSize().width
            assert mode.GetPosition().x == window.guided.GetParent().GetPosition().x
            assert not window.interactor.GetRect().Intersects(window.guided.GetParent().GetRect())
            assert window.GetClientRect().Contains(window.btn_ok.GetRect())
            assert not window.btn_reset.GetRect().Intersects(window.collect_points.GetRect())
