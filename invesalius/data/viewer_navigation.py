# --------------------------------------------------------------------------
# Software:     InVesalius - Software de Reconstrucao 3D de Imagens Medicas
# Copyright:    (C) 2001  Centro de Pesquisas Renato Archer
# Homepage:     http://www.softwarepublico.gov.br
# Contact:      invesalius@cti.gov.br
# License:      GNU - GPL 2 (LICENSE.txt/LICENCA.txt)
# --------------------------------------------------------------------------
#    Este programa e software livre; voce pode redistribui-lo e/ou
#    modifica-lo sob os termos da Licenca Publica Geral GNU, conforme
#    publicada pela Free Software Foundation; de acordo com a versao 2
#    da Licenca.
#
#    Este programa eh distribuido na expectativa de ser util, mas SEM
#    QUALQUER GARANTIA; sem mesmo a garantia implicita de
#    COMERCIALIZACAO ou de ADEQUACAO A QUALQUER PROPOSITO EM
#    PARTICULAR. Consulte a Licenca Publica Geral GNU para obter mais
#    detalhes.
# --------------------------------------------------------------------------
import os
import time

import numpy as np
import wx
import wx.aui
from vtkmodules.vtkFiltersSources import (
    vtkLineSource,
    vtkSphereSource,
)
from vtkmodules.vtkIOGeometry import vtkSTLReader
from vtkmodules.vtkRenderingCore import (
    vtkActor,
    vtkActor2D,
    vtkCompositePolyDataMapper,
    vtkCoordinate,
    vtkPolyDataMapper,
    vtkPolyDataMapper2D,
    vtkRenderer,
)

import invesalius.constants as const
import invesalius.data.vtk_utils as vtku
import invesalius.session as ses
from invesalius import inv_paths
from invesalius.data.coordinates import coil_projection_ray
from invesalius.data.navigation_scene import NavigationScene
from invesalius.data.visualization.eeg_visualizer import EEGElectrodeVisualizer
from invesalius.data.visualization.probe_visualizer import ProbeVisualizer
from invesalius.data.visualization.vector_field_visualizer import VectorFieldVisualizer
from invesalius.math_utils import inner1d
from invesalius.navigation.eeg_electrodes import EEGElectrodeManager
from invesalius.navigation.efield_navigation import EFieldNavigation
from invesalius.pubsub import pub as Publisher


