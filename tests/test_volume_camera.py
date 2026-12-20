from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest
from vtkmodules.vtkCommonDataModel import vtkImageData
from vtkmodules.vtkFiltersSources import vtkSphereSource
from vtkmodules.vtkInteractionWidgets import vtkImagePlaneWidget
from vtkmodules.vtkRenderingCore import (
    vtkActor,
    vtkPolyDataMapper,
    vtkRenderer,
    vtkRenderWindow,
    vtkVolume,
)
from vtkmodules.vtkRenderingUI import vtkGenericRenderWindowInteractor
from vtkmodules.vtkRenderingVolume import vtkFixedPointVolumeRayCastMapper

import invesalius.constants as const
from invesalius.data import styles_3d, viewer_volume
from invesalius.pubsub import pub as Publisher

HEAD_CENTER = (100.0, 100.0, 100.0)
HEAD_RADIUS = 100.0
FAR_FRONT = (5000.0, 5000.0, 5000.0)
FAR_BACK = (-5000.0, -5000.0, -5000.0)


class _ViewerHarness:
    """Bind real Viewer methods without instantiating a wx.Panel C++ wrapper."""

    _get_anatomical_bounds = viewer_volume.Viewer._get_anatomical_bounds
    _ensure_parallel_camera_clearance = viewer_volume.Viewer._ensure_parallel_camera_clearance
    ResetCamera = viewer_volume.Viewer.ResetCamera
    ResetCamClippingRange = viewer_volume.Viewer.ResetCamClippingRange
    RepositionCamera = viewer_volume.Viewer.RepositionCamera
    SetViewAngle = viewer_volume.Viewer.SetViewAngle
    AddSurface = viewer_volume.Viewer.AddSurface
    RemoveSurface = viewer_volume.Viewer.RemoveSurface
    LoadVolume = viewer_volume.Viewer.LoadVolume
    GetCameraSettings = viewer_volume.Viewer.GetCameraSettings
    IsTargetMode = viewer_volume.Viewer.IsTargetMode


class _InteractorProxy:
    def __init__(self, render_window):
        self._iren = vtkGenericRenderWindowInteractor()
        self._iren.SetRenderWindow(render_window)
        self._iren.Enable()
        self._iren.AddObserver("RenderEvent", lambda *_: None)
        self.bindings = []
        self.picker = None

    def Bind(self, evt, handler):
        self.bindings.append((evt, handler))

    def Unbind(self, evt, handler=None):
        self.bindings = [
            (e, h)
            for e, h in self.bindings
            if not ((e is evt or e == evt) and (handler is None or h == handler))
        ]

    def SetPicker(self, picker):
        self.picker = picker

    def Render(self):
        pass

    def __getattr__(self, name):
        return getattr(self._iren, name)


def _sphere_actor(center, radius):
    src = vtkSphereSource()
    src.SetCenter(*center)
    src.SetRadius(radius)
    src.SetThetaResolution(32)
    src.SetPhiResolution(32)
    src.Update()
    mapper = vtkPolyDataMapper()
    mapper.SetInputData(src.GetOutput())
    actor = vtkActor()
    actor.SetMapper(mapper)
    return actor


def _volume_and_image(origin, dims, spacing):
    img = vtkImageData()
    img.SetOrigin(*origin)
    img.SetDimensions(*dims)
    img.SetSpacing(*spacing)
    img.AllocateScalars(3, 1)
    mapper = vtkFixedPointVolumeRayCastMapper()
    mapper.SetInputData(img)
    vol = vtkVolume()
    vol.SetMapper(mapper)
    return vol, img


