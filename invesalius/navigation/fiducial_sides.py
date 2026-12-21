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

"""Check image landmarks in scanner RAS without changing their positions."""

from enum import Enum, auto

import numpy as np
from numpy.linalg import LinAlgError, cond, norm


class EarCheck(Enum):
    PENDING = auto()
    CONSISTENT = auto()
    REVERSED = auto()
    PLACEMENT = auto()
    AMBIGUOUS = auto()
    NO_ORIENTATION = auto()

    @property
    def needs_review(self):
        return self in (EarCheck.REVERSED, EarCheck.PLACEMENT)


def ear_order(fiducials, image_to_ras):
    """RAS +X points to the patient's right. Compare offsets, independent of origin."""
    points = np.asarray(fiducials, dtype=float)
    if points.shape != (3, 3):
        return EarCheck.PLACEMENT
    left, right, nasion = points
    if not np.isfinite(points[:2]).all():
        return EarCheck.PENDING
    if np.array_equal(left, right):
        return EarCheck.PLACEMENT

    basis = scanner_basis(image_to_ras)
    if basis is None:
        return EarCheck.NO_ORIENTATION

    span = basis @ (right - left)
    length = norm(span)
    if not np.isfinite(length) or length < 1e-6:
        return EarCheck.PLACEMENT
    # Avoid declaring a swap when head orientation is ambiguous.
    if abs(span[0]) < 0.5 * length:
        return EarCheck.AMBIGUOUS
    if np.isfinite(nasion).all():
        front = basis @ (nasion - left)
        normal = np.cross(span, front)
        magnitude = norm(normal)
        # The nasion should project between the ears along the ear axis.
        if magnitude < 1e-6 or not 0 < front @ span < length * length:
            return EarCheck.PLACEMENT
        if abs(normal[2]) < 0.5 * magnitude or span[0] * normal[2] <= 0:
            return EarCheck.AMBIGUOUS
    return EarCheck.REVERSED if span[0] < 0 else EarCheck.CONSISTENT


def check_image_ears(fiducials):
    points = np.asarray(fiducials, dtype=float)
    if points.shape == (3, 3) and not np.isfinite(points[:2]).all():
        return EarCheck.PENDING
    return ear_order(points, scanner_affine())


def scanner_affine():
    """Use the MRI exporter's image coordinates, including the image Y flip."""
    try:
        from invesalius.data.eeg import EEGMontage

        return EEGMontage._image_to_scanner_ras_matrix()
    except (
        ImportError,
        AttributeError,
        IndexError,
        ValueError,
        TypeError,
        RuntimeError,
        LinAlgError,
    ):
        return None


def scanner_basis(image_to_ras):
    affine = np.asarray(image_to_ras, dtype=float)
    if affine.shape != (4, 4) or not np.isfinite(affine).all():
        return None
    basis = affine[:3, :3]
    try:
        if cond(basis) > 1e5:
            return None
    except LinAlgError:
        return None
    return basis
