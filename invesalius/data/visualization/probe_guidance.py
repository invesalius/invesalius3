"""Live scalp guidance shared by Refine and EEG digitization, in VTK millimeters."""

from enum import IntEnum
from time import monotonic

import numpy as np
import vtk

from invesalius.data.actor_factory import ActorFactory
from invesalius.i18n import tr as _


class ProbeCameraMode(IntEnum):
    FOLLOW = 0
    OBLIQUE = 1
    FREE = 2


class ProbeGuidance:
    def __init__(self, renderer):
        self.renderer = renderer
        self.surface_mtime = None
        self.focus = None
        self.tip = ActorFactory().CreateBall((0, 0, 0), colour=(1, 1, 1), size=2)
        self.tip.GetProperty().LightingOff()

        self.line = vtk.vtkLineSource()
        self.ring = vtk.vtkRegularPolygonSource()
        self.ring.GeneratePolygonOff()
        self.ring.SetRadius(3)
        self.ring.SetNumberOfSides(32)
        tube = vtk.vtkTubeFilter()
        tube.SetInputConnection(self.ring.GetOutputPort())
        tube.SetNumberOfSides(8)
        tube.SetRadius(0.45)
        outlines = vtk.vtkAppendPolyData()
        outlines.AddInputConnection(tube.GetOutputPort())
        outlines.AddInputConnection(self.line.GetOutputPort())
        mapper = vtk.vtkPolyDataMapper()
        mapper.SetInputConnection(outlines.GetOutputPort())
        self.projection = vtk.vtkActor()
        self.projection.SetMapper(mapper)
        self.projection.GetProperty().SetColor(1, 0.8, 0.1)
        self.projection.GetProperty().SetLineWidth(2)
        self.projection.GetProperty().LightingOff()

        self.distance = vtk.vtkTextActor()
        self.distance.GetPositionCoordinate().SetCoordinateSystemToNormalizedViewport()
        self.distance.SetPosition(0.5, 0.96)
        text = self.distance.GetTextProperty()
        text.SetJustificationToCentered()
        text.SetVerticalJustificationToTop()
        text.SetFontSize(16)
        text.SetBackgroundOpacity(0.7)
        for actor in (self.tip, self.projection, self.distance):
            actor.PickableOff()
            actor.UseBoundsOff()
            actor.VisibilityOff()
            renderer.AddViewProp(actor)

    def hide(self):
        self.focus = None
        self.tip.VisibilityOff()
        self.projection.VisibilityOff()
        self.distance.VisibilityOff()

    def dispose(self):
        for actor in (self.tip, self.projection, self.distance):
            self.renderer.RemoveViewProp(actor)

    def update(self, position, surface, projected, mode):
        position = np.asarray(position, dtype=float)
        if surface.GetMTime() != self.surface_mtime:
            self.surface_mtime = surface.GetMTime()
            center = vtk.vtkCenterOfMass()
            center.SetInputData(surface)
            center.Update()
            self.center = np.asarray(center.GetCenter())
            self.focus = None

        self.tip.SetPosition(position)
        self.tip.VisibilityOn()
        self.projection.SetVisibility(projected is not None)
        self.distance.SetVisibility(projected is not None)
        if projected is not None:
            offset = position - projected
            distance = np.linalg.norm(offset)
            self.line.SetPoint1(position)
            self.line.SetPoint2(projected)
            self.ring.SetCenter(projected)
            self.ring.SetNormal(offset if distance > 0.1 else position - self.center)
            self.distance.SetInput(_("Distance to projection: %.1f mm") % distance)

        if mode == ProbeCameraMode.FREE:
            self.focus = None
        else:
            self._follow(position, mode)
        self.renderer.ResetCameraClippingRange()

    def _follow(self, position, mode):
        # Smooth only the camera, with the same response at different tracker rates.
        now = monotonic()
        if self.focus is None:
            self.focus = position.copy()
        else:
            weight = 1 - np.exp(-(now - self.last_update) / 0.08)
            self.focus += weight * (position - self.focus)
        self.last_update = now

        cam = self.renderer.GetActiveCamera()
        radial = self.focus - self.center
        length = np.linalg.norm(radial)
        if length < 1e-6:
            return
        radial /= length
        side = np.cross(cam.GetViewUp(), radial)
        if np.linalg.norm(side) < 1e-6:
            side = np.cross(np.eye(3)[np.argmin(abs(radial))], radial)
        side /= np.linalg.norm(side)
        angle = np.radians(60) if mode == ProbeCameraMode.OBLIQUE else 0
        direction = np.cos(angle) * radial + np.sin(angle) * side
        cam.SetPosition(self.focus + cam.GetDistance() * direction)
        cam.SetFocalPoint(self.focus)
        cam.SetViewUp(np.cross(radial, side))