def _make_viewer(monkeypatch, orientation=const.AXIAL, patient_orientation=None):
    ren = vtkRenderer()
    rw = vtkRenderWindow()
    rw.SetOffScreenRendering(1)
    rw.SetSize(800, 600)
    rw.AddRenderer(ren)

    viewer = _ViewerHarness()
    viewer.ren = ren
    viewer._render_window = rw
    viewer.interactor = _InteractorProxy(rw)
    viewer.surface_geometry = SimpleNamespace(surfaces=[], map_actors={})
    viewer._surface_actors = []
    viewer.surface = None
    viewer.surface_added = False
    viewer.slice_plane = None
    viewer.view_angle = None
    viewer.nav_status = False
    viewer.target_mode = False
    viewer.raycasting_volume = False
    viewer.ruler = None
    viewer.ssao_enabled = False
    viewer.stored_camera_settings = None
    viewer.on_wl = False
    viewer.text = SimpleNamespace(SetValue=Mock(), Show=Mock(), Hide=Mock())
    viewer.UpdateRender = Mock()
    viewer.EnableRuler = Mock()
    viewer.HideRuler = Mock()

    proj = SimpleNamespace(
        original_orientation=orientation,
        patient_orientation=patient_orientation,
    )
    monkeypatch.setattr(viewer_volume.prj, "Project", lambda: proj)
    monkeypatch.setattr(
        viewer_volume.ses,
        "Session",
        lambda: SimpleNamespace(GetConfig=lambda _k, default=False: default),
    )
    return viewer


def _add_surface(viewer, actor):
    viewer.ren.AddActor(actor)
    viewer.surface_geometry.surfaces.append({"original": {"actor": actor}})
    viewer._surface_actors.append(actor)
    viewer.surface = actor
    viewer.surface_added = True


def _assert_not_clipped(cam, bounds):
    pos = np.asarray(cam.GetPosition(), dtype=float)
    focal = np.asarray(cam.GetFocalPoint(), dtype=float)
    dop = (focal - pos) / np.linalg.norm(focal - pos)
    corners = np.array(
        [(x, y, z) for x in bounds[0:2] for y in bounds[2:4] for z in bounds[4:6]],
        dtype=float,
    )
    depths = (corners - pos) @ dop
    near, far = cam.GetClippingRange()
    assert near <= depths.min() and depths.max() <= far


def _assert_focal(cam, expected):
    err = float(np.linalg.norm(np.asarray(cam.GetFocalPoint()) - np.asarray(expected)))
    assert err < 1e-3


def test_distant_markers_keep_head_focus_and_360_orbit_unclipped(monkeypatch):
    base = _make_viewer(monkeypatch)
    _add_surface(base, _sphere_actor(HEAD_CENTER, HEAD_RADIUS))
    base.SetViewAngle(const.VOL_FRONT)
    base_scale = base.ren.GetActiveCamera().GetParallelScale()

    viewer = _make_viewer(monkeypatch)
    head = _sphere_actor(HEAD_CENTER, HEAD_RADIUS)
    front_marker = _sphere_actor(FAR_FRONT, 5.0)
    back_marker = _sphere_actor(FAR_BACK, 5.0)
    _add_surface(viewer, head)
    viewer.ren.AddActor(front_marker)
    viewer.ren.AddActor(back_marker)

    viewer.SetViewAngle(const.VOL_FRONT)
    cam = viewer.ren.GetActiveCamera()
    _assert_focal(cam, HEAD_CENTER)
    assert cam.GetParallelScale() == pytest.approx(base_scale, abs=1e-6)

    base_pos, base_focal, base_up = cam.GetPosition(), cam.GetFocalPoint(), cam.GetViewUp()
    for rotate in (
        lambda c: c.Azimuth(90.0),
        lambda c: c.Azimuth(180.0),
        lambda c: c.Azimuth(270.0),
        lambda c: c.Elevation(60.0),
        lambda c: c.Elevation(-60.0),
    ):
        cam.SetPosition(*base_pos)
        cam.SetFocalPoint(*base_focal)
        cam.SetViewUp(*base_up)
        rotate(cam)
        cam.OrthogonalizeViewUp()
        viewer.ren.ResetCameraClippingRange()
        _assert_focal(cam, HEAD_CENTER)
        assert cam.GetParallelScale() == pytest.approx(base_scale, abs=1e-6)
        _assert_not_clipped(cam, head.GetBounds())
        _assert_not_clipped(cam, front_marker.GetBounds())
        _assert_not_clipped(cam, back_marker.GetBounds())

    cam.SetFocalPoint(999.0, 999.0, 999.0)
    viewer.ResetCamClippingRange()
    _assert_focal(cam, HEAD_CENTER)

    brain = _sphere_actor(HEAD_CENTER, 60.0)
    viewer.AddSurface(brain)
    _assert_focal(cam, HEAD_CENTER)
    viewer.RemoveSurface(brain)
    assert viewer.surface is head


