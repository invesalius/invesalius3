import os
from enum import IntEnum
from time import monotonic

import numpy as np
import vtk

import invesalius.data.vtk_utils as vtku
from invesalius import inv_paths
from invesalius.data.actor_factory import ActorFactory
from invesalius.i18n import tr as _
from invesalius.pubsub import pub as Publisher


class ProbeVisualizer:
    """
    A class for visualizing probe in the volume viewer.
    """

    probe_path = os.path.join(inv_paths.OBJ_DIR, "stylus.stl")

    def __init__(self, renderer):
        self.renderers = [renderer]
        self.require_tracking = False

        self.probe_actor = None
        self.show_probe = False
        self.is_navigating = False

        self.AddProbeActor(self.probe_path)
        self.__bind_events()

    def __bind_events(self):
        Publisher.subscribe(self.ShowProbe, "Show probe in viewer volume")
        Publisher.subscribe(self.OnNavigationStatus, "Navigation status")

    def dispose(self):
        Publisher.unsubscribe_owner(self)
        self.RemoveProbeActor()
        self.renderers.clear()

    def add_renderer(self, renderer):
        if renderer not in self.renderers:
            self.renderers.append(renderer)
            if self.probe_actor is not None:
                renderer.AddActor(self.probe_actor)

    def remove_renderer(self, renderer):
        if renderer in self.renderers:
            if self.probe_actor is not None:
                renderer.RemoveActor(self.probe_actor)
            self.renderers.remove(renderer)

    def OnNavigationStatus(self, nav_status, vis_status):
        self.is_navigating = nav_status
        if not nav_status and self.require_tracking:
            self.probe_actor.VisibilityOff()

    def ShowProbe(self, state):
        self.show_probe = state

        if self.probe_actor:
            self.probe_actor.SetVisibility(state and not self.require_tracking)
            if not self.is_navigating:
                Publisher.sendMessage("Render volume viewer")

    def AddProbeActor(self, probe_path):
        self.RemoveProbeActor()
        self.probe_actor = self.create_actor(probe_path)
        for renderer in self.renderers:
            renderer.AddActor(self.probe_actor)

    @staticmethod
    def create_actor(probe_path=probe_path):
        vtk_colors = vtk.vtkNamedColors()
        obj_polydata = vtku.CreateObjectPolyData(probe_path)

        # This rotation is done so that the probe visibility icon in viewer_volume doesn"t need to be rotated
        transform = vtk.vtkTransform()
        transform.RotateZ(-150)

        transform_filt = vtk.vtkTransformPolyDataFilter()
        transform_filt.SetTransform(transform)
        transform_filt.SetInputData(obj_polydata)
        transform_filt.Update()

        obj_mapper = vtk.vtkPolyDataMapper()
        obj_mapper.SetInputData(transform_filt.GetOutput())
        obj_mapper.ScalarVisibilityOff()

        probe_actor = vtk.vtkActor()
        probe_actor.SetMapper(obj_mapper)
        probe_actor.GetProperty().SetAmbientColor(vtk_colors.GetColor3d("GhostWhite"))
        probe_actor.GetProperty().SetSpecular(30)
        probe_actor.GetProperty().SetSpecularPower(80)
        probe_actor.GetProperty().SetOpacity(1.0)
        probe_actor.SetVisibility(0)

        return probe_actor

    def RemoveProbeActor(self):
        if self.probe_actor is not None:
            for renderer in self.renderers:
                renderer.RemoveActor(self.probe_actor)
            self.probe_actor = None

    def UpdateProbePose(self, m_img, coord, probe_visible, head_visible):
        tracked = probe_visible and head_visible and m_img is not None and np.isfinite(m_img).all()
        if self.require_tracking:
            tracked = self.is_navigating and self.show_probe and tracked
            self.probe_actor.SetVisibility(bool(tracked))
        if not tracked:
            return None
        pose = m_img.copy()
        pose[1, 3] *= -1
        self.probe_actor.SetUserMatrix(vtku.numpy_to_vtkMatrix4x4(pose))
        return pose[:3, 3]


class ProbeCameraMode(IntEnum):
    FOLLOW = 0
    OBLIQUE = 1
    FREE = 2


