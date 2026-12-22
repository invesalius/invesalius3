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
import tempfile
import threading
import weakref
from typing import TYPE_CHECKING, Literal

import numpy as np
from vtkmodules.vtkCommonCore import vtkLookupTable
from vtkmodules.vtkImagingColor import vtkImageMapToWindowLevelColors
from vtkmodules.vtkImagingCore import (
    vtkImageBlend,
    vtkImageCast,
    vtkImageFlip,
    vtkImageMapToColors,
)
from vtkmodules.vtkInteractionWidgets import vtkImagePlaneWidget
from vtkmodules.vtkRenderingCore import (
    vtkColorTransferFunction,
    vtkWindowLevelLookupTable,
)

import invesalius.constants as const
import invesalius.data.converters as converters
import invesalius.data.filters as filters
import invesalius.data.imagedata_utils as iu
import invesalius.session as ses
import invesalius.style as st
import invesalius.utils as utils
import invesalius_rs as mips
import invesalius_rs as transforms
from invesalius.data import transformations
from invesalius.data.mask import Mask
from invesalius.i18n import tr as _
from invesalius.project import Project
from invesalius.pubsub import pub as Publisher

if TYPE_CHECKING:
    from vtkmodules.vtkCommonDataModel import vtkImageData
    from vtkmodules.vtkCommonMath import vtkMatrix4x4

OTHER = 0
PLIST = 1
WIDGET = 2


class SliceBuffer:
    """
    This class is used as buffer that mantains the vtkImageData and numpy array
    from actual slices from each orientation.
    """

    def __init__(self):
        self.index: int = -1
        self.image: np.ndarray | None = None
        self.mask: np.ndarray | None = None
        self.vtk_image: vtkImageData | None = None
        self.vtk_mask: vtkImageData | None = None

    def discard_vtk_mask(self) -> None:
        self.vtk_mask = None

    def discard_vtk_image(self) -> None:
        self.vtk_image = None

    def discard_mask(self) -> None:
        self.mask = None

    def discard_image(self) -> None:
        self.image = None

    def discard_buffer(self) -> None:
        self.index = -1
        self.image = None
        self.mask = None
        self.vtk_image = None
        self.vtk_mask = None