def test_normal_scene_keeps_default_camera_position(monkeypatch):
    viewer = _make_viewer(monkeypatch)
    head = _sphere_actor(HEAD_CENTER, HEAD_RADIUS)
    _add_surface(viewer, head)

    cam = viewer.ren.GetActiveCamera()
    cam.ParallelProjectionOn()
    cam.SetFocalPoint(0.0, 0.0, 0.0)
    cam.SetViewUp(0.0, 0.0, 1.0)
    cam.SetPosition(0.0, -1.0, 0.0)
    viewer.ren.ResetCamera(head.GetBounds())

    pos_before = np.asarray(cam.GetPosition(), dtype=float)
    viewer._ensure_parallel_camera_clearance()
    assert float(np.linalg.norm(np.asarray(cam.GetPosition()) - pos_before)) == 0.0


def test_reposition_camera_ignores_hidden_markers_and_handles_offset_head(monkeypatch):
    base = _make_viewer(monkeypatch)
    _add_surface(base, _sphere_actor(HEAD_CENTER, HEAD_RADIUS))
    base.SetViewAngle(const.VOL_FRONT)
    base_scale = base.ren.GetActiveCamera().GetParallelScale()

    hidden_viewer = _make_viewer(monkeypatch)
    _add_surface(hidden_viewer, _sphere_actor(HEAD_CENTER, HEAD_RADIUS))
    hidden_marker = _sphere_actor(FAR_FRONT, 5.0)
    hidden_marker.VisibilityOff()
    hidden_viewer.ren.AddActor(hidden_marker)
    hidden_viewer.SetViewAngle(const.VOL_FRONT)
    assert hidden_viewer.ren.GetActiveCamera().GetParallelScale() == pytest.approx(
        base_scale, abs=1e-6
    )

    offset_viewer = _make_viewer(monkeypatch)
    _add_surface(offset_viewer, _sphere_actor((500.0, 500.0, 500.0), HEAD_RADIUS))
    offset_viewer.SetViewAngle(const.VOL_FRONT)
    cam = offset_viewer.ren.GetActiveCamera()
    _assert_focal(cam, (500.0, 500.0, 500.0))
    assert cam.GetParallelScale() == pytest.approx(base_scale, abs=1e-6)


def test_anatomical_bounds_fallbacks_and_ghost_actor_filtering(monkeypatch):
    viewer = _make_viewer(monkeypatch)
    head = _sphere_actor(HEAD_CENTER, HEAD_RADIUS)
    brain = _sphere_actor((100.0, 100.0, 110.0), 60.0)
    _add_surface(viewer, head)
    _add_surface(viewer, brain)

    overlay = _sphere_actor(FAR_FRONT, 20.0)
    viewer.ren.AddActor(overlay)
    viewer.surface_geometry.map_actors[overlay] = True
    viewer.ren.AddActor(_sphere_actor(FAR_BACK, 5.0))

    viewer.SetViewAngle(const.VOL_FRONT)
    _assert_focal(viewer.ren.GetActiveCamera(), HEAD_CENTER)

    # All anatomical surfaces hidden -> Priority 2 fallback still centers on head.
    head.VisibilityOff()
    brain.VisibilityOff()
    assert viewer.ren.HasViewProp(head)
    viewer.ResetCamera()
    _assert_focal(viewer.ren.GetActiveCamera(), HEAD_CENTER)

    # Props removed from renderer without clearing surface_geometry -> ignored as ghosts.
    viewer.ren.RemoveAllViewProps()
    assert len(viewer.surface_geometry.surfaces) == 2
    assert viewer._get_anatomical_bounds() is None
    viewer.ResetCamera()


