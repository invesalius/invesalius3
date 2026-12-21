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

"""Optional guidance for scalp digitization. Region boundaries are heuristic.

All input points and the selected surface use VTK coordinates (mm). Labels
are assigned before ICP and stay fixed throughout a fit.
"""

from dataclasses import dataclass
from functools import cached_property

import numpy as np
from vtkmodules.util.numpy_support import numpy_to_vtk, vtk_to_numpy
from vtkmodules.vtkCommonCore import vtkLookupTable
from vtkmodules.vtkCommonDataModel import vtkPolyData

from invesalius.navigation.fiducial_sides import scanner_basis

# Forehead, L/R temporal, L/R parietal, occiput, vertex.
GOALS = np.array([8, 6, 6, 5, 5, 8, 6])
OTHER = len(GOALS)
# Muted surface colors to distinguish the overlay from point glyphs.
PALETTE = ((0.82, 0.37, 0.35), (0.95, 0.73, 0.23), (0.26, 0.68, 0.46))
NEUTRAL = (0.62, 0.65, 0.69)
NEXT = (0.13, 0.79, 0.94)


@dataclass(frozen=True)
class Coverage:
    counts: np.ndarray
    goals: np.ndarray

    @property
    def credited(self):
        return int(np.minimum(self.counts, self.goals).sum())

    @property
    def progress(self):
        return int(100 * self.credited / max(1, self.goals.sum()))

    @cached_property
    def next_region(self):
        remaining = np.flatnonzero(self.counts < self.goals)
        # Lowest completion fraction first, then largest quota.
        return min(
            remaining, key=lambda i: (self.counts[i] / self.goals[i], -self.goals[i]), default=None
        )

    def color(self, i):
        if i == OTHER or not self.goals[i]:
            return NEUTRAL
        if i == self.next_region:
            return NEXT
        if not self.counts[i]:
            return PALETTE[0]
        return PALETTE[2 if self.counts[i] >= self.goals[i] else 1]


def coverage(labels, available):
    goals = np.where(available, GOALS, 0)
    return Coverage(np.bincount(labels, minlength=OTHER + 1)[:OTHER], goals)


class HeadRegions:
    """Subject-relative sectors around the ear midpoint, oriented toward the nasion."""

    def __init__(self, landmarks, vtk_to_ras=None, *, crown=None):
        points = np.asarray(landmarks, dtype=float)
        if points.shape != (3, 3) or not np.isfinite(points).all():
            raise ValueError("Invalid scalp landmarks.")
        left, right, nasion = points
        self.origin = (left + right) / 2
        lateral = right - left
        self.radius = np.linalg.norm(lateral) / 2
        if self.radius < 1e-6:
            raise ValueError("Ear landmarks coincide.")
        lateral /= 2 * self.radius
        front = nasion - self.origin
        front -= (front @ lateral) * lateral
        self.length = np.linalg.norm(front)
        if self.length < 0.25 * self.radius:
            raise ValueError("The nasion is too close to the ear axis.")
        front /= self.length
        # Scanner RAS is right handed. VTK data may have been reflected.
        normal = np.cross(lateral, front)
        if crown is not None:
            height = (np.asarray(crown) - self.origin) @ normal
            if not np.isfinite(height) or abs(height) < 0.6 * self.radius:
                raise ValueError("Place the probe at the vertex, above the ear plane.")
            up = normal * np.sign(height)
        else:
            basis = scanner_basis(vtk_to_ras)
            if basis is None:
                raise ValueError("No reliable MRI orientation. Set the vertex with the probe.")
            up = normal * np.sign(np.linalg.det(basis))
        self.axes = np.column_stack((lateral, front, up))

    def classify(self, points):
        """Return one label per surface location. Gray areas are outside the plan."""
        xyz = (np.asarray(points) - self.origin) @ self.axes
        x, y, z = xyz.T
        # Angles in a head frame normalized for the ear span and facial depth.
        azimuth = np.abs(np.degrees(np.arctan2(x / self.radius, y / self.length)))
        elevation = np.degrees(np.arctan2(z, np.hypot(x, y)))
        labels = np.full(len(x), OTHER, dtype=np.uint8)
        scalp = (z >= -0.12 * self.radius) & (np.linalg.norm(xyz, axis=1) >= self.radius * 0.45)
        labels[scalp & (azimuth >= 135)] = 5
        side = scalp & (azimuth >= 45) & (azimuth < 135)
        labels[side] = (1 + (x > 0) + 2 * (elevation >= 32))[side]
        labels[scalp & (azimuth < 45) & (z >= 0.20 * self.radius)] = 0
        labels[scalp & (elevation >= 63)] = 6
        return labels


class RegionOverlay:
    """Keep the project mesh and its existing scalars untouched."""

    def __init__(self, mesh, regions):
        self.regions = regions
        self.mesh = vtkPolyData()
        self.mesh.ShallowCopy(mesh)
        labels = regions.classify(vtk_to_numpy(mesh.GetPoints().GetData()))
        self.available = np.bincount(labels, minlength=OTHER + 1)[:OTHER] > 0
        if not self.available.any():
            raise ValueError("No scalp regions found. Check the surface and landmarks.")
        scalars = numpy_to_vtk(labels, deep=True)
        scalars.SetName("Refine regions")
        self.mesh.GetPointData().SetScalars(scalars)
        self.table = vtkLookupTable()
        self.table.SetNumberOfTableValues(OTHER + 1)
        self.table.SetTableRange(0, OTHER)
        self.table.Build()

    def update(self, mapper, state):
        for i in range(OTHER + 1):
            self.table.SetTableValue(i, *state.color(i), 1.0)
        mapper.SetInputData(self.mesh)
        mapper.SetScalarModeToUsePointData()
        mapper.SetColorModeToMapScalars()
        mapper.SetLookupTable(self.table)
        mapper.UseLookupTableScalarRangeOn()
        mapper.ScalarVisibilityOn()