class ProbeGuidance:
    """Live scalp guidance in VTK millimeters."""

    def __init__(self, renderer):
        self.renderer = renderer
        self.surface_mtime = None
        self.focus = None
        self.tip = ActorFactory().CreateBall((0, 0, 0), colour=(1, 1, 1), size=2)
        self.tip.GetProperty().LightingOff()

        self.line = vtk.vtkLineSource()
        self.ring = vtk.vtkRegularPolygonSource()
        self.ring.GeneratePolygonOff()
        self.ring.SetRadius(4.5)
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
        self.distance.SetPosition(0.025, 0.96)
        text = self.distance.GetTextProperty()
        text.SetJustificationToLeft()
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

    def update(self, position, surface, projected, mode=ProbeCameraMode.OBLIQUE, *, normal=None):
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
        focus = position
        if projected is not None:
            offset = position - projected
            distance = np.linalg.norm(offset)
            focus = position - 0.5 * offset
            self.line.SetPoint1(position)
            self.line.SetPoint2(projected)
            self.ring.SetCenter(projected)
            self.ring.SetNormal(normal if normal is not None else projected - self.center)
            self.distance.SetInput(_("Distance to projection: %.1f mm") % distance)

        if mode == ProbeCameraMode.FREE:
            self.focus = None
        else:
            self._follow(focus, mode, normal)
        self.renderer.ResetCameraClippingRange()

    def _follow(self, position, mode, normal):
        # Smooth only the camera, with the same response at different tracker rates.
        now = monotonic()
        if self.focus is None:
            self.focus = position.copy()
            self.side = np.array([0.0, -1.0, 0.0])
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
        up = np.array([0.0, 0.0, 1.0])
        direction = radial
        if mode == ProbeCameraMode.OBLIQUE:
            side = np.cross(up, radial)
            # Keep the same viewing side when crossing the crown.
            horizontal = np.linalg.norm(side)
            if horizontal > 0.15:
                self.side = (side if side @ self.side >= 0 else -side) / horizontal
            # Equal radial and lateral components give a 45-degree view.
            direction = radial + self.side
            if normal is not None:
                # Turn toward the surface normal when the projection would be seen edge-on.
                direction += max(0, 1 - direction @ normal) * np.asarray(normal)
            direction /= np.linalg.norm(direction)
        cam.SetPosition(self.focus + cam.GetDistance() * direction)
        cam.SetFocalPoint(self.focus)
        cam.SetViewUp(up if abs(direction[2]) < 0.999 else (0, 1, 0))


"""
Code used to shrink and align old stylus.stl file. 
May be useful for aligning other stl files into VTK in the future.
This computes the main axes of the object and position of the tip
then rotates and translates to align with vtk axes 

    import numpy as np

    import invesalius.data.coordinates as dco
    import invesalius.constants as const
    import invesalius.data.polydata_utils as pu

    obj_polydata = vtku.CreateObjectPolyData(probe_path) # STL file to be aligned
    #Shrink object
    scale_factor = 0.1
    shrink_transform = vtk.vtkTransform()
    shrink_transform.Scale(scale_factor, scale_factor, scale_factor)

    shrink_transform_filt = vtk.vtkTransformPolyDataFilter()
    shrink_transform_filt.SetTransform(shrink_transform)
    shrink_transform_filt.SetInputData(obj_polydata)
    shrink_transform_filt.Update()

    obj_polydata = shrink_transform_filt.GetOutput() #replace original with shrunk

    # Rotate to align obj_axes and translate tip to origin
    obj_axes, tip = self.__calculate_pca(obj_polydata)

    obj_to_vtk = np.linalg.inv(obj_axes) 
    rotation = vtk.vtkMatrix4x4() 
    rotation.SetElement(3, 3, 1) #affine transformation: last row is [0 0 0 1]
    for i in range(3): # copy obj_to_vtk to vtk_matrix
        for j in range(3):
            rotation.SetElement(i, j, obj_to_vtk[i, j])
            rotation.SetElement(3, j, 0) #last column
        rotation.SetElement(i, 3, 0) # last row

    transform = vtk.vtkTransform()
    transform.Translate(-obj_to_vtk@tip) #change to vtk basis before translating
    transform.Concatenate(rotation)

    transform_filt = vtk.vtkTransformPolyDataFilter()
    transform_filt.SetTransform(transform)
    transform_filt.SetInputData(obj_polydata)
    transform_filt.Update()

    # Write the aligned object into a new STL file
    output_path = os.path.join(inv_paths.OBJ_DIR, "stylus2.stl")
    stl_writer = vtk.vtkSTLWriter()
    stl_writer.SetFileTypeToBinary()
    stl_writer.SetFileName(output_path)
    stl_writer.SetInputData(transform_filt.GetOutput())
    stl_writer.Write()

    # Helper function
    def __calculate_pca(self, polydata): 
        #Calculate 3 principal axes of object from vtk polydata with principal component analysis.
        #Returns the object axes in the desired xyz-order in a 3x3 matrix:
        #    x-column: Secondary axis (lateral axis of object)
        #    y-column: Principal axis (longitudinal axis of object)
        #    z-column: Tertiary axis (normal to object)
        #Google aircraft axes for analogue

        points = np.array(polydata.GetPoints().GetData())

        # Center the points
        centroid = np.mean(points, axis=0)
        centered_points = points - centroid

        # Perform PCA
        covariance_matrix = np.cov(centered_points, rowvar=False)
        eigenvalues, eigenvectors = np.linalg.eigh(covariance_matrix)
        #eigh returns vectors in ascending order (ie. principal axis is the last one)
        
        # Permute, so that y-column is the principal axis and x-column secondary axis
        eigenvectors[:, [0, 1, 2]] = eigenvectors[:, [1, 2, 0]]
        
        # the tip is the point furthest along principal axis 
        # for another STL object tip could be in opposite direction so would use argmin instead
        tip = points[np.argmax(np.dot(centered_points, eigenvectors[:,1]))]
        return eigenvectors, tip
"""
