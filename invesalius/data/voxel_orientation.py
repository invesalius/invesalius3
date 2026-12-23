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
"""
Anatomical orientation of the image matrix.

Axis codes describe Slice().matrix, whose axes are [z, y, x], with one letter per axis: the
direction in which the index increases (L/R: left/right, A/P: anterior/posterior, S/I:
superior/inferior). For instance, an axial DICOM is "SAL" and a NIfTI is "SPR". The two differ
by a half turn around z, so code that depends on the patient's sides must not assume either.
"""

from collections.abc import Sequence

import nibabel as nib
import numpy as np

import invesalius.constants as const

# Axis codes of images imported with others_reader.ReadOthers + imagedata_utils.img2memmap
NIFTI_AXCODES = "SPR"

# RAS+ volume in [z, y, x] order
RAS_ZYX_AXCODES = "SAR"

# What the direction labels (R, L, A, P) in the slice viewers assume
VIEWER_AXCODES = {const.AXIAL: "SAL", const.CORONAL: "SPR", const.SAGITAL: "SPR"}


def _to_ornt(axcodes: str) -> np.ndarray:
    return nib.orientations.axcodes2ornt(tuple(axcodes))


def is_valid(axcodes) -> bool:
    """True if axcodes has one direction for each one of the three patient axes."""
    return (
        isinstance(axcodes, str)
        and len(axcodes) == 3
        and all(sum(code in pair for code in axcodes) == 1 for pair in ("LR", "PA", "IS"))
    )


def from_dicom(
    image_orientation: Sequence[float],
    orientation_label: str,
    slice_direction: Sequence[float] | None = None,
) -> str | None:
    """
    Axis codes of the matrix imagedata_utils.dcm2memmap creates from a DICOM series.

    :param image_orientation: Image Orientation (Patient), row and column directions in LPS.
    :param orientation_label: "AXIAL", "CORONAL" or "SAGITTAL".
    :param slice_direction: from the first to the last file, in LPS. Defaults to the slice
        normal, which is how the files are sorted.
    :return: the axis codes, or None if the header does not agree with orientation_label.
    """
    try:
        row, col = np.reshape(np.asarray(image_orientation, dtype=float), (2, 3))
    except (TypeError, ValueError):
        return None

    normal = np.cross(row, col)
    plane = ("SAGITTAL", "CORONAL", "AXIAL")[int(np.argmax(np.abs(normal)))]
    if not np.any(normal) or plane != orientation_label:
        return None

    if slice_direction is not None and np.dot(slice_direction, normal) < 0:
        normal = -normal

    # dcm2memmap flips the image rows and, in coronal, also the order of the slices
    if plane == "AXIAL":
        zyx = normal, -col, row
    elif plane == "CORONAL":
        zyx = -col, -normal, row
    else:
        zyx = -col, row, normal

    affine = np.eye(4)
    affine[:3, :3] = np.transpose(zyx) * [[-1], [-1], [1]]  # LPS to RAS
    return "".join(nib.aff2axcodes(affine))


def of_project(project) -> str:
    """
    Axis codes of the project's matrix. When they are unknown (bitmaps, plugins and projects
    saved by older versions) use the ones the viewers assume, so that results agree with the
    direction labels the user sees.
    """
    axcodes = getattr(project, "matrix_axcodes", None)
    if is_valid(axcodes):
        return axcodes
    return VIEWER_AXCODES.get(project.original_orientation, VIEWER_AXCODES[const.AXIAL])


def flip(axcodes: str, axis: int) -> str:
    """Axis codes after inverting one axis of the matrix."""
    opposite = dict(zip("LRPAIS", "RLAPSI"))
    return axcodes[:axis] + opposite[axcodes[axis]] + axcodes[axis + 1 :]


def swap(axcodes: str, axis0: int, axis1: int) -> str:
    """Axis codes after swapping two axes of the matrix."""
    codes = list(axcodes)
    codes[axis0], codes[axis1] = codes[axis1], codes[axis0]
    return "".join(codes)


def rotate(axcodes: str, rotation: np.ndarray) -> str:
    """
    Closest axis codes after resampling the matrix so that new[p] = old[rotation @ p].

    :param rotation: 3x3 rotation matrix, in [z, y, x] order.
    """
    affine = np.eye(4)
    ornt = _to_ornt(axcodes)
    directions = np.zeros((3, 3))
    for axis, (world_axis, sign) in enumerate(ornt):
        directions[int(world_axis), axis] = sign
    affine[:3, :3] = directions @ rotation
    return "".join(nib.aff2axcodes(affine))


def reorient(volume: np.ndarray, source: str, target: str) -> np.ndarray:
    """View of volume with its axes flipped and transposed from source to target codes."""
    transform = nib.orientations.ornt_transform(_to_ornt(source), _to_ornt(target))
    return nib.orientations.apply_orientation(volume, transform)


def reorient_spacing(spacing: Sequence[float], source: str, target: str) -> tuple:
    """Same as reorient, for a spacing given in the same axis order as the volume."""
    transform = nib.orientations.ornt_transform(_to_ornt(source), _to_ornt(target))
    result = [0.0] * 3
    for value, (axis, _flip) in zip(spacing, transform):
        result[int(axis)] = value
    return tuple(result)