class NavigationView:
    """Add navigation behavior to an existing volume viewer."""

    def __init__(self, view, *, markers=(), main_coil=None):
        self.view = view
        self._active = False
        self._disposed = False
        self._volume_state = None
        self._navigation_camera_settings = None
        self._navigation_interaction_state = None
        self._navigation_renderers = []
        self._secondary_renderers = set()
        self._dual_separator_renderer = None
        self._dual_navigation = False
        self._target_mode_requested = False
        self._dual_navigation_coils = ()
        self._secondary_scene = None
        self._secondary_anatomy_props = set()
        self._secondary_camera_needs_fit = False
        self._markers = {marker.marker_id: marker for marker in markers}
        self._main_coil = main_coil
        self._nav_status = False
        self.time_series = None
        self._source_mode = None
        self.scene = NavigationScene(view.ren, view.actor_factory)
        self.scenes = [self.scene]
        self.scenes_by_coil = {}
        self.ren = self.scene.ren
        self._associate_scene_with_coil(self.scene, main_coil)

        self._initialize_navigation_data()
        self._initialize_sensor_data()
        self._initialize_navigation_state()
        self._initialize_navigation_visualizers()
        self._create_navigation_renderer()
        self._bind_events()
        self._restore_navigation_markers(self._markers.values())
        self._update_fps_visibility()

        self.view.Bind(wx.EVT_SIZE, self._on_timeline_size)

    def __getattr__(self, name):
        """Use rendering and general-view operations from the owned view."""
        return getattr(self.view, name)

    @property
    def nav_status(self):
        return self._nav_status

    @nav_status.setter
    def nav_status(self, value):
        self._nav_status = value
        if self._active:
            self.view.nav_status = value

    @property
    def target_mode(self):
        return self.scene.target_mode

    @target_mode.setter
    def target_mode(self, value):
        self.scene.target_mode = value
        if self._active:
            self.view.target_mode = value

    @property
    def target_coord(self):
        return self.scene.target_coord

    @target_coord.setter
    def target_coord(self, value):
        self.scene.target_coord = value

    @property
    def coil_visualizer(self):
        """Return the coil visualizer owned by the primary scene."""
        return self.scene.coil_visualizer

    @property
    def obj_projection_arrow_actor(self):
        """Return the projection arrow owned by the primary scene."""
        return self.scene.obj_projection_arrow_actor

    @obj_projection_arrow_actor.setter
    def obj_projection_arrow_actor(self, actor):
        self.scene.obj_projection_arrow_actor = actor

    @property
    def object_orientation_torus_actor(self):
        """Return the orientation torus owned by the primary scene."""
        return self.scene.object_orientation_torus_actor

    @object_orientation_torus_actor.setter
    def object_orientation_torus_actor(self, actor):
        self.scene.object_orientation_torus_actor = actor

    def _associate_scene_with_coil(self, scene, coil_name):
        if scene.coil_name == coil_name:
            if coil_name is not None:
                self.scenes_by_coil[coil_name] = scene
            return

        if scene.coil_name is not None and self.scenes_by_coil.get(scene.coil_name) is scene:
            self.scenes_by_coil.pop(scene.coil_name, None)

        if coil_name is not None:
            self.scenes_by_coil[coil_name] = scene

        # Restore the target belonging to the newly assigned live coil.
        scene.set_coil(coil_name)
        if scene.marker_visualizer is not None:
            self._sync_scene_target(scene)

    def _sync_scene_target(self, scene):
        marker = next(
            (
                m
                for m in self._markers.values()
                if m.is_target and m.coil_name is not None and m.coil_name == scene.coil_name
            ),
            None,
        )
        if scene.target_marker is not marker:
            scene.disable_target_mode(show_projection=bool(self.actor_peel))
            scene.unset_target()
            if marker is not None:
                scene.set_target(marker)
        if marker is not None and self._target_mode_requested:
            scene.enable_target_mode(hide_projection=bool(self.actor_peel))
        if self._active:
            if scene.target_mode:
                self._attach_renderer(scene.target_guide_renderer)
            else:
                self._detach_renderer(scene.target_guide_renderer)

    def _get_scene_for_coil(self, coil_name):
        return self.scenes_by_coil.get(coil_name)

    def _get_scene_for_update(self, coil_name):
        if coil_name is None:
            return self.scene
        return self._get_scene_for_coil(coil_name)

    def activate(self):
        if self._disposed or self._active:
            return
        first_activation = self._navigation_camera_settings is None
        self._volume_state = self.view.capture_state()
        if self._navigation_camera_settings is not None:
            self.view.ApplyCameraSettings(self._navigation_camera_settings)
        if self._navigation_interaction_state is not None:
            self.view.interaction_style.stack = self._navigation_interaction_state.copy()
            self.view.SetInteractorStyle(self.view.interaction_style.GetActualState())
        self._active = True
        self.view.nav_status = self.nav_status
        self.view.target_mode = self.target_mode
        self.ren.set_active(True)
        if self._dual_navigation and self._secondary_scene is not None:
            self._secondary_scene.ren.set_active(True)
        for renderer in self._navigation_renderers:
            if self._should_attach_renderer(renderer):
                self._attach_renderer(renderer)
        self._apply_scene_viewport()
        for scene in self._visible_scenes():
            if scene.target_mode:
                scene.reset_target_guide_camera()
        if first_activation:
            self._initialize_navigation_ui()
        self._update_fps_visibility()
        self.UpdateSourceTimeline()
        self.view.UpdateRender()

    def deactivate(self):
        if not self._active:
            return
        self._navigation_camera_settings = self.view.GetCameraSettings()
        self._navigation_interaction_state = self.view.interaction_style.stack.copy()
        self._active = False
        self.UpdateSourceTimeline()
        self.view.nav_status = False
        self.view.target_mode = False
        self._update_fps_visibility()
        self.ren.set_active(False)
        if self._secondary_scene is not None:
            self._secondary_scene.ren.set_active(False)
        for renderer in self._navigation_renderers:
            self._detach_renderer(renderer)
        self.view.restore_state(self._volume_state)
        self._volume_state = None
        self.view.SetSceneViewport((0.0, 0.0, 1.0, 1.0))
        self.view.UpdateRender()

    def dispose(self):
        if self._disposed:
            return
        self.deactivate()
        self._disposed = True
        Publisher.unsubscribe_owner(self)
        self.view.Unbind(wx.EVT_SIZE, handler=self._on_timeline_size)
        if self.time_series is not None:
            self.time_series.clear()
            self.view.GetSizer().Detach(self.time_series)
            self.time_series.Destroy()
            self.time_series = None
            self.view.Layout()
        self.probe_visualizer.dispose()
        self.eeg_visualizer.dispose()
        self.vector_field_visualizer.dispose()
        self._clear_secondary_anatomy()
        self.efield.dispose()
        for scene in self.scenes:
            scene.dispose()
        for renderer in self._navigation_renderers:
            self._detach_renderer(renderer)
        self._navigation_renderers.clear()
        self._secondary_renderers.clear()
        self._dual_separator_renderer = None
        self.scenes_by_coil.clear()
        self.scenes.clear()
        self.view.target_guide_renderer = None

    def _add_scene_renderer(self, renderer, *, secondary=False):
        raw_renderer = self._unwrap_renderer(renderer)
        if renderer not in self._navigation_renderers:
            self._navigation_renderers.append(renderer)
        if secondary:
            self._secondary_renderers.add(raw_renderer)
        if self._active and self._should_attach_renderer(renderer):
            self._attach_renderer(renderer)

    def _remove_scene_renderer(self, renderer):
        self._detach_renderer(renderer)
        if renderer in self._navigation_renderers:
            self._navigation_renderers.remove(renderer)
        self._secondary_renderers.discard(self._unwrap_renderer(renderer))

    def _attach_renderer(self, renderer):
        renderer = self._unwrap_renderer(renderer)
        window = self.interactor.GetRenderWindow()
        if not window.HasRenderer(renderer):
            window.AddRenderer(renderer)

    def _detach_renderer(self, renderer):
        renderer = self._unwrap_renderer(renderer)
        window = self.interactor.GetRenderWindow()
        if window.HasRenderer(renderer):
            window.RemoveRenderer(renderer)

    @staticmethod
    def _unwrap_renderer(renderer):
        return getattr(renderer, "renderer", renderer)

    def _visible_scenes(self):
        if self._dual_navigation and self._secondary_scene is not None:
            return self.scenes
        return (self.scene,)

    def _scene_for_target_guide(self, renderer):
        raw_renderer = self._unwrap_renderer(renderer)
        for scene in self.scenes:
            if raw_renderer is scene.target_guide_renderer:
                return scene
        return None

    def _should_attach_renderer(self, renderer):
        raw_renderer = self._unwrap_renderer(renderer)
        if raw_renderer is self._dual_separator_renderer:
            return self._dual_navigation
        if raw_renderer in self._secondary_renderers and not self._dual_navigation:
            return False
        scene = self._scene_for_target_guide(renderer)
        return scene is None or scene.target_mode

    def _ensure_secondary_scene(self, coil_name):
        if self._secondary_scene is not None:
            return self._secondary_scene

        renderer = vtkRenderer()
        renderer.SetLayer(self.view.ren.GetLayer())
        renderer.SetInteractive(self.view.ren.GetInteractive())
        renderer.SetPreserveDepthBuffer(self.view.ren.GetPreserveDepthBuffer())
        renderer.SetBackground(self.view.ren.GetBackground())
        renderer.SetBackground2(self.view.ren.GetBackground2())
        renderer.SetGradientBackground(self.view.ren.GetGradientBackground())
        renderer.GetActiveCamera().DeepCopy(self.view.ren.GetActiveCamera())

        scene = NavigationScene(renderer, self.view.actor_factory, coil_name=coil_name)
        if self._volume_state is not None:
            # The primary camera may already be zoomed onto its own target.
            # Start the new scene from the general view captured on activation.
            scene.apply_camera_settings(self._volume_state["camera"])
        self._secondary_scene = scene
        self._secondary_camera_needs_fit = True
        self.scenes.append(scene)
        scene.initialize_visualizers(
            self.vector_field_visualizer,
            interactor=self.interactor,
            track_object=ses.Session().GetConfig("navigation", {}).get("track_coil", False),
            publish_cortex_markers=False,
        )
        scene.restore_markers(self._markers.values())
        if self._target_mode_requested:
            scene.enable_target_mode(hide_projection=bool(self.actor_peel))
        self.probe_visualizer.add_renderer(scene.ren)
        self._add_scene_renderer(scene.ren, secondary=True)
        self._add_scene_renderer(scene.target_guide_renderer, secondary=True)
        self._add_scene_renderer(scene.robot_force_visualizer.ren_force, secondary=True)
        return scene

    def _dispose_secondary_scene(self):
        scene = self._secondary_scene
        if scene is None:
            return

        self._clear_secondary_anatomy()
        self.probe_visualizer.remove_renderer(scene.ren)
        for renderer in (
            scene.ren,
            scene.target_guide_renderer,
            scene.robot_force_visualizer.ren_force,
        ):
            self._remove_scene_renderer(renderer)
        if scene.coil_name is not None and self.scenes_by_coil.get(scene.coil_name) is scene:
            self.scenes_by_coil.pop(scene.coil_name, None)
        self.scenes.remove(scene)
        scene.dispose()
        self._secondary_scene = None
        self._secondary_camera_needs_fit = False

    def _deactivate_secondary_scene(self):
        scene = self._secondary_scene
        if scene is None:
            return

        scene.ren.set_active(False)
        for renderer in tuple(self._navigation_renderers):
            if self._unwrap_renderer(renderer) in self._secondary_renderers:
                self._detach_renderer(renderer)

        # A coil reset can disable dual navigation while pubsub is still
        # iterating over the secondary visualizers. Dispose them only after
        # the current event has finished dispatching.
        wx.CallAfter(self._dispose_secondary_scene_if_inactive, scene)

    def _dispose_secondary_scene_if_inactive(self, scene):
        if self._disposed or self._dual_navigation or self._secondary_scene is not scene:
            return
        self._dispose_secondary_scene()

    def _sync_secondary_anatomy(self):
        scene = self._secondary_scene
        if scene is None:
            return

        source_props = set()
        props = self.view.ren.GetViewProps()
        props.InitTraversal()
        prop = props.GetNextProp()
        while prop is not None:
            if not self.scene.ren.owns_prop(prop):
                source_props.add(prop)
                if not scene.ren.HasViewProp(prop):
                    scene.ren.renderer.AddViewProp(prop)
            prop = props.GetNextProp()

        for prop in self._secondary_anatomy_props - source_props:
            scene.ren.renderer.RemoveViewProp(prop)
        if source_props != self._secondary_anatomy_props:
            # During session restore, surfaces can arrive after the scene.
            self._secondary_camera_needs_fit = True
        self._secondary_anatomy_props = source_props

    def _fit_secondary_camera(self):
        scene = self._secondary_scene
        if not self._active or not self._dual_navigation or scene is None:
            return
        if not self._secondary_camera_needs_fit:
            return
        width, height = scene.ren.GetSize()
        if width <= 0 or height <= 0:
            return

        if scene.target_mode:
            scene.initialize_target_cameras()
        else:
            scene.reset_camera()
        scene.ren.ResetCameraClippingRange()
        self._secondary_camera_needs_fit = False

    def _finish_secondary_camera_layout(self, scene):
        if self._disposed or not self._active or not self._dual_navigation:
            return
        if scene is not self._secondary_scene:
            return
        # The native window resize may finish only after SetDualNavigation.
        self._apply_scene_viewport()
        self._secondary_camera_needs_fit = True
        self.view.UpdateRender()

    def _clear_secondary_anatomy(self):
        if self._secondary_scene is not None:
            for prop in self._secondary_anatomy_props:
                self._secondary_scene.ren.renderer.RemoveViewProp(prop)
        self._secondary_anatomy_props.clear()

    def _map_dual_viewport(self, viewport, scene_index):
        x_min, y_min, x_max, y_max = viewport
        scene_x_min = 0.5 * scene_index
        mapped = (
            scene_x_min + 0.5 * x_min,
            y_min,
            scene_x_min + 0.5 * x_max,
            y_max,
        )
        return self.view._map_scene_viewport(mapped)

    def _set_renderer_viewport(self, renderer, viewport, scene_index=0):
        renderer = self._unwrap_renderer(renderer)
        if self._dual_navigation:
            renderer.SetViewport(*self._map_dual_viewport(viewport, scene_index))
        else:
            self.view._set_renderer_viewport(renderer, viewport)

    def _update_sensor_indicator_scale(self):
        scale = 0.75 if self._dual_navigation else 1.0
        actors = (
            self.dummy_probe_actor,
            self.dummy_ref_actor,
            self.dummy_obj_actor,
            *self.coil_sensor_spheres,
        )
        for actor in actors:
            if actor is not None:
                actor.SetScale(scale)

    def _sensor_indicator_viewport(self, renderer_name):
        viewports = {
            "ren_probe": (0.01, 0.79, 0.15, 0.97),
            "ren_ref": (0.01, 0.57, 0.15, 0.79),
            "ren_obj": (0.01, 0.40, 0.15, 0.57),
        }
        viewport = viewports[renderer_name]
        if not self._dual_navigation:
            return viewport

        # Adjust these offsets to test the vertical spacing in dual mode.
        # Negative values move an indicator down; positive values move it up.
        dual_y_offsets = {
            "ren_probe": 0.0,
            "ren_ref": 0.05,
            "ren_obj": 0.1,
        }
        x_min, y_min, x_max, y_max = viewport
        y_offset = dual_y_offsets[renderer_name]
        return x_min, y_min + y_offset, x_max, y_max + y_offset

    def SetDualNavigation(self, enabled=False, coil_names=()):
        coil_names = tuple(coil_names)
        enabled = bool(enabled) and len(coil_names) == 2 and len(set(coil_names)) == 2
        if enabled == self._dual_navigation and (
            not enabled or coil_names == self._dual_navigation_coils
        ):
            return
        self._dual_navigation = enabled
        if enabled:
            left_coil, right_coil = coil_names
            self._associate_scene_with_coil(self.scene, left_coil)
            scene = self._ensure_secondary_scene(right_coil)
            self._associate_scene_with_coil(scene, right_coil)
            self._dual_navigation_coils = coil_names
            self._secondary_camera_needs_fit = True
            self._sync_secondary_anatomy()
            scene.ren.set_active(self._active)
            self.scene.set_coil_name_visibility(True)
            scene.set_coil_name_visibility(True)
            if self._active:
                for renderer in self._navigation_renderers:
                    if self._unwrap_renderer(renderer) in self._secondary_renderers:
                        if self._should_attach_renderer(renderer):
                            self._attach_renderer(renderer)
        else:
            self._deactivate_secondary_scene()
            self.scene.set_coil_name_visibility(False)
            self._associate_scene_with_coil(self.scene, self._main_coil)
        self._apply_scene_viewport()
        if self._active:
            if enabled:
                self._attach_renderer(self._dual_separator_renderer)
            else:
                self._detach_renderer(self._dual_separator_renderer)
            for visible_scene in self._visible_scenes():
                if visible_scene.target_mode and visible_scene is not self._secondary_scene:
                    visible_scene.initialize_target_cameras()
            self._fit_secondary_camera()
            self.view.UpdateRender()
            if enabled:
                wx.CallAfter(self._finish_secondary_camera_layout, self._secondary_scene)

    def prepare_render(self):
        if not self._dual_navigation or self._secondary_scene is None:
            return
        self._sync_secondary_anatomy()
        self._fit_secondary_camera()

    def _initialize_navigation_data(self):
        self._fps_last_time = time.monotonic()
        self._fps_frames = 0
        self._fps_text_visible = True
        self.fps_text = vtku.Text()
        self.fps_text.SetSize(const.TEXT_SIZE_SMALL)
        self.fps_text.SetPosition(
            (const.TEXT_POS_LEFT_UP[0], min(0.995, const.TEXT_POS_LEFT_UP[1] + 0.02))
        )
        self.fps_text.SetValue("FPS: --")

    def _initialize_sensor_data(self):
        self.coil_sensor_spheres = []
        self.coil_sensor_sources = []

    def _create_navigation_renderer(self):
        # Render the target guide in a separate renderer, so that it can be
        # rendered on top of the volume.
        self.view.target_guide_renderer = self.scene.target_guide_renderer

        self._add_scene_renderer(self.scene.target_guide_renderer)
        self.ren.AddActor(self.fps_text.actor)
        self.fps_text.Hide()
        self._create_dual_navigation_separator()

    def _create_dual_navigation_separator(self):
        """Draw a screen-space divider without changing the scene cameras or bounds."""
        line = vtkLineSource()
        line.SetPoint1(0.5, 0.0, 0.0)
        line.SetPoint2(0.5, 1.0, 0.0)

        coordinate = vtkCoordinate()
        coordinate.SetCoordinateSystemToNormalizedViewport()
        mapper = vtkPolyDataMapper2D()
        mapper.SetInputConnection(line.GetOutputPort())
        mapper.SetTransformCoordinate(coordinate)

        actor = vtkActor2D()
        actor.SetMapper(mapper)
        actor.GetProperty().SetColor(0.35, 0.35, 0.35)
        actor.GetProperty().SetLineWidth(2.0)
        actor.PickableOff()

        renderer = vtkRenderer()
        renderer.SetLayer(self.view.canvas_renderer.GetLayer())
        renderer.InteractiveOff()
        renderer.PreserveDepthBufferOn()
        renderer.AddActor2D(actor)
        self._dual_separator_renderer = renderer
        self._add_scene_renderer(renderer)

    def _apply_scene_viewport(self):
        self.view._apply_scene_viewport()
        self.view._set_renderer_viewport(self._dual_separator_renderer, (0.0, 0.0, 1.0, 1.0))
        self._set_renderer_viewport(self.view.canvas_renderer, (0.0, 0.0, 1.0, 1.0))
        for scene_index, scene in enumerate(self._visible_scenes()):
            if scene.target_mode:
                self._set_renderer_viewport(scene.ren, (0.0, 0.0, 0.75, 1.0), scene_index)
                self._set_renderer_viewport(
                    scene.target_guide_renderer,
                    (0.75, 0.0, 1.0, 1.0),
                    scene_index,
                )
            else:
                self._set_renderer_viewport(scene.ren, (0.0, 0.0, 1.0, 1.0), scene_index)
                self._set_renderer_viewport(
                    scene.target_guide_renderer,
                    (0.0, 0.0, 1.0, 1.0),
                    scene_index,
                )

        for name in ("ren_probe", "ren_ref", "ren_obj"):
            renderer = getattr(self, name, None)
            if renderer is not None:
                self._set_renderer_viewport(renderer, self._sensor_indicator_viewport(name))
        self._update_sensor_indicator_scale()

        for scene_index, scene in enumerate(self._visible_scenes()):
            if scene.robot_force_visualizer is not None:
                self._set_renderer_viewport(
                    scene.robot_force_visualizer.ren_force,
                    (0.01, 0.23, 0.15, 0.35),
                    scene_index,
                )

        if self._dual_navigation and self.view.orientation_widget is not None:
            self.view.orientation_widget.SetViewport(
                *self._map_dual_viewport((0.85, 0.0, 1.0, 0.15), 0)
            )

    def _initialize_navigation_state(self):
        self.obj_axes = None
        self.coil_path = False
        self.show_coil = False

        # self.obj_axes = None
        self._to_show_ball = 0
        self.highlighted_marker_index = None

        self.probe = False
        self.ref = False
        self.obj = False

        self.dummy_probe_actor = None
        self.dummy_ref_actor = None
        self.dummy_obj_actor = None

        # Set the angle and distance thresholds.
        session = ses.Session()
        angle_threshold = session.GetConfig("angle_threshold", const.DEFAULT_ANGLE_THRESHOLD)
        distance_threshold = session.GetConfig(
            "distance_threshold", const.DEFAULT_DISTANCE_THRESHOLD
        )

        self.angle_threshold = angle_threshold
        self.distance_threshold = distance_threshold

        self.angle_arrow_projection_threshold = const.COIL_ANGLE_ARROW_PROJECTION_THRESHOLD

        self.actor_peel = None

    def _initialize_navigation_visualizers(self):
        self.projection_actor = None

        # An object that can be used to create vector fields in the 3D viewer.
        self.vector_field_visualizer = VectorFieldVisualizer(
            actor_factory=self.actor_factory,
        )

        navigation_state = ses.Session().GetConfig("navigation", {})
        for scene in self.scenes:
            scene.initialize_visualizers(
                self.vector_field_visualizer,
                interactor=self.interactor,
                track_object=navigation_state.get("track_coil", False),
            )
            self._add_scene_renderer(scene.robot_force_visualizer.ren_force)

        self.probe_visualizer = ProbeVisualizer(self.ren)
        self.eeg_electrodes = EEGElectrodeManager()
        self.eeg_visualizer = EEGElectrodeVisualizer(
            self.ren, self.actor_factory, self.eeg_electrodes
        )
        self.OnEEGRegistrationModeChanged(self.eeg_electrodes.registration_active)
        for scene in self.scenes:
            self.probe_visualizer.add_renderer(scene.ren)

        self.seed_offset = const.SEED_OFFSET
        self.efield = EFieldNavigation(
            self.scene, self.interactor, self.actor_factory, self.Refresh
        )

    def _restore_navigation_markers(self, markers):
        markers = tuple(markers)
        for scene in self.scenes:
            scene.restore_markers(markers)

    def _initialize_navigation_ui(self):
        # Restore target mode after activation so cameras use the attached renderers.
        enabled = any(scene.target_marker is not None for scene in self._visible_scenes())
        self.SetTargetMode(enabled=enabled)
        Publisher.sendMessage("Press target mode button", pressed=enabled)

    def _update_fps_visibility(self):
        show_fps = (
            self._fps_text_visible
            and self.nav_status
            and getattr(self, "state", None) == const.STATE_NAVIGATION
        )
        self.fps_text.Show(show_fps)

    def OnHideText(self):
        self._fps_text_visible = False
        self._update_fps_visibility()

    def OnShowText(self):
        self._fps_text_visible = True
        self._update_fps_visibility()

    def UpdateRender(self):
        if self._disposed or not self._active:
            return
        self.view.UpdateRender()
        self._count_rendered_frame()

    def OnRender(self):
        if not self._disposed and self._active:
            self._count_rendered_frame()

    def _count_rendered_frame(self):
        if self.fps_text.actor.GetVisibility():
            end = time.monotonic()
            self._fps_frames += 1
            elapsed = end - self._fps_last_time
            if elapsed >= 0.5:
                fps = self._fps_frames / elapsed
                self._fps_last_time = end
                self._fps_frames = 0
                self.fps_text.SetValue(f"FPS: {fps:0.1f}")

    def _bind_events(self):
        Publisher.subscribe(self.SetDualNavigation, "Dual navigation changed")
        Publisher.subscribe(self.OnAddMarker, "Add marker")
        Publisher.subscribe(self.OnDeleteMarker, "Delete marker")
        Publisher.subscribe(self.OnDeleteMarkers, "Delete markers")
        Publisher.subscribe(self.UpdateSourceTimeline, "Source reconstruction changed")
        Publisher.subscribe(self.OnHideText, "Hide text actors on viewers")
        Publisher.subscribe(self.OnShowText, "Show text actors on viewers")
        Publisher.subscribe(self.OnRender, "Render volume viewer")
        Publisher.subscribe(self.OnSensors, "Sensors ID")
        Publisher.subscribe(self.OnRemoveSensorsID, "Remove sensors ID")
        Publisher.subscribe(self.OnNavigationStatus, "Navigation status")
        Publisher.subscribe(self.OnEEGRegistrationModeChanged, "EEG registration mode changed")
        Publisher.subscribe(self.UpdateEEGCamera, "Update probe pose")
        Publisher.subscribe(self.UpdateArrowPose, "Update object arrow matrix")
        Publisher.subscribe(self.TrackObject, "Track object")
        Publisher.subscribe(self.SetTargetMode, "Set target mode")
        Publisher.subscribe(self.OnUpdateCoilPoses, "Update coil poses")
        Publisher.subscribe(self.OnSelectCoil, "Select coil")
        Publisher.subscribe(self.OnMainCoilChanged, "Main coil changed")
        Publisher.subscribe(self.OnSetTarget, "Set target")
        Publisher.subscribe(self.OnUnsetTarget, "Unset target")
        Publisher.subscribe(self.OnTargetLabelChanged, "Update marker label")
        Publisher.subscribe(self.OnUpdateAngleThreshold, "Update angle threshold")
        Publisher.subscribe(self.OnUpdateDistanceThreshold, "Update distance threshold")
        Publisher.subscribe(self.OnUpdateTracts, "Update tracts")
        Publisher.subscribe(self.OnRemoveTracts, "Remove tracts")
        Publisher.subscribe(self.UpdateSeedOffset, "Update seed offset")
        Publisher.subscribe(self.UpdateMarkerOffsetState, "Update marker offset state")
        Publisher.subscribe(self.AddPeeledSurface, "Update peel")
        Publisher.subscribe(self.UpdatePeelVisibility, "Update peel visibility")
        Publisher.subscribe(self.GetPeelCenters, "Get peel centers and normals")
        Publisher.subscribe(self.InitLocatorViewer, "Get init locator")

    def _timeline_is_maximized(self):
        window = self.view
        while window.GetParent() is not None:
            parent = window.GetParent()
            manager = wx.aui.AuiManager.GetManager(parent)
            if manager is not None:
                pane = manager.GetPane(window)
                if pane.IsOk() and pane.HasMaximizeButton():
                    return pane.IsShown() and all(
                        not other.IsShown()
                        for other in manager.GetAllPanes()
                        if other.window is not window
                    )
            window = parent
        return False

    def _on_timeline_size(self, event):
        event.Skip()
        wx.CallAfter(self.UpdateSourceTimeline)

    def UpdateSourceTimeline(self, mode=None):
        if self._disposed:
            return
        if mode is not None:
            self._source_mode = mode
        mode = self._source_mode
        if mode is None:
            return
        active = (
            self._active
            and mode.token is not None
            and mode.series is not None
            and self._timeline_is_maximized()
        )
        if active and self.time_series is None:
            from invesalius.gui.widgets.time_series_panel import TimeSeriesPanel

            self.time_series = TimeSeriesPanel(self.view)
            self.view.GetSizer().Add(self.time_series, 0, wx.EXPAND)
            self.time_series.Hide()
        if self.time_series is None:
            return
        was_shown = self.time_series.IsShown()
        if active:
            if self.time_series.playback is not mode.playback:
                self.time_series.set_data(
                    mode.playback,
                    mode.series.global_rms,
                    mode.set_frame,
                    mode.tick,
                )
            self.time_series.set_datasets(
                mode.reconstruction_names, mode.reconstruction_index, mode.select_reconstruction
            )
            self.time_series.set_display(
                mode.series.display_scale[0], mode.series.display_title, mode.series.measure
            )
            self.time_series.set_source(mode.source_values, mode.source_label)
            self.time_series.sync()
        else:
            playback = self.time_series.playback
            self.time_series.clear()
            if playback is not None and playback.playing:
                playback.pause()
                if mode.playback is playback:
                    mode.tick()
        self.time_series.Show(active)
        if was_shown != active:
            self.view.Layout()

    def OnAddMarker(self, marker, render, focus):
        self._markers[marker.marker_id] = marker

    def OnDeleteMarker(self, marker):
        self._markers.pop(marker.marker_id, None)

    def OnDeleteMarkers(self, markers):
        for marker in markers:
            self._markers.pop(marker.marker_id, None)

    def OnSensors(self, marker_visibilities):
        probe_id, ref_id, *coil_ids = marker_visibilities

        if not self.probe:
            self.probe = True
            self.CreateSensorID(len(coil_ids))

        green_color = const.GREEN_COLOR_FLOAT
        red_color = const.RED_COLOR_FLOAT
        yellow_color = const.YELLOW_COLOR_FLOAT

        # Update probe and ref colors
        self.dummy_probe_actor.GetProperty().SetColor(green_color if probe_id else red_color)
        self.dummy_ref_actor.GetProperty().SetColor(green_color if ref_id else red_color)

        # Update main coil icon color
        num_visible = sum(coil_ids)
        if num_visible == 0:
            coil_color = red_color
        elif num_visible < len(coil_ids):
            coil_color = yellow_color
        else:
            coil_color = green_color
        self.dummy_obj_actor.GetProperty().SetColor(coil_color)

        # Update sphere colors
        for i, sphere_actor in enumerate(self.coil_sensor_spheres):
            color = green_color if coil_ids[i] else red_color
            sphere_actor.GetProperty().SetColor(color)

    def CreateSensorID(self, num_coils=0):
        self.coil_sensor_spheres = []
        self.coil_sensor_sources = []

        self.ren_probe = vtkRenderer()
        self.ren_probe.SetLayer(1)

        self._add_scene_renderer(self.ren_probe)
        self._set_renderer_viewport(self.ren_probe, self._sensor_indicator_viewport("ren_probe"))
        filename = os.path.join(inv_paths.OBJ_DIR, "stylus.stl")

        reader = vtkSTLReader()
        reader.SetFileName(filename)
        reader.Update()
        mapper = vtkPolyDataMapper()
        polydata = reader.GetOutput()
        center = polydata.GetCenter()
        mapper.SetInputData(polydata)
        mapper.SetScalarVisibility(0)

        dummy_probe_actor = vtkActor()
        dummy_probe_actor.SetMapper(mapper)
        dummy_probe_actor.SetOrigin(center)
        dummy_probe_actor.GetProperty().SetColor(1, 1, 1)
        dummy_probe_actor.GetProperty().SetOpacity(1.0)
        self.dummy_probe_actor = dummy_probe_actor

        self.ren_probe.AddActor(dummy_probe_actor)
        self.ren_probe.InteractiveOff()

        self.ren_ref = vtkRenderer()
        self.ren_ref.SetLayer(1)

        self._add_scene_renderer(self.ren_ref)
        self._set_renderer_viewport(self.ren_ref, self._sensor_indicator_viewport("ren_ref"))
        filename = os.path.join(inv_paths.OBJ_DIR, "head.stl")

        reader = vtkSTLReader()
        reader.SetFileName(filename)
        reader.Update()
        mapper = vtkPolyDataMapper()
        polydata = reader.GetOutput()
        center = polydata.GetCenter()
        mapper.SetInputData(polydata)
        mapper.SetScalarVisibility(0)

        dummy_ref_actor = vtkActor()
        dummy_ref_actor.SetMapper(mapper)
        dummy_ref_actor.SetOrigin(center)
        dummy_ref_actor.GetProperty().SetColor(1, 1, 1)
        dummy_ref_actor.GetProperty().SetOpacity(1.0)
        self.dummy_ref_actor = dummy_ref_actor

        self.ren_ref.AddActor(dummy_ref_actor)
        self.ren_ref.InteractiveOff()

        self.ren_obj = vtkRenderer()
        self.ren_obj.SetLayer(1)

        self._add_scene_renderer(self.ren_obj)
        self._set_renderer_viewport(self.ren_obj, self._sensor_indicator_viewport("ren_obj"))
        filename = os.path.join(inv_paths.OBJ_DIR, "magstim_fig8_coil_no_handle.stl")

        reader = vtkSTLReader()
        reader.SetFileName(filename)
        reader.Update()
        mapper = vtkPolyDataMapper()
        polydata = reader.GetOutput()
        center = polydata.GetCenter()
        mapper.SetInputData(polydata)
        mapper.SetScalarVisibility(0)

        dummy_obj_actor = vtkActor()
        dummy_obj_actor.SetMapper(mapper)
        dummy_obj_actor.SetOrigin(center)
        dummy_obj_actor.GetProperty().SetColor(1, 1, 1)
        dummy_obj_actor.GetProperty().SetOpacity(1.0)
        self.dummy_obj_actor = dummy_obj_actor

        self.ren_obj.AddActor(dummy_obj_actor)
        self.ren_obj.InteractiveOff()

        # Create spheres for coils only if there is more than 1 coil
        if num_coils > 1:
            total_width = (num_coils - 1) * 15  # Total width the spheres will occupy
            start_x = -total_width / 2.0

            for i in range(num_coils):
                sphere_source = vtkSphereSource()
                sphere_source.SetRadius(6)
                sphere_source.SetCenter(start_x + i * 15, -40, 0)  # Positioned below the coil icon
                self.coil_sensor_sources.append(sphere_source)

                mapper = vtkPolyDataMapper()
                mapper.SetInputConnection(sphere_source.GetOutputPort())

                actor = vtkActor()
                actor.SetMapper(mapper)
                self.ren_obj.AddActor(actor)
                self.coil_sensor_spheres.append(actor)
        self._update_sensor_indicator_scale()

    def OnRemoveSensorsID(self):
        if self.probe:
            self.ren_probe.RemoveActor(self.dummy_probe_actor)
            self._remove_scene_renderer(self.ren_probe)
            self.ren_ref.RemoveActor(self.dummy_ref_actor)
            self._remove_scene_renderer(self.ren_ref)
            self.ren_obj.RemoveActor(self.dummy_obj_actor)
            for sphere_actor in self.coil_sensor_spheres:
                self.ren_obj.RemoveActor(sphere_actor)
            self.coil_sensor_spheres = []
            self.coil_sensor_sources = []
            self._remove_scene_renderer(self.ren_obj)
            self.probe = self.ref = self.obj = False
            self.UpdateRender()

    def OnUpdateAngleThreshold(self, angle):
        self.angle_threshold = angle

    def OnUpdateDistanceThreshold(self, dist_threshold):
        print("updated to ", dist_threshold)
        self.distance_threshold = dist_threshold

    def EnableTargetMode(self, scene=None):
        scene = scene or self.scene
        was_enabled = scene.target_mode
        scene.enable_target_mode(hide_projection=bool(self.actor_peel))
        if scene is self.scene and self._active:
            self.view.target_mode = scene.target_mode
        if self._active:
            self._attach_renderer(scene.target_guide_renderer)
        self._apply_scene_viewport()
        if scene.target_mode and not was_enabled:
            scene.initialize_target_cameras()
        if not self.nav_status:
            self.UpdateRender()

    def DisableTargetMode(self, scene=None):
        scene = scene or self.scene
        scene.disable_target_mode(show_projection=bool(self.actor_peel))
        if scene is self.scene and self._active:
            self.view.target_mode = False
        self._apply_scene_viewport()
        self._detach_renderer(scene.target_guide_renderer)
        if not self.nav_status:
            self.UpdateRender()

    def SetTargetMode(self, enabled=False):
        self._target_mode_requested = enabled
        for scene in self.scenes:
            if enabled and scene.target_marker is not None:
                self.EnableTargetMode(scene)
            else:
                self.DisableTargetMode(scene)

    def IsTargetMode(self):
        renderer = self.interactor.FindPokedRenderer(*self.view.get_vtk_mouse_position())
        for scene in self._visible_scenes():
            if renderer is self._unwrap_renderer(scene.ren):
                return scene.target_mode
        return self.target_mode

    def OnUpdateCoilPoses(self, m_imgs, coords):
        for scene in self.scenes:
            coil_name = scene.coil_name
            if coil_name not in m_imgs or coil_name not in coords:
                continue
            targeting = scene.update_coil_pose(
                m_imgs[coil_name],
                coords[coil_name],
                angle_threshold=self.angle_threshold,
                distance_threshold=self.distance_threshold,
            )
            if targeting is None:
                continue
            coil_at_target, displacement = targeting
            wx.CallAfter(
                Publisher.sendMessage,
                "Coil at target",
                state=coil_at_target,
                displacement=displacement,
                coil_name=coil_name,
            )

    def OnSelectCoil(self, coil_name, coil_registration):
        if coil_registration is not None:
            for scene in self.scenes:
                if scene.coil_name == coil_name:
                    scene.refresh_target_coil()

    def OnMainCoilChanged(self, coil_name):
        self._main_coil = coil_name
        if not self._dual_navigation:
            self._associate_scene_with_coil(self.scene, coil_name)
            self._apply_scene_viewport()
            if self._active and self.scene.target_mode:
                self.scene.initialize_target_cameras()
            if self._active:
                self.view.target_mode = self.scene.target_mode
                self.view.UpdateRender()

    def OnUnsetTarget(self, marker):
        for scene in self.scenes:
            if scene.target_marker is marker:
                self.DisableTargetMode(scene)
                scene.unset_target()

    def OnSetTarget(self, marker):
        if marker.coil_name is None:
            return
        for scene in self.scenes:
            if marker.coil_name == scene.coil_name:
                scene.set_target(marker)

    def OnTargetLabelChanged(self, marker):
        for scene in self.scenes:
            if scene.target_marker is marker:
                scene.update_coil_label()

    def Plane(self, x0, pTarget):
        v3 = np.array(pTarget) - x0  # normal to the plane
        v3 = v3 / np.linalg.norm(v3)  # unit vector

        d = np.dot(v3, x0)
        # prevents division by zero.
        if v3[0] == 0.0:
            v3[0] = 1e-09

        x1 = np.array([(d - v3[1] - v3[2]) / v3[0], 1, 1])
        v2 = x1 - x0
        v2 = v2 / np.linalg.norm(v2)  # unit vector
        v1 = np.cross(v3, v2)
        v1 = v1 / np.linalg.norm(v1)  # unit vector
        # x2 = x0 + v1
        # calculates the matrix for the change of coordinate systems (from canonical to the plane's).
        # remember that, in np.dot(M,p), even though p is a line vector (e.g.,np.array([1,2,3])), it is treated as a column for the dot multiplication.
        M_plane_inv = np.array(
            [
                [v1[0], v2[0], v3[0], x0[0]],
                [v1[1], v2[1], v3[1], x0[1]],
                [v1[2], v2[2], v3[2], x0[2]],
                [0, 0, 0, 1],
            ]
        )

        return v3, M_plane_inv

    def AddPeeledSurface(self, flag, actor):
        """Update the peel; pose updates position and display coil projection actors."""
        if not flag:
            self.locator = None
            self.peel_centers = None
            self.peel_normals = None
        if self.actor_peel:
            self.ren.RemoveActor(self.actor_peel)
            self.ren.RemoveActor(self.object_orientation_torus_actor)
            self.ren.RemoveActor(self.obj_projection_arrow_actor)
            self.actor_peel = None
            if self.pointer_actor:
                self.pointer_actor.SetVisibility(1)

        if flag and actor:
            self.ren.AddActor(actor)
            self.actor_peel = actor

        if not self.nav_status:
            self.UpdateRender()

    def GetPeelCenters(self, centers, normals):
        self.peel_centers = centers
        self.peel_normals = normals

    def UpdatePeelVisibility(self, visible):
        if not visible:
            for scene in self.scenes:
                scene.ren.RemoveActor(scene.obj_projection_arrow_actor)
                scene.ren.RemoveActor(scene.object_orientation_torus_actor)

    def InitLocatorViewer(self, locator):
        self.locator = locator

    def ShowCoilProjection(self, intersectingCellIds, p1, coil_norm, coil_dir, scene=None):
        scene = scene or self.scene
        renderer = scene.ren
        projection_arrow = scene.obj_projection_arrow_actor
        orientation_torus = scene.object_orientation_torus_actor
        # vtk_colors = vtkNamedColors()
        closestDist = 50

        # If intersection is was found, calculate angle and add actors.
        if intersectingCellIds.GetNumberOfIds() != 0:
            for i in range(intersectingCellIds.GetNumberOfIds()):
                cellId = intersectingCellIds.GetId(i)
                point = np.array(self.peel_centers.GetPoint(cellId))
                distance = np.linalg.norm(point - p1)

                if distance < closestDist:
                    closestDist = distance
                    closestPoint = point
                    pointnormal = np.array(self.peel_normals.GetTuple(cellId))
                    angle = np.rad2deg(np.arccos(np.dot(pointnormal, coil_norm)))
                    # print('the angle:', angle)

                    renderer.AddActor(projection_arrow)
                    renderer.AddActor(orientation_torus)
                    projection_arrow.SetPosition(closestPoint)
                    projection_arrow.SetOrientation(coil_dir)

                    orientation_torus.SetPosition(closestPoint)
                    orientation_torus.SetOrientation(coil_dir)

                    # change color of arrow and disk according to angle
                    if angle < self.angle_arrow_projection_threshold:
                        orientation_torus.GetProperty().SetDiffuseColor(
                            [51 / 255, 176 / 255, 102 / 255]
                        )
                        projection_arrow.GetProperty().SetColor([55 / 255, 120 / 255, 163 / 255])
                    else:
                        orientation_torus.GetProperty().SetDiffuseColor(
                            [240 / 255, 146 / 255, 105 / 255]
                        )
                        projection_arrow.GetProperty().SetColor([240 / 255, 146 / 255, 105 / 255])
        else:
            renderer.RemoveActor(projection_arrow)
            renderer.RemoveActor(orientation_torus)

    def OnNavigationStatus(self, nav_status, vis_status):
        self.nav_status = nav_status
        self.scene.tracts_status = vis_status[1]

        if self.nav_status:
            self.scene.pTarget = self.CenterOfMass()
            self.efield.visualizer.RemoveEfieldVectorActor()

        if not self.eeg_electrodes.registration_active:
            self.scene.camera_show_object = None
        self._update_fps_visibility()
        if not self.nav_status:
            self.UpdateRender()

    def UpdateSeedOffset(self, data):
        self.seed_offset = data

    def UpdateMarkerOffsetState(self, create=False):
        self._update_scene_marker_offset_state(self.scene, create)

    def _update_scene_marker_offset_state(self, scene, create):
        if create:
            if not scene.mark_actor:
                scene.mark_actor = self.actor_factory.CreateBall(
                    position=[0.0, 0.0, 0.0],
                    colour=[0.0, 1.0, 1.0],
                    size=1.5,
                )
                scene.ren.AddActor(scene.mark_actor)
        else:
            if scene.mark_actor:
                scene.ren.RemoveActor(scene.mark_actor)
                scene.mark_actor = None
        if not self.nav_status:
            self.UpdateRender()

    def UpdateArrowPose(self, m_img, coord, flag, coil_name=None):
        scene = self._get_scene_for_update(coil_name)
        if scene is None or scene.obj_projection_arrow_actor is None:
            return

        [coil_dir, norm, coil_norm, p1] = coil_projection_ray(m_img, coord)

        if self.actor_peel is not None and self.actor_peel.GetVisibility():
            scene.ren.RemoveActor(scene.obj_projection_arrow_actor)
            scene.ren.RemoveActor(scene.object_orientation_torus_actor)
            intersectingCellIds = vtku.find_cells_along_line(p1, norm, self.locator)
            self.ShowCoilProjection(intersectingCellIds, p1, coil_norm, coil_dir, scene=scene)

    def TrackObject(self, enabled=False):
        for scene in self.scenes:
            scene.track_object(enabled)

    def OnUpdateTracts(
        self,
        root=None,
        affine_vtk=None,
        coord_offset=None,
        coord_offset_w=None,
        coil_name=None,
    ):
        scene = self._get_scene_for_update(coil_name)
        if scene is None:
            return

        scene.tracts_status = True
        self.efield.visualizer.RemoveEfieldEdges()
        mapper = vtkCompositePolyDataMapper()
        mapper.SetInputDataObject(root)

        scene.actor_tracts = vtkActor()
        scene.actor_tracts.SetMapper(mapper)
        scene.actor_tracts.SetUserMatrix(affine_vtk)

        scene.ren.AddActor(scene.actor_tracts)
        if scene.mark_actor:
            scene.mark_actor.SetPosition(coord_offset)
        self.Refresh()

    def OnRemoveTracts(self, coil_name=None):
        scenes = self.scenes if coil_name is None else [self._get_scene_for_coil(coil_name)]
        for scene in scenes:
            if scene is None:
                continue
            if scene.actor_tracts:
                scene.ren.RemoveActor(scene.actor_tracts)
                scene.actor_tracts = None
                self.Refresh()
            scene.tracts_status = False

    def SetVolumetricCamera(self, enabled, scene=None):
        scene = scene or self.scene
        scene.use_volumetric_camera = enabled
        scene.camera_show_object = None

    def OnEEGRegistrationModeChanged(self, active):
        self.SetVolumetricCamera(active)
        if active:
            self.scene.camera_show_object = True

    def UpdateEEGCamera(self, m_img, coord, probe_visible, head_visible):
        if not (self.eeg_electrodes.registration_active and probe_visible and head_visible):
            return
        position = np.asarray(coord[:3], dtype=float).copy()
        position[1] *= -1
        self.VolumetricCamera(position)

    def VolumetricCamera(self, cam_focus, scene=None):
        scene = scene or self.scene
        # TODO: exclude dependency on initial focus
        # cam_focus = np.array(bases.flip_x(position[:3]))
        # cam_focus = np.array(bases.flip_x(position))
        cam = scene.ren.GetActiveCamera()

        if scene.initial_focus is None:
            scene.initial_focus = np.array(cam.GetFocalPoint())

        cam_pos0 = np.array(cam.GetPosition())
        cam_focus0 = np.array(cam.GetFocalPoint())
        v0 = cam_pos0 - cam_focus0
        v0n = np.sqrt(inner1d(v0, v0))

        if scene.camera_show_object is None:
            scene.camera_show_object = scene.coil_visualizer.show_coil

        if scene.camera_show_object:
            v1 = np.array(
                [
                    cam_focus[0] - scene.pTarget[0],
                    cam_focus[1] - scene.pTarget[1],
                    cam_focus[2] - scene.pTarget[2],
                ]
            )
        else:
            v1 = cam_focus - scene.initial_focus

        v1n = np.sqrt(inner1d(v1, v1))
        if not v1n:
            v1n = 1.0
        cam_pos = (v1 / v1n) * v0n + cam_focus

        cam.SetFocalPoint(cam_focus)
        cam.SetPosition(cam_pos)
