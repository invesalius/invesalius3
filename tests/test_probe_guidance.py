from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest
from vtkmodules.vtkFiltersSources import vtkSphereSource
from vtkmodules.vtkRenderingCore import vtkActor, vtkPolyDataMapper, vtkRenderer

from invesalius.data import coregistration
from invesalius.data.markers.surface_geometry import SurfaceGeometry
from invesalius.data.viewer_navigation import NavigationView
from invesalius.data.visualization import probe_guidance
from invesalius.data.visualization.probe_visualizer import ProbeVisualizer
from invesalius.navigation.eeg_electrodes import EEGElectrodeManager
from invesalius.navigation.navigation import Navigation


@pytest.fixture
def scene():
    sphere = vtkSphereSource()
    sphere.SetRadius(80)
    sphere.SetThetaResolution(60)
    sphere.SetPhiResolution(50)
    sphere.Update()
    mapper = vtkPolyDataMapper()
    mapper.SetInputData(sphere.GetOutput())
    actor = vtkActor()
    actor.SetMapper(mapper)
    renderer = vtkRenderer()
    renderer.AddActor(actor)
    renderer.ResetCamera()
    return SimpleNamespace(
        ren=renderer,
        obj_actor=actor,
        surface=sphere.GetOutput(),
        guidance=probe_guidance.ProbeGuidance(renderer),
        probe_actor=vtkActor(),
    )


@pytest.mark.parametrize("dynamic", [False, True])
def test_stylus_roll_preserves_axis_and_head_motion_cancels(dynamic):
    d = SimpleNamespace()
    d.SaveConfig = Mock()
    d.ref_mode_id = dynamic
    d.m_change = np.eye(4)
    d.m_change[:3, :3] = [[0, -1, 0], [1, 0, 0], [0, 0, 1]]
    raw = np.zeros((2, 6))
    raw[0, 3:] = [0, 0, 35]
    assert Navigation.OnRecordStylusOrientation(d, raw)
    raw[0, 3] = 90
    _, pose = coregistration.corregistrate_probe(d.m_change, d.r_stylus, raw, dynamic)
    np.testing.assert_allclose(-pose[:3, 1], [0, 0, -1], atol=1e-10)
    raw[0, 3:5] = [0, 90]
    if dynamic:
        raw[:, 3] = 60
    _, pose = coregistration.corregistrate_probe(d.m_change, d.r_stylus, raw, dynamic)
    np.testing.assert_allclose(-pose[:3, 1], [0, -1, 0], atol=1e-10)


def test_probe_fit_keeps_stylus_rigid_and_applies_translation_once():
    raw = np.array([[0.0, -70.0, 0.0, 0.0, 0.0, 0.0]])
    fit = np.eye(4)
    fit[:3, :3] = [[0, -1, 0], [1, 0, 0], [0, 0, 1.1]]
    fit[0, 3] = -10
    _, pose = coregistration.corregistrate_probe(np.eye(4), None, raw, 0, (True, fit))
    np.testing.assert_allclose(pose[:3, :3].T @ pose[:3, :3], np.eye(3), atol=1e-10)
    np.testing.assert_allclose(ProbeVisualizer.apply_pose(vtkActor(), pose), [-80, 0, 0])


def test_camera_smoothing_changes_only_camera_and_free_mode_keeps_view(scene, monkeypatch):
    d = scene
    cam = d.ren.GetActiveCamera()
    mode = probe_guidance.ProbeCameraMode
    monkeypatch.setattr(probe_guidance, "monotonic", Mock(side_effect=[1.0, 1.05, 2.0]))
    d.guidance.update([0, 85, 0], d.surface, [0, 80, 0], mode.OBLIQUE)
    assert cam.GetViewPlaneNormal()[1] == pytest.approx(0.5)
    d.guidance.update([0, 95, 0], d.surface, [0, 80, 0], mode.OBLIQUE)
    assert 85 < cam.GetFocalPoint()[1] < 95
    np.testing.assert_allclose(d.guidance.tip.GetCenter(), [0, 95, 0])
    assert "15.0 mm" in d.guidance.distance.GetInput()
    before = cam.GetPosition(), cam.GetFocalPoint(), cam.GetViewUp()
    d.guidance.update([0, 0, 90], d.surface, None, mode.FREE)
    assert before == (cam.GetPosition(), cam.GetFocalPoint(), cam.GetViewUp())
    assert not d.guidance.projection.GetVisibility()
    d.guidance.update([0, 0, 90], d.surface, [0, 0, 80], mode.FOLLOW)
    np.testing.assert_allclose(cam.GetFocalPoint(), [0, 0, 90])


def test_eeg_preview_matches_capture_and_hides_on_tracking_loss(scene, monkeypatch):
    d = scene
    geometry = SurfaceGeometry()
    scalp = geometry.PrecalculateSurfaceData(d.obj_actor)
    monkeypatch.setattr(geometry, "GetSmoothedScalpSurface", lambda create: scalp)
    eeg = SimpleNamespace(
        registration_active=True,
        surface_geometry=geometry,
        camera_mode=probe_guidance.ProbeCameraMode.FOLLOW,
    )
    probe = SimpleNamespace(
        show_probe=True, probe_actor=d.probe_actor, apply_pose=ProbeVisualizer.apply_pose
    )
    view = SimpleNamespace(
        nav_status=True, eeg_electrodes=eeg, probe_guidance=d.guidance, probe_visualizer=probe
    )
    coord = np.array([14.0, -75.0, 36.0])
    pose = np.eye(4)
    pose[:3, 3] = coord
    NavigationView.UpdateProbePose(view, pose, coord, True, True)
    capture = EEGElectrodeManager.project_to_scalp(eeg, coord, create_surface=False)
    np.testing.assert_allclose(d.guidance.ring.GetCenter(), np.array(capture.position) * [1, -1, 1])
    assert f"{capture.distance_mm:.1f} mm" in d.guidance.distance.GetInput()
    NavigationView.UpdateProbePose(view, pose, coord, True, False)
    assert not d.probe_actor.GetVisibility()
    assert not d.guidance.projection.GetVisibility() and not d.guidance.tip.GetVisibility()