def test_volume_and_slice_plane_only_scenes(monkeypatch):
    vol_viewer = _make_viewer(monkeypatch)
    volume, _img = _volume_and_image((100.0, 200.0, 50.0), (20, 20, 20), (10.0, 10.0, 10.0))
    marker = _sphere_actor(FAR_FRONT, 5.0)
    vol_viewer.ren.AddActor(marker)

    vol_viewer.LoadVolume(volume, colour=(0.0, 0.0, 0.0), ww=100, wl=50)
    cam = vol_viewer.ren.GetActiveCamera()
    _assert_focal(cam, (195.0, 295.0, 145.0))
    _assert_not_clipped(cam, marker.GetBounds())

    cam.SetFocalPoint(0.0, 0.0, 0.0)
    vol_viewer.LoadVolume(volume, colour=(0.0, 0.0, 0.0), ww=100, wl=50)
    _assert_focal(cam, (195.0, 295.0, 145.0))

    plane_viewer = _make_viewer(monkeypatch)
    _vol, img = _volume_and_image((10.0, 20.0, 30.0), (11, 21, 31), (2.0, 2.0, 2.0))
    plane_z = vtkImagePlaneWidget()
    plane_z.SetInteractor(plane_viewer.interactor._iren)
    plane_z.SetInputData(img)
    plane_z.SetPlaneOrientationToZAxes()
    plane_z.SetSliceIndex(15)
    plane_z.SetEnabled(1)

    plane_viewer.slice_plane = SimpleNamespace(plane_x=None, plane_y=None, plane_z=plane_z)
    plane_marker = _sphere_actor(FAR_FRONT, 5.0)
    plane_viewer.ren.AddActor(plane_marker)

    plane_viewer.SetViewAngle(const.VOL_ISO)
    bounds = plane_viewer._get_anatomical_bounds()
    center = tuple((bounds[i] + bounds[i + 1]) / 2.0 for i in (0, 2, 4))
    _assert_focal(plane_viewer.ren.GetActiveCamera(), center)
    _assert_not_clipped(plane_viewer.ren.GetActiveCamera(), plane_marker.GetBounds())


@pytest.mark.parametrize(
    "orientation,patient_orientation,view,expected_dir,expected_up",
    [
        (const.AXIAL, None, const.VOL_FRONT, (0.0, -1.0, 0.0), (0.0, 0.0, 1.0)),
        (const.CORONAL, None, const.VOL_FRONT, (0.0, -1.0, 0.0), (0.0, 0.0, 1.0)),
        (const.SAGITAL, [0, 1, 0, 0, 0, -1], const.VOL_FRONT, (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)),
        (const.SAGITAL, [0, 1, 0, 0, 0, -1], const.VOL_RIGHT, (1.0, 0.0, 0.0), (0.0, 0.0, 1.0)),
        (const.SAGITAL, [0, 1, 0, 0, 0, 1], const.VOL_RIGHT, (-1.0, 0.0, 0.0), (0.0, 0.0, 1.0)),
        (const.SAGITAL, None, const.VOL_ISO, (-0.5, 1.0, 0.5), (0.0, 0.0, 1.0)),
    ],
)
def test_set_view_angle_preserves_orientations(
    monkeypatch, orientation, patient_orientation, view, expected_dir, expected_up
):
    viewer = _make_viewer(
        monkeypatch, orientation=orientation, patient_orientation=patient_orientation
    )
    head = _sphere_actor(HEAD_CENTER, HEAD_RADIUS)
    marker = _sphere_actor(FAR_FRONT, 5.0)
    _add_surface(viewer, head)
    viewer.ren.AddActor(marker)

    viewer.SetViewAngle(view)
    cam = viewer.ren.GetActiveCamera()
    _assert_focal(cam, HEAD_CENTER)
    _assert_not_clipped(cam, marker.GetBounds())

    actual_dir = np.asarray(cam.GetPosition()) - np.asarray(cam.GetFocalPoint())
    actual_dir /= np.linalg.norm(actual_dir)
    target_dir = np.asarray(expected_dir, dtype=float)
    target_dir /= np.linalg.norm(target_dir)
    np.testing.assert_allclose(actual_dir, target_dir, atol=1e-4)
    np.testing.assert_allclose(cam.GetViewUp(), expected_up, atol=1e-4)


