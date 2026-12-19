import numpy as np
from vtkmodules.util.numpy_support import numpy_to_vtk, vtk_to_numpy
from vtkmodules.vtkCommonDataModel import vtkPolyData
from vtkmodules.vtkRenderingCore import vtkColorTransferFunction

from invesalius import constants as const
from invesalius.data.cortical_projection import CorticalProjection
from invesalius.data.fmri import percent_change
from invesalius.data.visualization.surface_map_visualizer import SurfaceMap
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

    def start(self, surface, token):
        task = self.task
        polydata = vtkPolyData()
        polydata.CopyStructure(surface.polydata)
        points = vtk_to_numpy(polydata.GetPoints().GetData())
        world, _, _ = task.slc.get_world_to_invesalius_vtk_affine(inverse=True)
        to_voxel = np.linalg.solve(task.series.image.affine, world)
        self.projection = CorticalProjection(task.series.image.shape[:3], points, to_voxel)
        self.mean = (
            self.projection.sample(task.series.mean) if task.series.mean is not None else None
        )
        self.scalars = numpy_to_vtk(np.zeros(len(points), dtype=np.float32), deep=True)
        polydata.GetPointData().SetScalars(self.scalars)
        self.token = token
        self.surface_map = SurfaceMap(
            polydata, vtkColorTransferFunction(), (0, 1), self.name, "a.u."
        )
        self.set_colors()
        self.update()

    def stop(self):
        self.token = self.projection = self.surface_map = self.scalars = self.mean = None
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
