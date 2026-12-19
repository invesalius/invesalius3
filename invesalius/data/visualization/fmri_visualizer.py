import nibabel as nib
import numpy as np
from vtkmodules.util.numpy_support import numpy_to_vtk, vtk_to_numpy
from vtkmodules.vtkCommonDataModel import vtkPolyData
from vtkmodules.vtkRenderingCore import vtkColorTransferFunction

from invesalius import constants as const
from invesalius.data.cortical_projection import CorticalProjection, FreeSurferCortex
from invesalius.data.fmri import percent_change
from invesalius.data.visualization.surface_map_visualizer import (
    ColorBar,
    SurfaceMap,
    cortical_polydata,
)
from invesalius.data.visualization.surface_painting_visualizer import SurfacePainting
from invesalius.project import Project
from invesalius.pubsub import pub as Publisher


class FMRIMode:
    name = "fMRI"
    requires_navigation = False

    def __init__(self, task):
        self.task = task
        self.painting = SurfacePainting()
        self.token = None
        self.cortex = None
        self.view = "brain"
        self.projection = None
        self.available = False
        self.painting.register(self)
        Publisher.subscribe(self.brain_changed, "Brain surface changed")

    def default_surface(self):
        return Project().GetBrainSurface()

    def supports_surface(self, surface):
        return surface is self.default_surface() and not surface.peel_only

    def brain_changed(self, previous, surface):
        if self.token is not None:
            self.painting.stop(self.name)
        self.view = "brain"

    def load_cortex(self, directory):
        cortex = FreeSurferCortex(directory)
        projection = cortex.project(self.task.series.image)
        if self.default_surface() is None:
            Publisher.sendMessage(
                "Create surface from polydata",
                polydata=cortical_polydata(cortex.points["pial"], cortex.triangles),
                name="Brain",
                colour=(0.8, 0.8, 0.8),
                anatomical_role="brain",
            )
            Publisher.sendMessage("Repopulate surfaces")
        self.require_brain()
        self.painting.stop(self.name)
        self.cortex = cortex
        self.projection = projection
        self.view = "pial"
        self.painting.select(self.default_surface(), self.name)

    def require_brain(self):
        surface = self.default_surface()
        if surface is None or self not in self.painting.available_modes(surface):
            raise ValueError(
                "Assign a paintable cortical surface as Brain or load FreeSurfer anatomy."
            )
        return surface

    def select_view(self, view):
        if not view:
            self.painting.stop(self.name)
            return
        surface = self.require_brain()
        if self.token is not None and "brain" not in (view, self.view):
            polydata = self.cortical_mesh(view)
            polydata.GetPointData().SetScalars(self.scalars)
            self.surface_map.polydata = polydata
            self.view = view
            self.painting.update(self.name, self.token, self.surface_map)
            return
        self.painting.stop(self.name)
        self.view = view
        self.painting.select(surface, self.name)

    def cortical_mesh(self, view):
        cortex = self.cortex
        inflated = view == "inflated"
        mesh = cortical_polydata(
            cortex.points[view], cortex.triangles, cortex.hemispheres if inflated else None
        )
        if inflated:
            affine, _, _ = self.task.slc.get_world_to_invesalius_vtk_affine()
            positions = numpy_to_vtk(
                nib.affines.apply_affine(affine, cortex.points["mid"]), deep=True
            )
            positions.SetName("AnatomicalPosition")
            mesh.GetPointData().AddArray(positions)
        return mesh

    def start(self, surface, token):
        task = self.task
        image = task.series.image
        if self.view == "brain":
            polydata = vtkPolyData()
            polydata.CopyStructure(surface.polydata)
            points = vtk_to_numpy(polydata.GetPoints().GetData())
            world, _, _ = task.slc.get_world_to_invesalius_vtk_affine(inverse=True)
            to_voxel = np.linalg.solve(image.affine, world)
            self.projection = CorticalProjection(image.shape[:3], points, to_voxel)
        else:
            polydata = self.cortical_mesh(self.view)
            if self.projection is None:
                self.projection = self.cortex.project(image)
        self.mean = (
            self.projection.sample(task.series.mean) if task.series.mean is not None else None
        )
        self.scalars = numpy_to_vtk(
            np.zeros(polydata.GetNumberOfPoints(), dtype=np.float32), deep=True
        )
        polydata.GetPointData().SetScalars(self.scalars)
        self.token = token
        self.surface_map = SurfaceMap(
            polydata,
            vtkColorTransferFunction(),
            (0, 1),
            self.name,
            "a.u.",
            color_bar=ColorBar(position=(0.82, 0.1), compact=False),
        )
        self.set_colors()
        self.update()
        task.sync_view()

    def stop(self):
        self.token = self.projection = self.surface_map = self.scalars = self.mean = None
        self.task.sync_view()
        if self.task.vertex is not None:
            self.task.reset_trace()
            Publisher.sendMessage("Update viewer timeline", owner=self.task)

    def set_colors(self):
        if self.token is None:
            return
        colors = self.task.slc.aux_matrices_colours["fmri"]
        lut = self.surface_map.lookup_table
        lut.RemoveAllPoints()
        gray = np.asarray(const.CORTEX_COLOR) / 255
        lut.SetNanColor(*gray)
        for i, value in enumerate(np.linspace(*self.task.series.value_range, 255), 1):
            r, g, b, a = colors[i]
            lut.AddRGBPoint(value, *(gray * (1 - a) + np.array([r, g, b]) * a))
        self.surface_map.scalar_range = lut.GetRange()
        self.surface_map.unit = "%" if self.task.series.percent else "a.u."

    def update(self):
        if self.token is None:
            return
        frame = self.task.slc.aux_slice_readers["fmri"].frame
        values = self.projection.sample(frame)
        if self.task.series.percent:
            values = percent_change(values, self.mean)
        vtk_to_numpy(self.scalars)[:] = values
        self.scalars.Modified()
        self.painting.update(self.name, self.token, self.surface_map)