def test_styles_3d_reset_and_r_key(monkeypatch):
    monkeypatch.setattr(styles_3d.Publisher, "sendMessage", Mock())

    viewer = _make_viewer(monkeypatch)
    head = _sphere_actor(HEAD_CENTER, HEAD_RADIUS)
    _add_surface(viewer, head)
    viewer.ren.AddActor(_sphere_actor(FAR_FRONT, 5.0))
    viewer.SetViewAngle(const.VOL_FRONT)
    cam = viewer.ren.GetActiveCamera()
    viewer.interactor.SetEventPosition(400, 300)

    style = styles_3d.DefaultInteractorStyle(viewer)
    viewer.interactor.SetInteractorStyle(style)
    try:
        assert any(
            (e is styles_3d.wx.EVT_LEFT_DCLICK or e == styles_3d.wx.EVT_LEFT_DCLICK)
            and h == style.SetCameraFocus
            for e, h in viewer.interactor.bindings
        )

        style.nav_status = True
        cam.SetFocalPoint(999.0, 999.0, 999.0)
        style.ResetCamera(None)
        assert cam.GetFocalPoint() == pytest.approx((999.0, 999.0, 999.0))

        style.nav_status = False
        style.ResetCamera(None)
        _assert_focal(cam, HEAD_CENTER)

        for key_code, key_sym in (("r", "r"), ("R", None)):
            cam.SetFocalPoint(888.0, 888.0, 888.0)
            viewer.interactor.SetKeyEventInformation(0, 0, key_code, 0, key_sym)
            viewer.interactor.CharEvent()
            _assert_focal(cam, HEAD_CENTER)

        viewer.target_mode = True
        cam.SetFocalPoint(333.0, 333.0, 333.0)
        viewer.interactor.SetKeyEventInformation(0, 0, "r", 0, "r")
        viewer.interactor.CharEvent()
        assert cam.GetFocalPoint() == pytest.approx((333.0, 333.0, 333.0))
        viewer.target_mode = False

        viewer.interactor.SetKeyEventInformation(0, 0, "w", 0, "w")
        viewer.interactor.CharEvent()
        assert head.GetProperty().GetRepresentation() == 1
    finally:
        style.CleanUp()
        Publisher.unsubscribe_owner(style)

    for style_cls, method_name in (
        (styles_3d.ZoomInteractorStyle, "ResetCamera"),
        (styles_3d.PanMoveInteractorStyle, "OnUnspan"),
        (styles_3d.ZoomSLInteractorStyle, "ResetCamera"),
    ):
        sub_style = style_cls(viewer)
        viewer.interactor.SetInteractorStyle(sub_style)
        try:
            cam.SetFocalPoint(555.0, 555.0, 555.0)
            getattr(sub_style, method_name)(None)
            _assert_focal(cam, HEAD_CENTER)
            if style_cls is styles_3d.ZoomSLInteractorStyle:
                cam.SetFocalPoint(444.0, 444.0, 444.0)
                viewer.interactor.SetKeyEventInformation(0, 1, "R", 0, "R")
                viewer.interactor.CharEvent()
                _assert_focal(cam, HEAD_CENTER)
        finally:
            sub_style.CleanUp()
            Publisher.unsubscribe_owner(sub_style)