# Only one slice will be initialized per time (despite several viewers
# show it from distinct perspectives).
# Therefore, we use Singleton design pattern for implementing it.
class Slice(metaclass=utils.Singleton):
    def __init__(self):
        self.selected_mask_indices = []
        self._matrix_filename = ""
        self.current_mask: Mask | None = None
        self.blend_filter = None
        self.histogram: np.ndarray | None = None
        self._matrix: np.ndarray | None = None
        self._colour_range: tuple[weakref.ReferenceType[np.ndarray], np.ndarray] | None = None
        self._affine: np.ndarray = np.identity(4)
        self._n_tracts: int = 0
        self._tracker = None
        self.aux_matrices: dict[str, np.ndarray] = {}
        self.aux_matrices_colours: dict[str, dict[int | float, tuple[float, float, float]]] = {}
        self.state = const.STATE_DEFAULT

        self.to_show_aux = ""

        self._type_projection = const.PROJECTION_NORMAL
        self.n_border = const.PROJECTION_BORDER_SIZE

        self.interp_method = 2

        self._spacing = (1.0, 1.0, 1.0)
        self.center = [0, 0, 0]

        self.q_orientation = np.array((1, 0, 0, 0))

        self.number_of_colours = 256
        self.saturation_range = (0, 0)
        self.hue_range = (0, 0)
        self.value_range = (0, 1)

        self.buffer_slices = {
            "AXIAL": SliceBuffer(),
            "CORONAL": SliceBuffer(),
            "SAGITAL": SliceBuffer(),
        }

        self.num_gradient = 0
        self.interaction_style = st.StyleStateManager()

        self.values = None
        self.nodes = None
        self.current_image_label = "original"

        self.from_ = OTHER
        self.__bind_events()
        self.opacity: float = 0.8

    @property
    def matrix(self) -> np.ndarray | None:
        from invesalius.project import Project

        if hasattr(self, "current_image_label") and self.current_image_label != "original":
            proj = Project()
            for label, mat in proj.image_versions:
                if label == self.current_image_label:
                    return mat
        return self._matrix

    @property
    def matrix_filename(self) -> str:
        from invesalius.project import Project

        if hasattr(self, "current_image_label") and self.current_image_label != "original":
            proj = Project()
            for label, mat in proj.image_versions:
                if label == self.current_image_label:
                    if hasattr(mat, "filename"):
                        return mat.filename
        return self._matrix_filename

    @matrix_filename.setter
    def matrix_filename(self, value: str) -> None:
        self._matrix_filename = value

    @matrix.setter
    def matrix(self, value: np.ndarray) -> None:
        # Don't overwrite the original CT image if we're just switching to a filtered version
        from invesalius.project import Project

        proj = Project()
        is_filtered = False
        for lbl, mat in proj.image_versions:
            if mat is value and lbl != "original":
                is_filtered = True
                break

        if not is_filtered and not getattr(self, "_is_filtering", False):
            self._matrix = value

        i, e = value.min(), value.max()
        self._colour_range = weakref.ref(value), np.array((i, e))
        r = int(e) - int(i)
        self.histogram = np.histogram(value, r, (i, e))[0]
        self.center = [(s * d / 2.0) for (d, s) in zip(value.shape[::-1], self.spacing)]

    @property
    def spacing(self) -> tuple[float, float, float]:
        return self._spacing

    @spacing.setter
    def spacing(self, value: tuple[float, float, float]) -> None:
        self._spacing = value
        self.center = [(s * d / 2.0) for (d, s) in zip(self.matrix.shape[::-1], self.spacing)]

    @property
    def affine(self) -> np.ndarray:
        return self._affine

    @affine.setter
    def affine(self, value: np.ndarray) -> None:
        self._affine = value

    @property
    def n_tracts(self) -> int:
        return self._n_tracts

    @n_tracts.setter
    def n_tracts(self, value: int) -> None:
        self._n_tracts = value

    @property
    def tracker(self):
        return self._tracker

    @tracker.setter
    def tracker(self, value):
        self._tracker = value

    def __bind_events(self) -> None:
        # General slice control
        Publisher.subscribe(self.CreateSurfaceFromIndex, "Create surface from index")
        Publisher.subscribe(self.CreateSurfacesForAllMasks, "Create surfaces for all masks")
        # Mask control
        Publisher.subscribe(self.__add_mask_thresh, "Create new mask")
        Publisher.subscribe(self.__select_current_mask, "Change mask selected")
        # Mask properties
        Publisher.subscribe(
            self.__set_current_mask_edition_threshold, "Set edition threshold values"
        )
        Publisher.subscribe(self.__set_current_mask_threshold, "Set threshold values")
        Publisher.subscribe(
            self.__set_current_mask_threshold_actual_slice, "Changing threshold values"
        )
        Publisher.subscribe(self.__set_current_mask_colour, "Change mask colour")
        Publisher.subscribe(self.__set_mask_name, "Change mask name")
        Publisher.subscribe(self.__show_mask, "Show mask")
        Publisher.subscribe(self.__hide_current_mask, "Hide current mask")
        Publisher.subscribe(self.__show_current_mask, "Show current mask")
        Publisher.subscribe(self.__apply_image_filter, "Apply image filter")
        Publisher.subscribe(self.__switch_active_image, "Switch active image")
        Publisher.subscribe(self.__switch_active_image_by_label, "Switch active image by label")
        Publisher.subscribe(self.__bake_masks_for_image, "Bake masks for image")
        Publisher.subscribe(self.__clean_current_mask, "Clean current mask")

        Publisher.subscribe(self.__export_slice, "Export slice")
        Publisher.subscribe(self.__export_actual_mask, "Export actual mask")

        Publisher.subscribe(self.__set_current_mask_threshold_limits, "Update threshold limits")

        Publisher.subscribe(
            self.UpdateWindowLevelBackground, "Bright and contrast adjustment image"
        )

        Publisher.subscribe(
            self.UpdateColourTableBackground,
            "Change colour table from background image",
        )

        Publisher.subscribe(
            self.UpdateColourTableBackgroundPlist,
            "Change colour table from background image from plist",
        )

        Publisher.subscribe(
            self.UpdateColourTableBackgroundWidget,
            "Change colour table from background image from widget",
        )

        Publisher.subscribe(self._set_projection_type, "Set projection type")

        Publisher.subscribe(self._do_boolean_op, "Do boolean operation")

        Publisher.subscribe(self.OnExportMask, "Export mask to file")

        Publisher.subscribe(self.OnCloseProject, "Close project data")

        Publisher.subscribe(self.OnEnableStyle, "Enable style")
        Publisher.subscribe(self.OnDisableStyle, "Disable style")
        Publisher.subscribe(self.OnDisableActualStyle, "Disable actual style")

        Publisher.subscribe(self.OnRemoveMasks, "Remove masks")
        Publisher.subscribe(self.OnDuplicateMasks, "Duplicate masks")
        Publisher.subscribe(self.UpdateSlice3D, "Update slice 3D")

        Publisher.subscribe(self.on_select_all_masks_changed, "Select all masks changed")
        Publisher.subscribe(self.update_selected_masks, "Update selected masks list")

        Publisher.subscribe(self.OnFlipVolume, "Flip volume")
        Publisher.subscribe(self.OnSwapVolumeAxes, "Swap volume axes")

        Publisher.subscribe(self.__undo_edition, "Undo edition")
        Publisher.subscribe(self.__redo_edition, "Redo edition")

        Publisher.subscribe(self._fill_holes_auto, "Fill holes automatically")

        Publisher.subscribe(self._set_interpolation_method, "Set interpolation method")
        Publisher.subscribe(self.do_threshold_to_all_slices, "Appy threshold all slices")

    def GetMaxSliceNumber(self, orientation: str) -> int:
        shape: tuple[int, int, int] = self.matrix.shape

        # Because matrix indexing starts with 0 so the last slice is the shape
        # minu 1.
        if orientation == "AXIAL":
            return shape[0] - 1
        elif orientation == "CORONAL":
            return shape[1] - 1
        elif orientation == "SAGITAL":
            return shape[2] - 1
        raise ValueError(f"Invalid orientation: {orientation}")

    def discard_all_buffers(self) -> None:
        for buffer_ in self.buffer_slices.values():
            buffer_.discard_buffer()  # resets index=-1 + clears all image/mask caches

    def get_world_to_invesalius_vtk_affine(
        self, inverse: bool = False
    ) -> tuple[np.ndarray, "vtkMatrix4x4", float]:
        """
        Creates an affine matrix with img_shift adjustment and returns both the NumPy
        and VTK versions of the matrix, along with the img_shift value.

        Args:
            inverse (bool): If True, returns the inverse transformation matrix

        Returns:
            tuple: (adjusted_affine_numpy, adjusted_affine_vtk, img_shift)
                - adjusted_affine_numpy (np.ndarray): The 4x4 transformation matrix as NumPy array
                - adjusted_affine_vtk (vtkMatrix4x4): The same matrix in VTK format
                - img_shift (float): The calculated image shift value
        """
        from invesalius.data import vtk_utils

        # Try to get matrix shape from Project, or fallback to Slice's own matrix
        try:
            prj_data = Project()
            matrix_shape = tuple(prj_data.matrix_shape)
            spacing = tuple(prj_data.spacing)
        except AttributeError:
            matrix_shape = self.matrix.shape
            spacing = self.spacing

        img_shift = spacing[1] * (matrix_shape[1] - 1)
        adjusted_affine = self.affine.copy()
        adjusted_affine[1, -1] -= img_shift
        if inverse:
            adjusted_affine = np.linalg.inv(adjusted_affine)
        affine_vtk = vtk_utils.numpy_to_vtkMatrix4x4(adjusted_affine)

        return adjusted_affine, affine_vtk, img_shift

    def OnRemoveMasks(self, mask_indexes):
        proj = Project()
        for item in mask_indexes:
            # if the deleted mask is the current mask, cleans the current mask
            # and discard from buffer all datas related to mask.
            if self.current_mask is not None and item == self.current_mask.index:
                self.current_mask = None

                for buffer_ in self.buffer_slices.values():
                    buffer_.discard_vtk_mask()
                    buffer_.discard_mask()

                Publisher.sendMessage("Show mask", index=item, value=False)
                Publisher.sendMessage("Reload actual slice")
            proj.RemoveMask(item)

    def OnDuplicateMasks(self, mask_indexes):
        proj = Project()
        mask_dict = proj.mask_dict
        for index in mask_indexes:
            original_mask = mask_dict[index]
            # compute copy name
            name = original_mask.name
            names_list = [mask_dict[i].name for i in mask_dict.keys()]
            new_name = utils.next_copy_name(name, names_list)

            copy_mask = original_mask.copy(new_name)
            self._add_mask_into_proj(copy_mask)

    def OnEnableStyle(self, style):
        if style in const.SLICE_STYLES:
            new_state = self.interaction_style.AddState(style)
            Publisher.sendMessage("Set slice interaction style", style=new_state)
        self.state = style

    def OnDisableStyle(self, style):
        if style in const.SLICE_STYLES:
            new_state = self.interaction_style.RemoveState(style)
            Publisher.sendMessage("Set slice interaction style", style=new_state)

            if style == const.SLICE_STATE_EDITOR:
                Publisher.sendMessage("Set interactor default cursor")
            self.state = new_state

    def OnDisableActualStyle(self):
        actual_state = self.interaction_style.GetActualState()
        if actual_state != const.STATE_DEFAULT:
            new_state = self.interaction_style.RemoveState(actual_state)
            Publisher.sendMessage("Set slice interaction style", style=new_state)

            #  if (actual_state == const.SLICE_STATE_EDITOR):
            #  Publisher.sendMessage('Set interactor default cursor')
            self.state = new_state

    def OnCloseProject(self):
        self.CloseProject()

    def CloseProject(self):
        # Close and cleanup main matrix (if any)
        m = getattr(self, "_matrix", None)
        if m is not None:
            f = getattr(m, "filename", None)
            mm = getattr(m, "_mmap", None)
            try:
                if mm is not None:
                    mm.close()
            except Exception:
                pass
            self._matrix = None
            if f:
                try:
                    if os.path.exists(f):
                        os.remove(f)
                except OSError:
                    pass

        self.current_mask = None

        # Close and cleanup auxiliary matrices (if any)
        if getattr(self, "aux_matrices", None):
            for name, am in list(self.aux_matrices.items()):
                if am is None:
                    continue
                f = getattr(am, "filename", None)
                mm = getattr(am, "_mmap", None)
                try:
                    if mm is not None:
                        mm.close()
                except Exception:
                    pass
                if f:
                    try:
                        if os.path.exists(f):
                            os.remove(f)
                    except OSError:
                        pass
                self.aux_matrices[name] = None
            self.aux_matrices.clear()
        else:
            self.aux_matrices = {}

        # Reset other state
        self.values = None
        self.nodes = None
        self.from_ = OTHER
        self.state = const.STATE_DEFAULT

        self.number_of_colours = 256
        self.saturation_range = (0, 0)
        self.hue_range = (0, 0)
        self.value_range = (0, 1)

        ist = getattr(self, "interaction_style", None)
        if ist is not None:
            try:
                ist.Reset()
            except Exception:
                pass
        self.to_show_aux = ""

        Publisher.sendMessage("Select first item from slice menu")

    def __set_current_mask_threshold_limits(self, threshold_range):
        thresh_min = threshold_range[0]
        thresh_max = threshold_range[1]
        if self.current_mask:
            index = self.current_mask.index
            self.SetMaskEditionThreshold(index, (thresh_min, thresh_max))

    def __add_mask(self, mask_name):
        mask = self.create_new_mask(name=mask_name)
        self.SetMaskColour(mask.index, mask.colour)

    def __add_mask_thresh(self, mask_name, thresh, colour):
        # Pass the currently active image label so that any new mask created while
        # a filtered image is active is correctly linked to that filtered version.
        # Without this, subsequent masks always default to "Original" even when a
        # filtered image is displayed, causing thresholding to use the wrong data.
        derived_from = getattr(self, "current_image_label", "original")
        mask = self.create_new_mask(
            name=mask_name, threshold_range=thresh, colour=colour, derived_from=derived_from
        )
        self.SetMaskColour(mask.index, mask.colour)
        # self.SelectCurrentMask(mask.index) # This is already called by create_new_mask -> _add_mask_into_proj
        Publisher.sendMessage("Reload actual slice")

    def __select_current_mask(self, index):
        self.SelectCurrentMask(index)

    def __set_current_mask_edition_threshold(self, threshold_range):
        if self.current_mask:
            index = self.current_mask.index
            self.SetMaskEditionThreshold(index, threshold_range)

    def __set_current_mask_threshold(self, threshold_range):
        if self.current_mask is None:
            return
        proj = Project()
        index = proj.mask_dict.get_key(self.current_mask)
        self.num_gradient += 1
        self.current_mask.matrix[:] = 0
        self.current_mask.clear_history()

        if self.current_mask.auto_update_mask and self.current_mask.volume is not None:
            to_reload = True
            self.SetMaskThreshold(index, threshold_range, slice_number=None, orientation=None)
            self.discard_all_buffers()
            Publisher.sendMessage("Reload actual slice")
            self.current_mask.modified(all_volume=True)
            return

        to_reload = False
        if threshold_range != self.current_mask.threshold_range:
            for orientation in self.buffer_slices:
                self.buffer_slices[orientation].discard_vtk_mask()
                self.SetMaskThreshold(
                    index,
                    threshold_range,
                    self.buffer_slices[orientation].index,
                    orientation,
                )

        # TODO: merge this code with apply_slice_buffer_to_mask
        b_mask = self.buffer_slices["AXIAL"].mask
        if b_mask is not None:
            n = self.buffer_slices["AXIAL"].index + 1
            self.current_mask.matrix[n, 1:, 1:] = b_mask
            self.current_mask.matrix[n, 0, 0] = 1

        b_mask = self.buffer_slices["CORONAL"].mask
        if b_mask is not None:
            n = self.buffer_slices["CORONAL"].index + 1
            self.current_mask.matrix[1:, n, 1:] = b_mask
            self.current_mask.matrix[0, n, 0] = 1

        b_mask = self.buffer_slices["SAGITAL"].mask
        if b_mask is not None:
            n = self.buffer_slices["SAGITAL"].index + 1
            self.current_mask.matrix[1:, 1:, n] = b_mask
            self.current_mask.matrix[0, 0, n] = 1

        if to_reload:
            Publisher.sendMessage("Reload actual slice")
        self.current_mask.modified(all_volume=False)

    def __set_current_mask_threshold_actual_slice(self, threshold_range):
        if self.current_mask is None:
            return
        proj = Project()
        index = proj.mask_dict.get_key(self.current_mask)
        for orientation in self.buffer_slices:
            self.buffer_slices[orientation].discard_vtk_mask()
            self.SetMaskThreshold(
                index,
                threshold_range,
                self.buffer_slices[orientation].index,
                orientation,
            )
        self.num_gradient += 1

        Publisher.sendMessage("Reload actual slice")

    def __set_current_mask_colour(self, colour):
        # "if" is necessary because wx events are calling this before any mask
        # has been created
        if self.current_mask:
            colour_vtk = [c / 255.0 for c in colour]
            self.SetMaskColour(self.current_mask.index, colour_vtk)

    def __set_mask_name(self, index, name):
        self.SetMaskName(index, name)

    def __show_mask(self, index, value):
        # "if" is necessary because wx events are calling this before any mask
        # has been created
        if self.current_mask:
            self.ShowMask(index, value)
            if not value:
                Publisher.sendMessage("Select mask name in combo", index=-1)

            if self._type_projection != const.PROJECTION_NORMAL:
                self.SetTypeProjection(const.PROJECTION_NORMAL)
                Publisher.sendMessage("Reload actual slice")

    def __hide_current_mask(self):
        if self.current_mask:
            index = self.current_mask.index
            value = False
            Publisher.sendMessage("Show mask", index=index, value=value)

    def __show_current_mask(self):
        if self.current_mask:
            index = self.current_mask.index
            value = True
            Publisher.sendMessage("Show mask", index=index, value=value)

    def __clean_current_mask(self):
        if self.current_mask:
            self.current_mask.clean()
            for buffer_ in self.buffer_slices.values():
                buffer_.discard_vtk_mask()
                buffer_.discard_mask()
            self.current_mask.clear_history()
            self.current_mask.was_edited = True

            # Marking the project as changed
            session = ses.Session()
            session.ChangeProject()

    def __export_slice(self, filename):
        import h5py

        f = h5py.File(filename, "w")
        f["data"] = self.matrix
        f["spacing"] = self.spacing
        f.flush()
        f.close()

    def __export_actual_mask(self, filename):
        import h5py

        f = h5py.File(filename, "w")
        self.do_threshold_to_all_slices()
        f["data"] = self.current_mask.matrix[1:, 1:, 1:]
        f["spacing"] = self.spacing
        f.flush()
        f.close()

    def create_temp_mask(self):
        temp_fd, temp_file = tempfile.mkstemp()
        shape = self.matrix.shape
        matrix = np.memmap(temp_file, mode="w+", dtype="uint8", shape=shape)
        os.close(temp_fd)
        return temp_file, matrix

    def edit_mask_pixel(self, operation, index, position, radius, orientation):
        mask = self.buffer_slices[orientation].mask
        image = self.buffer_slices[orientation].image
        thresh_min, thresh_max = self.current_mask.edition_threshold_range

        if hasattr(position, "__iter__"):
            px, py = position
            if orientation == "AXIAL":
                sx = self.spacing[0]
                sy = self.spacing[1]
            elif orientation == "CORONAL":
                sx = self.spacing[0]
                sy = self.spacing[2]
            elif orientation == "SAGITAL":
                sx = self.spacing[2]
                sy = self.spacing[1]

        else:
            if orientation == "AXIAL":
                sx = self.spacing[0]
                sy = self.spacing[1]
                py = position / mask.shape[1]
                px = position % mask.shape[1]
            elif orientation == "CORONAL":
                sx = self.spacing[0]
                sy = self.spacing[2]
                py = position / mask.shape[1]
                px = position % mask.shape[1]
            elif orientation == "SAGITAL":
                sx = self.spacing[2]  # noqa: F841
                sy = self.spacing[1]  # noqa: F841
                py = position / mask.shape[1]
                px = position % mask.shape[1]

        cx = index.shape[1] / 2 + 1
        cy = index.shape[0] / 2 + 1
        xi = int(px - index.shape[1] + cx)
        xf = int(xi + index.shape[1])
        yi = int(py - index.shape[0] + cy)
        yf = int(yi + index.shape[0])

        if yi < 0:
            index = index[abs(yi) :, :]
            yi = 0
        if yf > image.shape[0]:
            index = index[: index.shape[0] - (yf - image.shape[0]), :]
            yf = image.shape[0]

        if xi < 0:
            index = index[:, abs(xi) :]
            xi = 0
        if xf > image.shape[1]:
            index = index[:, : index.shape[1] - (xf - image.shape[1])]
            xf = image.shape[1]

        # Verifying if the points is over the image array.
        if (not 0 <= xi <= image.shape[1] and not 0 <= xf <= image.shape[1]) or (
            not 0 <= yi <= image.shape[0] and not 0 <= yf <= image.shape[0]
        ):
            return

        roi_m = mask[yi:yf, xi:xf]
        roi_i = image[yi:yf, xi:xf]

        # Checking if roi_i has at least one element.
        if roi_i.size:
            if operation == const.BRUSH_THRESH:
                # It's a trick to make points between threshold gets value 254
                # (1 * 253 + 1) and out ones gets value 1 (0 * 253 + 1).
                roi_m[index] = (
                    ((roi_i[index] >= thresh_min) & (roi_i[index] <= thresh_max)) * 253
                ) + 1
            elif operation == const.BRUSH_THRESH_ERASE:
                roi_m[index] = (
                    ((roi_i[index] < thresh_min) | (roi_i[index] > thresh_max)) * 253
                ) + 1
            elif operation == const.BRUSH_THRESH_ADD_ONLY:
                roi_m[((index) & (roi_i >= thresh_min) & (roi_i <= thresh_max))] = 254
            elif operation == const.BRUSH_THRESH_ERASE_ONLY:
                roi_m[((index) & ((roi_i < thresh_min) | (roi_i > thresh_max)))] = 1
            elif operation == const.BRUSH_DRAW:
                roi_m[index] = 254
            elif operation == const.BRUSH_ERASE:
                roi_m[index] = 1
            self.buffer_slices[orientation].discard_vtk_mask()

        # Marking the project as changed
        session = ses.Session()
        session.ChangeProject()

    def GetSlices(self, orientation, slice_number, number_slices, inverted=False, border_size=1.0):
        if (
            self.buffer_slices[orientation].index == slice_number
            and self._type_projection == const.PROJECTION_NORMAL
        ):
            if self.buffer_slices[orientation].vtk_image:
                image = self.buffer_slices[orientation].vtk_image
            else:
                n_image = self.get_image_slice(
                    orientation, slice_number, number_slices, inverted, border_size
                )
                image = converters.to_vtk(n_image, self.spacing, slice_number, orientation)
                ww_wl_image = self.do_ww_wl(image)
                image = self.do_colour_image(ww_wl_image)
            if self.current_mask and self.current_mask.is_shown:
                if self.buffer_slices[orientation].vtk_mask:
                    # Prints that during navigation causes delay in update
                    # print "Getting from buffer"
                    mask = self.buffer_slices[orientation].vtk_mask
                else:
                    # Prints that during navigation causes delay in update
                    # print "Do not getting from buffer"
                    n_mask = self.get_mask_slice(orientation, slice_number)
                    mask = converters.to_vtk(n_mask, self.spacing, slice_number, orientation)
                    mask = self.do_colour_mask(mask, self.opacity)
                    self.buffer_slices[orientation].mask = n_mask
                final_image = self.do_blend(image, mask)
                self.buffer_slices[orientation].vtk_mask = mask
            else:
                final_image = image
            self.buffer_slices[orientation].vtk_image = image
        else:
            n_image = self.get_image_slice(
                orientation, slice_number, number_slices, inverted, border_size
            )
            image = converters.to_vtk(n_image, self.spacing, slice_number, orientation)
            ww_wl_image = self.do_ww_wl(image)
            image = self.do_colour_image(ww_wl_image)

            if self.current_mask and self.current_mask.is_shown:
                n_mask = self.get_mask_slice(orientation, slice_number)
                mask = converters.to_vtk(n_mask, self.spacing, slice_number, orientation)
                mask = self.do_colour_mask(mask, self.opacity)
                final_image = self.do_blend(image, mask)
            else:
                n_mask = None
                final_image = image
                mask = None

            self.buffer_slices[orientation].index = slice_number
            self.buffer_slices[orientation].mask = n_mask
            self.buffer_slices[orientation].vtk_image = image
            self.buffer_slices[orientation].vtk_mask = mask

        if (
            self.to_show_aux == "watershed"
            and self.current_mask is not None
            and self.current_mask.is_shown
        ):
            m = self.get_aux_slice("watershed", orientation, slice_number)
            tmp_vimage = converters.to_vtk(m, self.spacing, slice_number, orientation)
            cimage = self.do_custom_colour(
                tmp_vimage,
                {
                    0: (0.0, 0.0, 0.0, 0.0),
                    1: (0.0, 1.0, 0.0, 1.0),
                    2: (1.0, 0.0, 0.0, 1.0),
                },
            )
            final_image = self.do_blend(final_image, cimage)
        elif self.to_show_aux and self.current_mask:
            m = self.get_aux_slice(self.to_show_aux, orientation, slice_number)
            tmp_vimage = converters.to_vtk(m, self.spacing, slice_number, orientation)
            try:
                colour_table = self.aux_matrices_colours[self.to_show_aux]
            except KeyError:
                colour_table = {
                    0: (0.0, 0.0, 0.0, 0.0),
                    1: (0.0, 0.0, 0.0, 0.0),
                    254: (1.0, 0.0, 0.0, 1.0),
                    255: (1.0, 0.0, 0.0, 1.0),
                }
            aux_image = self.do_custom_colour(tmp_vimage, colour_table)
            final_image = self.do_blend(final_image, aux_image)
        return final_image

    def get_image_slice(
        self,
        orientation,
        slice_number,
        number_slices=1,
        inverted=False,
        border_size=1.0,
    ):
        dz, dy, dx = self.matrix.shape
        if (
            self.buffer_slices[orientation].index == slice_number
            and self.buffer_slices[orientation].image is not None
        ):
            n_image = self.buffer_slices[orientation].image
        else:
            if self._type_projection == const.PROJECTION_NORMAL:
                number_slices = 1

            if np.any(self.q_orientation[1::]):
                cx, cy, cz = self.center
                T0 = transformations.translation_matrix((-cz, -cy, -cx))
                #  Rx = transformations.rotation_matrix(rx, (0, 0, 1))
                #  Ry = transformations.rotation_matrix(ry, (0, 1, 0))
                #  Rz = transformations.rotation_matrix(rz, (1, 0, 0))
                #  #  R = transformations.euler_matrix(rz, ry, rx, 'rzyx')
                #  R = transformations.concatenate_matrices(Rx, Ry, Rz)
                R = transformations.quaternion_matrix(self.q_orientation)
                T1 = transformations.translation_matrix((cz, cy, cx))
                M = transformations.concatenate_matrices(T1, R.T, T0)

            if orientation == "AXIAL":
                tmp_array = np.array(self.matrix[slice_number : slice_number + number_slices])
                if np.any(self.q_orientation[1::]):
                    transforms.apply_view_matrix_transform(
                        self.matrix,
                        self.spacing,
                        M,
                        slice_number,
                        orientation,
                        self.interp_method,
                        self.matrix.min(),
                        tmp_array,
                    )
                if self._type_projection == const.PROJECTION_NORMAL:
                    n_image = tmp_array.reshape(dy, dx)
                else:
                    if inverted:
                        tmp_array = tmp_array[::-1]

                    if self._type_projection == const.PROJECTION_MaxIP:
                        n_image = np.array(tmp_array).max(0)
                    elif self._type_projection == const.PROJECTION_MinIP:
                        n_image = np.array(tmp_array).min(0)
                    elif self._type_projection == const.PROJECTION_MeanIP:
                        n_image = np.array(tmp_array).mean(0)
                    elif self._type_projection == const.PROJECTION_LMIP:
                        n_image = np.empty(
                            shape=(tmp_array.shape[1], tmp_array.shape[2]),
                            dtype=tmp_array.dtype,
                        )
                        mips.lmip(tmp_array, 0, self.window_level, self.window_level, n_image)
                    elif self._type_projection == const.PROJECTION_MIDA:
                        n_image = np.empty(
                            shape=(tmp_array.shape[1], tmp_array.shape[2]),
                            dtype=tmp_array.dtype,
                        )
                        mips.mida(
                            tmp_array, 0, int(self.window_level), int(self.window_level), n_image
                        )
                    elif self._type_projection == const.PROJECTION_CONTOUR_MIP:
                        n_image = np.empty(
                            shape=(tmp_array.shape[1], tmp_array.shape[2]),
                            dtype=tmp_array.dtype,
                        )
                        mips.fast_countour_mip(
                            tmp_array,
                            border_size,
                            0,
                            self.window_level,
                            self.window_level,
                            0,
                            n_image,
                        )
                    elif self._type_projection == const.PROJECTION_CONTOUR_LMIP:
                        n_image = np.empty(
                            shape=(tmp_array.shape[1], tmp_array.shape[2]),
                            dtype=tmp_array.dtype,
                        )
                        mips.fast_countour_mip(
                            tmp_array,
                            border_size,
                            0,
                            self.window_level,
                            self.window_level,
                            1,
                            n_image,
                        )
                    elif self._type_projection == const.PROJECTION_CONTOUR_MIDA:
                        n_image = np.empty(
                            shape=(tmp_array.shape[1], tmp_array.shape[2]),
                            dtype=tmp_array.dtype,
                        )
                        mips.fast_countour_mip(
                            tmp_array,
                            border_size,
                            0,
                            self.window_level,
                            self.window_level,
                            2,
                            n_image,
                        )
                    else:
                        n_image = np.array(self.matrix[slice_number])

            elif orientation == "CORONAL":
                tmp_array = np.array(self.matrix[:, slice_number : slice_number + number_slices, :])
                if np.any(self.q_orientation[1::]):
                    transforms.apply_view_matrix_transform(
                        self.matrix,
                        self.spacing,
                        M,
                        slice_number,
                        orientation,
                        self.interp_method,
                        self.matrix.min(),
                        tmp_array,
                    )

                if self._type_projection == const.PROJECTION_NORMAL:
                    n_image = tmp_array.reshape(dz, dx)
                else:
                    # if slice_number == 0:
                    # slice_number = 1
                    # if slice_number - number_slices < 0:
                    # number_slices = slice_number
                    if inverted:
                        tmp_array = tmp_array[:, ::-1, :]
                    if self._type_projection == const.PROJECTION_MaxIP:
                        n_image = np.array(tmp_array).max(1)
                    elif self._type_projection == const.PROJECTION_MinIP:
                        n_image = np.array(tmp_array).min(1)
                    elif self._type_projection == const.PROJECTION_MeanIP:
                        n_image = np.array(tmp_array).mean(1)
                    elif self._type_projection == const.PROJECTION_LMIP:
                        n_image = np.empty(
                            shape=(tmp_array.shape[0], tmp_array.shape[2]),
                            dtype=tmp_array.dtype,
                        )
                        mips.lmip(tmp_array, 1, self.window_level, self.window_level, n_image)
                    elif self._type_projection == const.PROJECTION_MIDA:
                        n_image = np.empty(
                            shape=(tmp_array.shape[0], tmp_array.shape[2]),
                            dtype=tmp_array.dtype,
                        )
                        mips.mida(
                            tmp_array, 1, int(self.window_level), int(self.window_level), n_image
                        )
                    elif self._type_projection == const.PROJECTION_CONTOUR_MIP:
                        n_image = np.empty(
                            shape=(tmp_array.shape[0], tmp_array.shape[2]),
                            dtype=tmp_array.dtype,
                        )
                        mips.fast_countour_mip(
                            tmp_array,
                            border_size,
                            1,
                            self.window_level,
                            self.window_level,
                            0,
                            n_image,
                        )
                    elif self._type_projection == const.PROJECTION_CONTOUR_LMIP:
                        n_image = np.empty(
                            shape=(tmp_array.shape[0], tmp_array.shape[2]),
                            dtype=tmp_array.dtype,
                        )
                        mips.fast_countour_mip(
                            tmp_array,
                            border_size,
                            1,
                            self.window_level,
                            self.window_level,
                            1,
                            n_image,
                        )
                    elif self._type_projection == const.PROJECTION_CONTOUR_MIDA:
                        n_image = np.empty(
                            shape=(tmp_array.shape[0], tmp_array.shape[2]),
                            dtype=tmp_array.dtype,
                        )
                        mips.fast_countour_mip(
                            tmp_array,
                            border_size,
                            1,
                            self.window_level,
                            self.window_level,
                            2,
                            n_image,
                        )
                    else:
                        n_image = np.array(self.matrix[:, slice_number, :])
            elif orientation == "SAGITAL":
                tmp_array = np.array(self.matrix[:, :, slice_number : slice_number + number_slices])
                if np.any(self.q_orientation[1::]):
                    transforms.apply_view_matrix_transform(
                        self.matrix,
                        self.spacing,
                        M,
                        slice_number,
                        orientation,
                        self.interp_method,
                        self.matrix.min(),
                        tmp_array,
                    )

                if self._type_projection == const.PROJECTION_NORMAL:
                    n_image = tmp_array.reshape(dz, dy)
                else:
                    if inverted:
                        tmp_array = tmp_array[:, :, ::-1]
                    if self._type_projection == const.PROJECTION_MaxIP:
                        n_image = np.array(tmp_array).max(2)
                    elif self._type_projection == const.PROJECTION_MinIP:
                        n_image = np.array(tmp_array).min(2)
                    elif self._type_projection == const.PROJECTION_MeanIP:
                        n_image = np.array(tmp_array).mean(2)
                    elif self._type_projection == const.PROJECTION_LMIP:
                        n_image = np.empty(
                            shape=(tmp_array.shape[0], tmp_array.shape[1]),
                            dtype=tmp_array.dtype,
                        )
                        mips.lmip(tmp_array, 2, self.window_level, self.window_level, n_image)
                    elif self._type_projection == const.PROJECTION_MIDA:
                        n_image = np.empty(
                            shape=(tmp_array.shape[0], tmp_array.shape[1]),
                            dtype=tmp_array.dtype,
                        )
                        mips.mida(
                            tmp_array, 2, int(self.window_level), int(self.window_level), n_image
                        )

                    elif self._type_projection == const.PROJECTION_CONTOUR_MIP:
                        n_image = np.empty(
                            shape=(tmp_array.shape[0], tmp_array.shape[1]),
                            dtype=tmp_array.dtype,
                        )
                        mips.fast_countour_mip(
                            tmp_array,
                            border_size,
                            2,
                            self.window_level,
                            self.window_level,
                            0,
                            n_image,
                        )
                    elif self._type_projection == const.PROJECTION_CONTOUR_LMIP:
                        n_image = np.empty(
                            shape=(tmp_array.shape[0], tmp_array.shape[1]),
                            dtype=tmp_array.dtype,
                        )
                        mips.fast_countour_mip(
                            tmp_array,
                            border_size,
                            2,
                            self.window_level,
                            self.window_level,
                            1,
                            n_image,
                        )
                    elif self._type_projection == const.PROJECTION_CONTOUR_MIDA:
                        n_image = np.empty(
                            shape=(tmp_array.shape[0], tmp_array.shape[1]),
                            dtype=tmp_array.dtype,
                        )
                        mips.fast_countour_mip(
                            tmp_array,
                            border_size,
                            2,
                            self.window_level,
                            self.window_level,
                            2,
                            n_image,
                        )
                    else:
                        n_image = np.array(self.matrix[:, :, slice_number])

            self.buffer_slices[orientation].image = n_image
        return n_image

    def get_mask_slice(self, orientation, slice_number):
        """
        It gets the from actual mask the given slice from given orientation
        """
        if (
            self.buffer_slices[orientation].index == slice_number
            and self.buffer_slices[orientation].mask is not None
        ):
            return self.buffer_slices[orientation].mask
        n = slice_number + 1

        target_matrix = self.matrix
        if self.current_mask:
            derived = getattr(self.current_mask, "derived_from", "original")
            if derived.lower() != "original":
                proj = Project()
                for lbl, mat in proj.image_versions:
                    if lbl == derived:
                        target_matrix = mat
                        break

        if orientation == "AXIAL":
            if self.current_mask.matrix[n, 0, 0] == 0:
                mask = self.current_mask.matrix[n, 1:, 1:]
                image_slice = target_matrix[slice_number]
                mask[:] = self.do_threshold_to_a_slice(image_slice, mask)
                self.current_mask.matrix[n, 0, 0] = 1
            n_mask = np.array(
                self.current_mask.matrix[n, 1:, 1:],
                dtype=self.current_mask.matrix.dtype,
            )

        elif orientation == "CORONAL":
            if self.current_mask.matrix[0, n, 0] == 0:
                mask = self.current_mask.matrix[1:, n, 1:]
                image_slice = target_matrix[:, slice_number, :]
                mask[:] = self.do_threshold_to_a_slice(image_slice, mask)
                self.current_mask.matrix[0, n, 0] = 1
            n_mask = np.array(
                self.current_mask.matrix[1:, n, 1:],
                dtype=self.current_mask.matrix.dtype,
            )

        elif orientation == "SAGITAL":
            if self.current_mask.matrix[0, 0, n] == 0:
                mask = self.current_mask.matrix[1:, 1:, n]
                image_slice = target_matrix[:, :, slice_number]
                mask[:] = self.do_threshold_to_a_slice(image_slice, mask)
                self.current_mask.matrix[0, 0, n] = 1
            n_mask = np.array(
                self.current_mask.matrix[1:, 1:, n],
                dtype=self.current_mask.matrix.dtype,
            )

        return n_mask

    def get_aux_slice(self, name, orientation, n):
        m = self.aux_matrices[name]
        if orientation == "AXIAL":
            return np.array(m[n])
        elif orientation == "CORONAL":
            return np.array(m[:, n, :])
        elif orientation == "SAGITAL":
            return np.array(m[:, :, n])

    def GetNumberOfSlices(self, orientation):
        if orientation == "AXIAL":
            return self.matrix.shape[0]
        elif orientation == "CORONAL":
            return self.matrix.shape[1]
        elif orientation == "SAGITAL":
            return self.matrix.shape[2]

    def SetMaskColour(self, index, colour, update=True):
        "Set a mask colour given its index and colour (RGB 0-1 values)"
        proj = Project()
        proj.mask_dict[index].set_colour(colour)
        colour_wx = [int(value * 255) for value in colour]

        Publisher.sendMessage("Change mask colour in notebook", index=index, colour=colour[:3])
        Publisher.sendMessage("Set GUI items colour", colour=colour_wx)
        if update:
            # Updating mask colour on vtkimagedata.
            for buffer_ in self.buffer_slices.values():
                buffer_.discard_vtk_mask()

            Publisher.sendMessage("Reload actual slice")

        session = ses.Session()
        session.ChangeProject()

    def SetMaskName(self, index, name):
        "Rename a mask given its index and the new name"
        proj = Project()
        proj.mask_dict[index].name = name

        session = ses.Session()
        session.ChangeProject()

    def SetMaskEditionThreshold(self, index, threshold_range):
        "Set threshold bounds to be used while editing slice"
        proj = Project()
        proj.mask_dict[index].edition_threshold_range = threshold_range

    def SetMaskThreshold(self, index, threshold_range, slice_number=None, orientation=None):
        """
        Set a mask threshold range given its index and tuple of min and max
        threshold values.

        If slice_number is None then all the threshold is calculated for all
        slices, otherwise only to indicated slice.
        """
        thresh_min, thresh_max = threshold_range

        proj = Project()
        if proj.mask_dict[index] == self.current_mask:
            self.current_mask.was_edited = False
            # Threshold using the ACTIVE matrix for consistency with what the user sees.
            if slice_number is None:
                for n, slice_ in enumerate(self.matrix):
                    m = np.ones(slice_.shape, self.current_mask.matrix.dtype)
                    m[slice_ < thresh_min] = 0
                    m[slice_ > thresh_max] = 0
                    m[m == 1] = 255
                    self.current_mask.matrix[n + 1, 1:, 1:] = m
                    self.current_mask.matrix[n + 1, 0, 0] = 1
            else:
                # Per-slice path: visual preview only (called when user drags
                # threshold slider). Uses the currently-buffered image — this
                # does NOT write to current_mask.matrix, so it does not cause
                # the mask-modified-on-scroll bug (that is fixed in get_mask_slice).
                slice_ = self.buffer_slices[orientation].image
                if slice_ is not None:
                    self.buffer_slices[orientation].mask = (
                        255 * ((slice_ >= thresh_min) & (slice_ <= thresh_max))
                    ).astype("uint8")

            # Update viewer
            # Publisher.sendMessage('Update slice viewer')

            # Update data notebook (GUI)
            Publisher.sendMessage(
                "Set mask threshold in notebook",
                index=index,
                threshold_range=self.current_mask.threshold_range,
            )
        proj.mask_dict[index].threshold_range = threshold_range

    def ShowMask(self, index, value):
        "Show a mask given its index and 'show' value (0: hide, other: show)"
        proj = Project()
        mask = proj.mask_dict[index]
        mask.is_shown = value
        mask.on_show()

        if value:
            threshold_range = mask.threshold_range
            edition_threshold_range = mask.edition_threshold_range
            Publisher.sendMessage(
                "Set edition threshold gui", threshold_range=edition_threshold_range
            )
            Publisher.sendMessage(
                "Set threshold values in gradient", threshold_range=threshold_range
            )

        if mask.index == self.current_mask.index:
            for buffer_ in self.buffer_slices.values():
                buffer_.discard_vtk_mask()
                buffer_.discard_mask()
            Publisher.sendMessage("Reload actual slice")

    # ---------------------------------------------------------------------------

    def SelectCurrentMask(self, index):
        "Insert mask data, based on given index, into pipeline."
        import wx

        # Without a wx.App (e.g. --no-gui) the busy cursor calls would fail.
        use_gui = wx.GetApp() is not None
        if use_gui:
            wx.BeginBusyCursor()
        try:
            if self.current_mask:
                self.current_mask.is_shown = False
                self.current_mask.on_show()

            proj = Project()
            future_mask = proj.GetMask(index)
            future_mask.is_shown = True
            self.current_mask = future_mask
            # Update the current mask index because is some edge cases
            # it will be incorrect after self.current_mask = future_mask
            self.current_mask.index = index
            self.current_mask.on_show()

            colour = future_mask.colour
            self.SetMaskColour(index, colour, update=True)

            self.buffer_slices = {
                "AXIAL": SliceBuffer(),
                "CORONAL": SliceBuffer(),
                "SAGITAL": SliceBuffer(),
            }

            Publisher.sendMessage(
                "Set mask threshold in notebook",
                index=index,
                threshold_range=self.current_mask.threshold_range,
            )
            Publisher.sendMessage(
                "Set threshold values in gradient",
                threshold_range=self.current_mask.threshold_range,
            )
            Publisher.sendMessage("Select mask name in combo", index=index)
            Publisher.sendMessage("Update slice viewer")
        finally:
            if use_gui:
                wx.EndBusyCursor()

    # ---------------------------------------------------------------------------

    def CreateSurfaceFromIndex(self, surface_parameters):
        proj = Project()
        mask = proj.mask_dict[surface_parameters["options"]["index"]]

        self.do_threshold_to_all_slices(mask)
        Publisher.sendMessage(
            "Create surface",
            slice_=self,
            mask=mask,
            surface_parameters=surface_parameters,
        )

    def CreateSurfacesForAllMasks(self, surface_parameters):
        """
        Create surfaces for all existing masks.
        This is called when "All" is selected in the Mask of Reference field.
        """
        import wx

        proj = Project()
        created_count = 0
        failed_masks = []

        # Get all masks sorted by index
        mask_indices = sorted(proj.mask_dict.keys())

        if not mask_indices:
            wx.MessageBox(
                _("No masks available to create surfaces."),
                _("Create surfaces warning"),
                wx.OK | wx.ICON_WARNING,
            )
            return

        # Filter out empty masks before starting
        valid_masks = []
        for mask_index in mask_indices:
            mask = proj.mask_dict[mask_index]
            if mask.matrix.max() >= 127:
                valid_masks.append((mask_index, mask))
            else:
                print(f"Skipping mask '{mask.name}' (index {mask_index}) - no voxels selected")
                failed_masks.append(mask.name)

        if not valid_masks:
            wx.MessageBox(
                _("No surfaces were created. All masks are empty."),
                _("Create surfaces warning"),
                wx.OK | wx.ICON_WARNING,
            )
            return

        total_masks = len(valid_masks)

        # Create unified progress dialog
        progress_dialog = wx.ProgressDialog(
            _("Creating surfaces"),
            _("Creating surface 1/{}").format(total_masks),
            maximum=total_masks,
            parent=wx.GetApp().GetTopWindow(),
            style=wx.PD_APP_MODAL | wx.PD_CAN_ABORT | wx.PD_AUTO_HIDE | wx.PD_ELAPSED_TIME,
        )

        try:
            for idx, (mask_index, mask) in enumerate(valid_masks, start=1):
                # Check if user cancelled before starting next surface
                if progress_dialog.WasCancelled():
                    print(
                        f"Batch surface creation cancelled by user after {created_count} surfaces"
                    )
                    break

                # Update progress dialog BEFORE creating surface
                progress_dialog.Update(
                    idx - 1, _("Creating surface {}/{}: {}").format(idx, total_masks, mask.name)
                )

                # Create a copy of surface parameters for this mask
                mask_surface_params = {
                    "method": surface_parameters["method"].copy(),
                    "options": surface_parameters["options"].copy(),
                }

                # Update the parameters for this specific mask
                mask_surface_params["options"]["index"] = mask_index
                mask_surface_params["options"]["name"] = mask.name
                mask_surface_params["options"]["overwrite"] = False
                mask_surface_params["options"]["batch_mode"] = True

                print(f"Creating surface for mask '{mask.name}' (index {mask_index})")

                try:
                    self.do_threshold_to_all_slices(mask)
                    Publisher.sendMessage(
                        "Create surface",
                        slice_=self,
                        mask=mask,
                        surface_parameters=mask_surface_params,
                    )
                    created_count += 1
                except Exception as e:
                    print(f"Failed to create surface for mask '{mask.name}': {str(e)}")
                    failed_masks.append(mask.name)

        finally:
            progress_dialog.Destroy()

        # Show summary message
        if created_count > 0:
            msg = _("Successfully created {} surface(s).").format(created_count)
            if failed_masks:
                msg += _("\n\nSkipped {} mask(s): {}").format(
                    len(failed_masks), ", ".join(failed_masks)
                )
            wx.MessageBox(msg, _("Surface creation complete"), wx.OK | wx.ICON_INFORMATION)
        else:
            wx.MessageBox(
                _("No surfaces were created."),
                _("Create surfaces warning"),
                wx.OK | wx.ICON_WARNING,
            )

        print(f"Batch surface creation complete: {created_count} surfaces created")

    def on_select_all_masks_changed(self, select_all_active):
        Publisher.sendMessage("Update create surface button", select_all_active=select_all_active)

    def GetOutput(self):
        return self.blend_filter.GetOutput()

    def _set_projection_type(self, projection_id):
        self.SetTypeProjection(projection_id)

    def _set_interpolation_method(self, interp_method):
        self.SetInterpolationMethod(interp_method)

    def SetTypeProjection(self, tprojection):
        if self._type_projection != tprojection:
            if self._type_projection == const.PROJECTION_NORMAL:
                Publisher.sendMessage("Hide current mask")

            if tprojection == const.PROJECTION_NORMAL:
                Publisher.sendMessage("Show MIP interface", flag=False)
            else:
                Publisher.sendMessage("Show MIP interface", flag=True)

            self._type_projection = tprojection
            for buffer_ in self.buffer_slices.values():
                buffer_.discard_buffer()

            Publisher.sendMessage("Check projection menu", projection_id=tprojection)

    def SetInterpolationMethod(self, interp_method):
        if self.interp_method != interp_method:
            self.interp_method = interp_method
            for buffer_ in self.buffer_slices.values():
                buffer_.discard_buffer()
            Publisher.sendMessage("Reload actual slice")

    def UpdateWindowLevelBackground(self, window, level):
        self.window_width = window
        self.window_level = level

        for buffer_ in self.buffer_slices.values():
            if self._type_projection in (
                const.PROJECTION_NORMAL,
                const.PROJECTION_MaxIP,
                const.PROJECTION_MinIP,
                const.PROJECTION_MeanIP,
                const.PROJECTION_LMIP,
            ):
                buffer_.discard_vtk_image()
            else:
                buffer_.discard_buffer()

        Publisher.sendMessage("Reload actual slice")

    def UpdateColourTableBackground(self, values):
        self.from_ = OTHER
        self.number_of_colours = values[0]
        self.saturation_range = values[1]
        self.hue_range = values[2]
        self.value_range = values[3]
        for buffer_ in self.buffer_slices.values():
            buffer_.discard_vtk_image()
        Publisher.sendMessage("Reload actual slice")

    def UpdateColourTableBackgroundPlist(self, values):
        self.values = values
        self.from_ = PLIST
        for buffer_ in self.buffer_slices.values():
            buffer_.discard_vtk_image()

        Publisher.sendMessage("Reload actual slice")

    def UpdateColourTableBackgroundWidget(self, nodes):
        self.nodes = nodes
        self.from_ = WIDGET
        for buffer_ in self.buffer_slices.values():
            if self._type_projection in (
                const.PROJECTION_NORMAL,
                const.PROJECTION_MaxIP,
                const.PROJECTION_MinIP,
                const.PROJECTION_MeanIP,
                const.PROJECTION_LMIP,
            ):
                buffer_.discard_vtk_image()
            else:
                buffer_.discard_buffer()

        knodes = sorted(self.nodes)
        p0 = knodes[0].value
        pn = knodes[-1].value

        self.window_width = pn - p0
        self.window_level = (pn + p0) / 2

        Publisher.sendMessage("Reload actual slice")

    def UpdateSlice3D(
        self, widget: vtkImagePlaneWidget, orientation: Literal["AXIAL", "CORONAL", "SAGITAL"]
    ):
        img = self.buffer_slices[orientation].vtk_image
        # original_orientation = Project().original_orientation
        cast = vtkImageCast()
        cast.SetInputData(img)
        cast.SetOutputScalarTypeToDouble()
        cast.ClampOverflowOn()
        cast.Update()

        # if (original_orientation == const.AXIAL):
        flip = vtkImageFlip()
        flip.SetInputConnection(cast.GetOutputPort())
        flip.SetFilteredAxis(1)
        flip.FlipAboutOriginOn()
        flip.Update()
        widget.SetInputConnection(flip.GetOutputPort())
        # else:
        # widget.SetInput(cast.GetOutput())

    def create_new_mask(
        self,
        name=None,
        colour=None,
        opacity=None,
        threshold_range=None,
        edition_threshold_range=None,
        add_to_project=True,
        show=True,
        derived_from=None,
    ):
        """
        Creates a new mask and add it to project.

        Parameters:
            name (string): name of the new mask. If name is None a automatic
                name will be used.
            colour (R, G, B): a RGB tuple of float number.
            opacity (float): a float number, from 0 to 1. If opacity is None
                the default one will be used.
            threshold_range (int, int): a 2-tuple indicating threshold range.
                If None the default one will be used.
            edition_threshold_range (int, int): a 2-tuple indicating threshold
                range. If None the default one will be used.
            show (bool): if this new mask will be showed and set as current
                mask.

        Returns:
            new_mask: The new mask object.
        """
        import wx

        # Without a wx.App (e.g. --no-gui) the busy cursor calls would fail.
        use_gui = wx.GetApp() is not None
        if use_gui:
            wx.BeginBusyCursor()
        try:
            future_mask = Mask()
            future_mask.create_mask(self.matrix.shape)
            future_mask.spacing = self.spacing

            if name:
                future_mask.name = name
            if colour:
                future_mask.colour = colour
            if opacity:
                future_mask.opacity = opacity
            if edition_threshold_range:
                future_mask.edition_threshold_range = edition_threshold_range
            if threshold_range:
                future_mask.threshold_range = threshold_range

            if derived_from:
                future_mask.derived_from = derived_from

            if add_to_project:
                self._add_mask_into_proj(future_mask, show=show)
        finally:
            if use_gui:
                wx.EndBusyCursor()

        return future_mask

    def _add_mask_into_proj(self, mask, show=True):
        """
        Insert a new mask into project and retrieve its index.

        Params:
            mask: A mask object.
            show: indicate if the mask will be shown.
        """
        proj = Project()
        index = proj.AddMask(mask)
        mask.index = index

        ## update gui related to mask
        Publisher.sendMessage("Add mask", mask=mask)

        if show:
            Publisher.sendMessage("Change mask selected", index=mask.index)
            Publisher.sendMessage("Update slice viewer")

    def do_ww_wl(self, image):
        if self.from_ == PLIST:
            lut = vtkWindowLevelLookupTable()
            lut.SetWindow(self.window_width)
            lut.SetLevel(self.window_level)
            lut.Build()

            i = 0
            for r, g, b in self.values:
                lut.SetTableValue(i, r / 255.0, g / 255.0, b / 255.0, 1.0)
                i += 1

            colorer = vtkImageMapToColors()
            colorer.SetInputData(image)
            colorer.SetLookupTable(lut)
            colorer.SetOutputFormatToRGB()
        elif self.from_ == WIDGET:
            lut = vtkColorTransferFunction()

            for n in self.nodes:
                r, g, b = n.colour
                lut.AddRGBPoint(n.value, r / 255.0, g / 255.0, b / 255.0)

            lut.Build()

            colorer = vtkImageMapToColors()
            colorer.SetLookupTable(lut)
            colorer.SetInputData(image)
            colorer.SetOutputFormatToRGB()
        else:
            colorer = vtkImageMapToWindowLevelColors()
            colorer.SetInputData(image)
            colorer.SetWindow(self.window_width)
            colorer.SetLevel(self.window_level)
            colorer.SetOutputFormatToRGB()

        # Use the SMP backend to avoid starting a new set of threads for every slice.
        colorer.SetEnableSMP(True)
        colorer.Update()
        return colorer.GetOutput()

    def _update_wwwl_widget_nodes(self, ww, wl):
        if self.from_ == WIDGET:
            knodes = sorted(self.nodes)

            p1 = knodes[0]
            p2 = knodes[-1]
            half = (p2.value - p1.value) / 2.0
            middle = p1.value + half

            shiftWL = wl - middle
            shiftWW = p1.value + shiftWL - (wl - 0.5 * ww)

            factor = 1.0

            for n, node in enumerate(knodes):
                factor = abs(node.value - middle) / half
                factor = max(factor, 0)

                node.value += shiftWL

                if n < len(self.nodes) / 2.0:
                    node.value -= shiftWW * factor
                else:
                    node.value += shiftWW * factor

    def do_threshold_to_a_slice(self, slice_matrix, mask, threshold=None):
        """
        Based on the current threshold bounds generates a threshold mask to
        given slice_matrix.
        """
        if threshold:
            thresh_min, thresh_max = threshold
        else:
            thresh_min, thresh_max = self.current_mask.threshold_range

        m = ((slice_matrix >= thresh_min) & (slice_matrix <= thresh_max)) * 255
        m[mask == 1] = 1
        m[mask == 2] = 2
        m[mask == 253] = 253
        m[mask == 254] = 254
        return m.astype("uint8")

    def do_threshold_to_all_slices(self, mask=None, target_matrix=None):
        """
        Apply threshold to all slices.

        Params:
            - mask: the mask where result of the threshold will be stored.If
              None, it'll be the current mask.
            - target_matrix: the image matrix to apply the threshold to. If None,
              it will try to look up the image the mask was derived from.
        """
        if mask is None:
            mask = self.current_mask

        if target_matrix is None:
            target_matrix = self.matrix
            derived = getattr(mask, "derived_from", "Original")
            proj = Project()
            for lbl, mat in proj.image_versions:
                if lbl == derived:
                    target_matrix = mat
                    break

        for n in range(1, mask.matrix.shape[0]):
            if mask.matrix[n, 0, 0] == 0:
                m = mask.matrix[n, 1:, 1:]
                mask.matrix[n, 1:, 1:] = self.do_threshold_to_a_slice(
                    target_matrix[n - 1], m, mask.threshold_range
                )
                mask.matrix[n, 0, 0] = 1

        mask.matrix.flush()

    def do_colour_image(self, imagedata):
        if self.from_ in (PLIST, WIDGET):
            return imagedata
        else:
            # map scalar values into colors
            matrix = self.matrix
            if self._colour_range is None or self._colour_range[0]() is not matrix:
                self._colour_range = weakref.ref(matrix), np.array((matrix.min(), matrix.max()))
            _min, _max = iu.get_LUT_value_255(
                self._colour_range[1],
                self.window_width,
                self.window_level,
            )
            lut_bg = vtkLookupTable()
            lut_bg.SetTableRange(_min, _max)
            lut_bg.SetSaturationRange(self.saturation_range)
            lut_bg.SetHueRange(self.hue_range)
            lut_bg.SetValueRange(self.value_range)
            lut_bg.Build()

            # map the input image through a lookup table
            img_colours_bg = vtkImageMapToColors()
            img_colours_bg.SetEnableSMP(True)
            img_colours_bg.SetOutputFormatToRGB()
            img_colours_bg.SetLookupTable(lut_bg)
            img_colours_bg.SetInputData(imagedata)
            img_colours_bg.Update()

            return img_colours_bg.GetOutput()

    def do_colour_mask(self, imagedata, opacity):
        # scalar_range = int(imagedata.GetScalarRange()[1])
        r, g, b = self.current_mask.colour[:3]

        # map scalar values into colors
        lut_mask = vtkLookupTable()
        lut_mask.SetNumberOfColors(256)
        lut_mask.SetHueRange(const.THRESHOLD_HUE_RANGE)
        lut_mask.SetSaturationRange(1, 1)
        lut_mask.SetValueRange(0, 255)
        lut_mask.SetRange(0, 255)
        lut_mask.SetNumberOfTableValues(256)
        lut_mask.SetTableValue(0, 0, 0, 0, 0.0)
        lut_mask.SetTableValue(1, 0, 0, 0, 0.0)
        lut_mask.SetTableValue(2, 0, 0, 0, 0.0)
        lut_mask.SetTableValue(253, r, g, b, opacity)
        lut_mask.SetTableValue(254, r, g, b, opacity)
        lut_mask.SetTableValue(255, r, g, b, opacity)
        lut_mask.SetRampToLinear()
        lut_mask.Build()
        # self.lut_mask = lut_mask

        # map the input image through a lookup table
        img_colours_mask = vtkImageMapToColors()
        img_colours_mask.SetEnableSMP(True)
        img_colours_mask.SetLookupTable(lut_mask)
        img_colours_mask.SetOutputFormatToRGBA()
        img_colours_mask.SetInputData(imagedata)
        img_colours_mask.Update()
        # self.img_colours_mask = img_colours_mask

        return img_colours_mask.GetOutput()

    def do_custom_colour(self, imagedata, map_colours):
        # map scalar values into colors
        minv = min(map_colours)
        maxv = max(map_colours)
        ncolours = maxv - minv + 1

        lut_mask = vtkLookupTable()
        lut_mask.SetNumberOfColors(ncolours)
        lut_mask.SetHueRange(const.THRESHOLD_HUE_RANGE)
        lut_mask.SetSaturationRange(1, 1)
        lut_mask.SetValueRange(minv, maxv)
        lut_mask.SetRange(minv, maxv)
        lut_mask.SetNumberOfTableValues(ncolours)

        for v in map_colours:
            r, g, b, a = map_colours[v]
            lut_mask.SetTableValue(v, r, g, b, a)

        lut_mask.SetRampToLinear()
        lut_mask.Build()
        # self.lut_mask = lut_mask

        # map the input image through a lookup table
        img_colours_mask = vtkImageMapToColors()
        img_colours_mask.SetEnableSMP(True)
        img_colours_mask.SetLookupTable(lut_mask)
        img_colours_mask.SetOutputFormatToRGBA()
        img_colours_mask.SetInputData(imagedata)
        img_colours_mask.Update()
        # self.img_colours_mask = img_colours_mask

        return img_colours_mask.GetOutput()

    def do_blend(self, imagedata, mask):
        """
        blend image with the mask.
        """
        blend_imagedata = vtkImageBlend()
        blend_imagedata.SetEnableSMP(True)
        blend_imagedata.SetBlendModeToNormal()
        # blend_imagedata.SetOpacity(0, 1.0)
        blend_imagedata.SetOpacity(1, 0.8)
        blend_imagedata.SetInputData(imagedata)
        blend_imagedata.AddInputData(mask)
        blend_imagedata.Update()

        return blend_imagedata.GetOutput()

    def _do_boolean_op(self, operation, mask1, mask2):
        self.do_boolean_op(operation, mask1, mask2)

    def do_boolean_op(self, op, m1, m2):
        name_ops = {
            const.BOOLEAN_UNION: _("Union"),
            const.BOOLEAN_DIFF: _("Diff"),
            const.BOOLEAN_AND: _("Intersection"),
            const.BOOLEAN_XOR: _("XOR"),
        }

        name = f"{name_ops[op]}_{m1.name}_{m2.name}"
        proj = Project()
        mask_dict = proj.mask_dict
        names_list = [mask_dict[i].name for i in mask_dict.keys()]
        new_name = utils.next_copy_name(name, names_list)

        future_mask = Mask()
        future_mask.create_mask(self.matrix.shape)
        future_mask.spacing = self.spacing
        future_mask.name = new_name

        future_mask.matrix[:] = 1
        m = future_mask.matrix[1:, 1:, 1:]

        self.do_threshold_to_all_slices(m1)
        m1 = m1.matrix[1:, 1:, 1:]

        self.do_threshold_to_all_slices(m2)
        m2 = m2.matrix[1:, 1:, 1:]

        if op == const.BOOLEAN_UNION:
            m[:] = ((m1 > 2) + (m2 > 2)) * 255

        elif op == const.BOOLEAN_DIFF:
            m[:] = ((m1 > 2) ^ ((m1 > 2) & (m2 > 2))) * 255

        elif op == const.BOOLEAN_AND:
            m[:] = ((m1 > 2) & (m2 > 2)) * 255

        elif op == const.BOOLEAN_XOR:
            m[:] = np.logical_xor((m1 > 2), (m2 > 2)) * 255

        for o in self.buffer_slices:
            self.buffer_slices[o].discard_mask()
            self.buffer_slices[o].discard_vtk_mask()

        future_mask.was_edited = True
        self._add_mask_into_proj(future_mask)

    def apply_slice_buffer_to_mask(self, orientation):
        """
        Apply the modifications (edition) in mask buffer to mask.
        """
        b_mask = self.buffer_slices[orientation].mask
        index = self.buffer_slices[orientation].index

        # TODO: Voltar a usar marcacao na mascara
        if orientation == "AXIAL":
            # if self.current_mask.matrix[index+1, 0, 0] != 2:
            # self.current_mask.save_history(index, orientation,
            # self.current_mask.matrix[index+1,1:,1:],
            # clean=True)
            p_mask = self.current_mask.matrix[index + 1, 1:, 1:].copy()
            self.current_mask.matrix[index + 1, 1:, 1:] = b_mask
            self.current_mask.matrix[index + 1, 0, 0] = 2

        elif orientation == "CORONAL":
            # if self.current_mask.matrix[0, index+1, 0] != 2:
            # self.current_mask.save_history(index, orientation,
            # self.current_mask.matrix[1:, index+1, 1:],
            # clean=True)
            p_mask = self.current_mask.matrix[1:, index + 1, 1:].copy()
            self.current_mask.matrix[1:, index + 1, 1:] = b_mask
            self.current_mask.matrix[0, index + 1, 0] = 2

        elif orientation == "SAGITAL":
            # if self.current_mask.matrix[0, 0, index+1] != 2:
            # self.current_mask.save_history(index, orientation,
            # self.current_mask.matrix[1:, 1:, index+1],
            # clean=True)
            p_mask = self.current_mask.matrix[1:, 1:, index + 1].copy()
            self.current_mask.matrix[1:, 1:, index + 1] = b_mask
            self.current_mask.matrix[0, 0, index + 1] = 2

        self.current_mask.save_history(index, orientation, b_mask, p_mask)
        self.current_mask.was_edited = True

        for o in self.buffer_slices:
            if o != orientation:
                self.buffer_slices[o].discard_mask()
                self.buffer_slices[o].discard_vtk_mask()
        Publisher.sendMessage("Reload actual slice")

    def apply_reorientation(self):
        temp_fd, temp_file = tempfile.mkstemp()
        mcopy = np.memmap(temp_file, shape=self.matrix.shape, dtype=self.matrix.dtype, mode="w+")
        mcopy[:] = self.matrix

        cx, cy, cz = self.center
        T0 = transformations.translation_matrix((-cz, -cy, -cx))
        R = transformations.quaternion_matrix(self.q_orientation)
        T1 = transformations.translation_matrix((cz, cy, cx))
        M = transformations.concatenate_matrices(T1, R.T, T0)

        self._colour_range = None
        transforms.apply_view_matrix_transform(
            mcopy,
            self.spacing,
            M,
            0,
            "AXIAL",
            self.interp_method,
            mcopy.min(),
            self.matrix,
        )

        del mcopy
        os.close(temp_fd)
        os.remove(temp_file)

        # Flush the reoriented image matrix to disk
        if hasattr(self.matrix, "flush"):
            self.matrix.flush()
        if hasattr(self, "matrix_filename"):
            try:
                fd = os.open(self.matrix_filename, os.O_RDWR)
                os.fsync(fd)
                os.close(fd)
            except (OSError, AttributeError):
                pass

        self.q_orientation = np.array((1, 0, 0, 0))
        self.center = [(s * d / 2.0) for (d, s) in zip(self.matrix.shape[::-1], self.spacing)]

        proj = Project()
        new_shape = self.matrix.shape

        # Update image_versions to point to the reoriented matrix
        if proj.image_versions:
            current_label = getattr(self, "current_image_label", "original")
            for i, (label, mat) in enumerate(proj.image_versions):
                if label == current_label or mat is self.matrix:
                    proj.image_versions[i] = (label, self.matrix)
                    break

        for mask in proj.mask_dict.values():
            new_mask_shape = (new_shape[0] + 1, new_shape[1] + 1, new_shape[2] + 1)

            # If mask was manually edited, transform it along with the image
            if mask.was_edited:
                # Create temporary file for mask transformation
                mask_temp_fd, mask_temp_file = tempfile.mkstemp()
                mask_copy = np.memmap(
                    mask_temp_file, shape=mask.matrix.shape, dtype=mask.matrix.dtype, mode="w+"
                )
                mask_copy[:] = mask.matrix

                # Recreate mask matrix with new shape if needed
                if mask.matrix.shape != new_mask_shape:
                    mask._recreate_mask_matrix(new_mask_shape)

                # Apply the same transformation to the mask
                # Use nearest neighbor interpolation to preserve discrete mask values
                transforms.apply_view_matrix_transform(
                    mask_copy,
                    self.spacing,
                    M,
                    0,
                    "AXIAL",
                    0,  # 0 = nearest neighbor interpolation
                    0,
                    mask.matrix,
                )

                del mask_copy
                os.close(mask_temp_fd)
                os.remove(mask_temp_file)

                mask.matrix.flush()
                os.fsync(mask.temp_fd)
            else:
                # For threshold-based masks, just resize and clear
                if mask.matrix.shape != new_mask_shape:
                    mask._recreate_mask_matrix(new_mask_shape)

                mask.matrix[:] = 0
                mask.matrix.flush()
                os.fsync(mask.temp_fd)

            mask.clear_history()

        for o in self.buffer_slices:
            self.buffer_slices[o].discard_buffer()

        Publisher.sendMessage("Reload actual slice")

    def __undo_edition(self):
        buffer_slices = self.buffer_slices
        actual_slices = {
            "AXIAL": buffer_slices["AXIAL"].index,
            "CORONAL": buffer_slices["CORONAL"].index,
            "SAGITAL": buffer_slices["SAGITAL"].index,
            "VOLUME": 0,
        }
        self.current_mask.undo_history(actual_slices)
        for o in self.buffer_slices:
            self.buffer_slices[o].discard_mask()
            self.buffer_slices[o].discard_vtk_mask()
        Publisher.sendMessage("Reload actual slice")

    def __redo_edition(self):
        buffer_slices = self.buffer_slices
        actual_slices = {
            "AXIAL": buffer_slices["AXIAL"].index,
            "CORONAL": buffer_slices["CORONAL"].index,
            "SAGITAL": buffer_slices["SAGITAL"].index,
            "VOLUME": 0,
        }
        self.current_mask.redo_history(actual_slices)
        for o in self.buffer_slices:
            self.buffer_slices[o].discard_mask()
            self.buffer_slices[o].discard_vtk_mask()
        Publisher.sendMessage("Reload actual slice")

    def _open_image_matrix(self, filename, shape, dtype):
        self.matrix_filename = filename
        self.matrix = np.memmap(filename, shape=shape, dtype=dtype, mode="r+")

    def OnFlipVolume(self, axis):
        if axis == 0:
            self.matrix[:] = self.matrix[::-1]
        elif axis == 1:
            self.matrix[:] = self.matrix[:, ::-1]
        elif axis == 2:
            self.matrix[:] = self.matrix[:, :, ::-1]

        # Flush the flipped image matrix to disk so it is consistent
        # with any mask re-evaluation that follows.
        if hasattr(self.matrix, "flush"):
            self.matrix.flush()

        # Also flip every image version (filtered images) so that mask
        # threshold evaluation always uses the correctly flipped data.
        proj = Project()
        for i, (label, mat) in enumerate(proj.image_versions):
            if mat is not self.matrix:
                if axis == 0:
                    mat[:] = mat[::-1]
                elif axis == 1:
                    mat[:] = mat[:, ::-1]
                elif axis == 2:
                    mat[:] = mat[:, :, ::-1]
                if hasattr(mat, "flush"):
                    mat.flush()

        # Masks edited by hand are flipped together with the image, because the
        # edits cannot be recalculated from the threshold.  Index 0 of each axis
        # holds the "slice already evaluated" flags, so it stays in place.
        # The other masks are reset, so their slices are re-evaluated against
        # the flipped image on next access (issue #1402).
        for mask in proj.mask_dict.values():
            if mask.was_edited:
                if axis == 0:
                    mask.matrix[1:] = mask.matrix[:0:-1]
                elif axis == 1:
                    mask.matrix[:, 1:] = mask.matrix[:, :0:-1]
                elif axis == 2:
                    mask.matrix[:, :, 1:] = mask.matrix[:, :, :0:-1]
            else:
                mask.matrix[:] = 0
            mask.matrix.flush()
            if hasattr(mask, "temp_fd"):
                try:
                    import os as _os

                    _os.fsync(mask.temp_fd)
                except OSError:
                    pass
            mask.clear_history()

        for buffer_ in self.buffer_slices.values():
            buffer_.discard_buffer()

    def OnSwapVolumeAxes(self, axes):
        axis0, axis1 = axes

        # swapaxes() returns a view — the underlying memmap file is NOT updated.
        # We must write the swapped data back in-place so that surface workers
        # (which read the file directly) see the correct data.
        swapped = np.array(self.matrix.swapaxes(axis0, axis1))  # contiguous copy
        new_shape = swapped.shape

        # Reopen the memmap with the new shape and write the swapped data
        import tempfile as _tempfile

        new_fd, new_filename = _tempfile.mkstemp()
        new_mat = np.memmap(new_filename, dtype=self.matrix.dtype, mode="w+", shape=new_shape)
        new_mat[:] = swapped
        new_mat.flush()
        import os as _os

        _os.fsync(new_fd)
        _os.close(new_fd)
        del swapped

        # Close and remove the old matrix file, replace with new one
        old_filename = self._matrix_filename
        del self._matrix
        try:
            _os.remove(old_filename)
        except OSError:
            pass

        self._matrix_filename = new_filename
        self._matrix = new_mat

        if (axis0, axis1) == (2, 1):
            self.spacing = self.spacing[1], self.spacing[0], self.spacing[2]
        elif (axis0, axis1) == (2, 0):
            self.spacing = self.spacing[2], self.spacing[1], self.spacing[0]
        elif (axis0, axis1) == (1, 0):
            self.spacing = self.spacing[0], self.spacing[2], self.spacing[1]

        # Also swap every image version (filtered images) so that mask
        # threshold evaluation always uses the correctly swapped data.
        proj = Project()

        # Update project metadata so save/load uses the new file and shape.
        # Without this, saving after a swap would archive the old (pre-swap)
        # matrix file and the wrong shape, causing an error on reopen.
        proj.matrix_filename = new_filename
        proj.matrix_shape = new_shape
        proj.spacing = self.spacing
        # matrix_dtype stays the same
        for i, (label, mat) in enumerate(proj.image_versions):
            swapped_ver = np.array(mat.swapaxes(axis0, axis1))
            ver_fd, ver_filename = _tempfile.mkstemp()
            ver_mat = np.memmap(ver_filename, dtype=mat.dtype, mode="w+", shape=swapped_ver.shape)
            ver_mat[:] = swapped_ver
            ver_mat.flush()
            _os.fsync(ver_fd)
            _os.close(ver_fd)
            del swapped_ver
            # Clean up the old temp file for this image version
            old_ver_filename = getattr(mat, "filename", None)
            del mat
            if old_ver_filename and old_ver_filename != old_filename:
                try:
                    _os.remove(old_ver_filename)
                except OSError:
                    pass
            proj.image_versions[i] = (label, ver_mat)

        # Update original_orientation so the volume viewer camera is
        # positioned correctly after the swap.
        _swap_orientation = {
            (2, 1): {const.CORONAL: const.SAGITAL, const.SAGITAL: const.CORONAL},
            (2, 0): {const.AXIAL: const.SAGITAL, const.SAGITAL: const.AXIAL},
            (1, 0): {const.AXIAL: const.CORONAL, const.CORONAL: const.AXIAL},
        }
        mapping = _swap_orientation.get((axis0, axis1), {})
        proj.original_orientation = mapping.get(
            proj.original_orientation, proj.original_orientation
        )

        # Masks edited by hand are swapped together with the image, because the
        # edits cannot be recalculated from the threshold.  The other masks are
        # reset, so their slices are re-evaluated on next access.  A swap can
        # change the image shape, in which case the mask matrix is recreated, so
        # the swapped copy has to be made before that.
        for mask in proj.mask_dict.values():
            new_mask_shape = (new_shape[0] + 1, new_shape[1] + 1, new_shape[2] + 1)
            if mask.was_edited:
                swapped_mask = np.array(mask.matrix.swapaxes(axis0, axis1))
            if mask.matrix.shape != new_mask_shape:
                mask._recreate_mask_matrix(new_mask_shape)
            else:
                mask.matrix[:] = 0
                mask.matrix.flush()
            if mask.was_edited:
                mask.matrix[:] = swapped_mask
                mask.matrix.flush()
            if hasattr(mask, "temp_fd"):
                try:
                    _os.fsync(mask.temp_fd)
                except OSError:
                    pass
            mask.clear_history()

        for buffer_ in self.buffer_slices.values():
            buffer_.discard_buffer()

    def OnExportMask(self, filename, filetype):
        imagedata = self.current_mask.imagedata
        #  imagedata = self.imagedata
        if filetype == const.FILETYPE_IMAGEDATA:
            iu.Export(imagedata, filename)

    def _fill_holes_auto(self, parameters):
        target = parameters["target"]
        conn = parameters["conn"]
        orientation = parameters["orientation"]
        size = parameters["size"]

        if target == "2D":
            index = self.buffer_slices[orientation].index
        else:
            index = 0
            self.do_threshold_to_all_slices()

        self.current_mask.fill_holes_auto(target, conn, orientation, index, size)

        self.buffer_slices["AXIAL"].discard_mask()
        self.buffer_slices["CORONAL"].discard_mask()
        self.buffer_slices["SAGITAL"].discard_mask()

        self.buffer_slices["AXIAL"].discard_vtk_mask()
        self.buffer_slices["CORONAL"].discard_vtk_mask()
        self.buffer_slices["SAGITAL"].discard_vtk_mask()

        self.current_mask.modified(target == "3D")
        Publisher.sendMessage("Reload actual slice")

    def calc_image_density(self, mask=None):
        if mask is None:
            mask = self.current_mask
        self.do_threshold_to_all_slices(mask)
        values = self.matrix[mask.matrix[1:, 1:, 1:] > 127]

        if len(values):
            _min = values.min()
            _max = values.max()
            _mean = values.mean()
            _std = values.std()
            return _min, _max, _mean, _std
        else:
            return 0, 0, 0, 0

    def calc_mask_area(self, mask=None):
        if mask is None:
            mask = self.current_mask

        self.do_threshold_to_all_slices(mask)
        bin_img = mask.matrix[1:, 1:, 1:] > 127

        sx, sy, sz = self.spacing

        kernel = np.zeros((3, 3, 3))
        kernel[1, 1, 1] = 2 * sx * sy + 2 * sx * sz + 2 * sy * sz
        kernel[0, 1, 1] = -(sx * sy)
        kernel[2, 1, 1] = -(sx * sy)

        kernel[1, 0, 1] = -(sx * sz)
        kernel[1, 2, 1] = -(sx * sz)

        kernel[1, 1, 0] = -(sy * sz)
        kernel[1, 1, 2] = -(sy * sz)

        #  area = ndimage.generic_filter(bin_img * 1.0, _conv_area, size=(3, 3, 3), mode='constant', cval=1, extra_arguments=(sx, sy, sz)).sum()
        area = transforms.convolve_non_zero(bin_img * 1.0, kernel, 1).sum()

        return area

    def has_affine(self) -> bool:
        return not np.allclose(self.affine, np.eye(4))

    def update_selected_masks(self, indices):
        self.selected_mask_indices = indices

    def __apply_image_filter(self, filter_type, value, dimension="3D", orientation="Axial"):
        if self.matrix is None:
            return

        # Prevent starting a new filter while one is already running
        if getattr(self, "_is_filtering", False):
            return
        self._is_filtering = True

        # ------------------------------------------------------------------ #
        # Guarantee that image_versions[0] is always the unfiltered original. #
        # This must happen synchronously (on the main thread) before the       #
        # filter thread starts, because the thread overwrites self.matrix.     #
        # ------------------------------------------------------------------ #
        proj = Project()
        if not proj.image_versions:
            # Store the original as a disk-backed memmap so that .filename
            # is always valid when AI segmentation tools read it later.
            orig = self._matrix
            if isinstance(orig, np.memmap):
                proj.image_versions.append(("original", orig))
            else:
                # Fallback: write to a temp file for consistent memmap semantics
                import os
                import tempfile

                fd_o, temp_o = tempfile.mkstemp(suffix=".dat")
                os.close(fd_o)
                orig_mat = np.memmap(temp_o, shape=orig.shape, dtype=orig.dtype, mode="w+")
                orig_mat[:] = orig[:]
                orig_mat.flush()
                proj.image_versions.append(("original", orig_mat))

        def _run_filter():
            # Use the current matrix to allow filter chaining
            matrix = self.matrix
            dtype = matrix.dtype

            try:
                if dimension == "3D":
                    if filter_type == 0:  # Gaussian Blur
                        result = filters.gaussian_blur_filter(matrix, sigma=value)
                    elif filter_type == 1:  # Median Filter
                        result = filters.median_blur_filter(matrix, value)
                    elif filter_type == 2:  # Mean Filter
                        result = filters.mean_blur_filter(matrix, value)
                    elif filter_type == 3:  # Sharpening
                        result = filters.sharpening_filter(matrix, value)
                    elif filter_type == 4:  # Despeckle
                        result = filters.despeckle_filter(matrix, value)
                    elif filter_type == 5:  # Border Detection
                        result = filters.border_detection_filter(matrix, value=value)
                    else:
                        return
                else:  # 2D filtering
                    axis_map = {"Axial": 0, "Coronal": 1, "Sagittal": 2}
                    axis = axis_map.get(orientation, 0)

                    result = np.zeros_like(matrix)
                    for i in range(matrix.shape[axis]):
                        # Extract the 2D slice
                        if axis == 0:
                            slice_2d = matrix[i, :, :]
                        elif axis == 1:
                            slice_2d = matrix[:, i, :]
                        else:
                            slice_2d = matrix[:, :, i]

                        # Apply filter to the 2D slice
                        if filter_type == 0:
                            res_2d = filters.gaussian_blur_filter(slice_2d, sigma=value)
                        elif filter_type == 1:
                            res_2d = filters.median_blur_filter(slice_2d, value)
                        elif filter_type == 2:
                            res_2d = filters.mean_blur_filter(slice_2d, value)
                        elif filter_type == 3:
                            res_2d = filters.sharpening_filter(slice_2d, value)
                        elif filter_type == 4:
                            res_2d = filters.despeckle_filter(slice_2d, value)
                        elif filter_type == 5:
                            res_2d = filters.border_detection_filter(slice_2d, value=value)
                        else:
                            return

                        # Place it back
                        if axis == 0:
                            result[i, :, :] = res_2d
                        elif axis == 1:
                            result[:, i, :] = res_2d
                        else:
                            result[:, :, i] = res_2d

                # Don't set self.matrix here - that would overwrite self._matrix
                # (the original image). Instead, stash the result for _after_filter.
                self._pending_filter_result = result.astype(dtype)
            finally:
                import wx

                wx.CallAfter(self._after_filter, filter_type, value, dimension, orientation)

        thread = threading.Thread(target=_run_filter, daemon=True)
        thread.start()

    def _after_filter(self, filter_type=None, value=None, dimension="3D", orientation="Axial"):
        """Called on the main thread after filter completes."""
        self._is_filtering = False

        # Add the new filtered version to the project
        proj = Project()
        filtered_label = _("Filtered")
        n_filtered = sum(1 for lbl, _mat in proj.image_versions if lbl.startswith(filtered_label))
        label = f"{filtered_label} {n_filtered + 1}"
        # Write the filtered data to a temporary memmap disk file so that multi-core
        # 3D surface generators can access it instead of silently falling back.
        import os
        import tempfile

        # Get the result produced by the filter thread
        result = getattr(self, "_pending_filter_result", None)
        if result is None:
            return
        self._pending_filter_result = None

        fd_v, temp_v = tempfile.mkstemp(suffix=".dat")
        os.close(fd_v)
        filtered_mat = np.memmap(temp_v, shape=result.shape, dtype=result.dtype, mode="w+")
        filtered_mat[:] = result[:]
        filtered_mat.flush()

        proj.image_versions.append((label, filtered_mat))

        if filter_type is not None:
            # 0: Gaussian, 1: Median, 2: Mean, 3: Sharpen, 4: Despeckle, 5: Sobel
            filter_names = {
                0: "gaussian",
                1: "median",
                2: "mean",
                3: "sharpen",
                4: "despeckle",
                5: "sobel",
            }
            fname = filter_names.get(filter_type, "unknown")
            if not hasattr(proj, "image_versions_meta"):
                proj.image_versions_meta = {}
            derived_from = getattr(self, "current_image_label", "original")
            proj.image_versions_meta[label] = {
                "applied_filter": fname,
                "sigma_smooth": str(value),
                "derived": derived_from,
                "dimension": dimension,
                "orientation": orientation,
            }

        import wx

        wx.BeginBusyCursor()
        try:
            # Update histogram and center for the filtered image.
            # Previously this happened via the matrix setter in _run_filter, but now
            # we bypass the setter there to protect self._matrix (the original image).
            i, e = filtered_mat.min(), filtered_mat.max()
            r = int(e) - int(i)
            if r > 0:
                self.histogram = np.histogram(filtered_mat, r, (i, e))[0]
            self.center = [(s * d / 2.0) for (d, s) in zip(filtered_mat.shape[::-1], self.spacing)]

            # Fix 1: Switch to the newly created filtered image label FIRST, so that
            # any mask creation or viewer updates triggered below use the correct image matrix!
            self.current_image_label = label

            # Must discard cached VTK buffers so viewers re-read the updated matrix
            self.discard_all_buffers()

            # Create a new mask for the new filtered image
            self.create_new_mask(name=None, show=True, derived_from=label)

            # Fix 2: Commit the filtered state to the auto-backup SYNCHRONOUSLY.
            #
            # Why synchronous (blocking), not a background thread?
            # ----------------------------------------------------------
            # On macOS, Ctrl+C sends SIGINT which kills the process via the
            # kernel (exit code 130 = 128 + SIGINT). Python's cleanup code
            # (threading._shutdown, atexit) does NOT run. Both daemon AND
            # non-daemon threads are killed immediately. The ONLY way to
            # guarantee the backup is written before the process can die is
            # to complete the write synchronously on the main thread.
            #
            # Why doesn't this freeze the UI for long?
            # ----------------------------------------------------------
            # CreateAutoBackup uses compress=False (uncompressed tar).
            # Writing ~110MB of uncompressed data to NVMe SSD on M2:
            # < 0.5 seconds — well within user-acceptable limits.
            import invesalius.constants as const
            import invesalius.session as ses

            session = ses.Session()
            session.SetConfig("project_status", const.PROJECT_STATUS_CHANGED)
            session._has_unsaved_changes = True
            session._last_backup_time = 0.0
            # Blocking call — returns only after backup is fully on disk.
            session._safe_create_backup()

            Publisher.sendMessage("Reload actual slice")
            Publisher.sendMessage("Update slice viewer")
            Publisher.sendMessage("Refresh viewer")
            Publisher.sendMessage("Render volume viewer")
            Publisher.sendMessage("Image filter done")
        finally:
            wx.EndBusyCursor()

    def __switch_active_image(self, matrix):
        """Swap the active volume to a previously stored image version.

        Called when the user selects a row in the Images notebook tab.
        *matrix* is a numpy array previously snapshotted by ImagePage.
        """
        import wx

        wx.BeginBusyCursor()
        try:
            if self.matrix is not None:
                # Swap reference instead of overwriting memory to avoid corruption
                self.matrix = matrix

                # Invalidate threshold flags in the current mask to ensure stability
                # across image versions.
                # Synchronously re-threshold the entire volume so the background mask
                # matches the new image immediately, preserving manual edits (254)
                # and preventing lazy-evaluation partial-update stripe artifacts.
                # Note: We skip re-thresholding if the mask has been manually edited (was_edited),
                # because 3D edits use 0/255 values rather than 253/254 and would be destroyed.
                if self.current_mask and not getattr(self.current_mask, "was_edited", False):
                    self.current_mask.matrix[:, 0, 0] = 0
                    self.current_mask.matrix[0, :, 0] = 0
                    self.current_mask.matrix[0, 0, :] = 0
                    self.current_mask.matrix.flush()
                    self.do_threshold_to_all_slices(self.current_mask)

                self.discard_all_buffers()
                Publisher.sendMessage("Reload actual slice")
                Publisher.sendMessage("Update slice viewer")
                Publisher.sendMessage("Refresh viewer")
                Publisher.sendMessage("Render volume viewer")
        finally:
            wx.EndBusyCursor()

    def __bake_masks_for_image(self, label, matrix):
        """Force full evaluation of masks derived from the specified image label."""
        import wx

        wx.BeginBusyCursor()
        try:
            proj = Project()
            for mask in proj.mask_dict.values():
                if getattr(mask, "derived_from", "Original") == label:
                    self.do_threshold_to_all_slices(mask=mask, target_matrix=matrix)
                    mask.was_edited = True
        finally:
            wx.EndBusyCursor()

    def __switch_active_image_by_label(self, label):
        """Find an image version by label and switch to it if not already active."""
        if label == self.current_image_label:
            return

        import wx

        wx.BeginBusyCursor()
        try:
            proj = Project()
            for lbl, mat in proj.image_versions:
                if lbl == label:
                    self.current_image_label = label
                    if label == "original":
                        # Restore _matrix to the original memmap stored in image_versions
                        # (which is the same object as _matrix or a disk-backed copy).
                        # Do NOT call the matrix setter — it would re-check is_filtered
                        # and may overwrite _matrix with a plain ndarray losing .filename.
                        self._matrix = mat
                    else:
                        # For filtered versions call the setter to update histograms.
                        self.matrix = mat

                    # Maintainer fix: synchronize mask with the newly selected image view.
                    # If the currently active mask doesn't belong to this image version,
                    # search for one that does and switch to it BEFORE re-evaluating the volume.
                    # This prevents the previous image's mask (along with its manual edits)
                    # from being incorrectly re-thresholded against the new image matrix.
                    if (
                        self.current_mask
                        and getattr(self.current_mask, "derived_from", "Original") != label
                    ):
                        for mask_idx, mask in proj.mask_dict.items():
                            if getattr(mask, "derived_from", "Original") == label:
                                Publisher.sendMessage("Change mask selected", index=mask_idx)
                                Publisher.sendMessage("Select mask name in combo", index=mask_idx)
                                Publisher.sendMessage("Show mask", index=mask_idx, value=True)
                                break

                    self.__switch_active_image(mat)
                    Publisher.sendMessage("Update image version selection", label=label)

                    break
        finally:
            wx.EndBusyCursor()


def _conv_area(x: np.ndarray, sx: float, sy: float, sz: float) -> float:
    x = x.reshape((3, 3, 3))
    if x[1, 1, 1]:
        kernel = np.zeros((3, 3, 3))
        kernel[1, 1, 1] = 2 * sx * sy + 2 * sx * sz + 2 * sy * sz
        kernel[0, 1, 1] = -(sx * sy)
        kernel[2, 1, 1] = -(sx * sy)

        kernel[1, 0, 1] = -(sx * sz)
        kernel[1, 2, 1] = -(sx * sz)

        kernel[1, 1, 0] = -(sy * sz)
        kernel[1, 1, 2] = -(sy * sz)

        return (x * kernel).sum()
    else:
        return 0
