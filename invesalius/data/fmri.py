"""Frame-wise NIfTI overlays for already registered structural and functional images."""

import shutil
import tempfile
from contextlib import ExitStack, suppress
from math import prod

import nibabel as nib
import numpy as np
from scipy.ndimage import affine_transform, map_coordinates

from invesalius.data.time_series import TimeAxis


def _affine(value):
    matrix = np.asarray(value, dtype=float)
    if (
        matrix.shape != (4, 4)
        or not np.isfinite(matrix).all()
        or not np.allclose(matrix[3], [0, 0, 0, 1])
        or np.linalg.matrix_rank(matrix[:3, :3]) != 3
    ):
        raise ValueError("A valid spatial affine is required.")
    return matrix


class FMRISeries:
    """Keep the original proxy and sample only the requested volume."""

    def __init__(self, image):
        if not isinstance(image, nib.Nifti1Image | nib.Nifti2Image) or image.ndim not in (3, 4):
            raise ValueError("Expected a 3D or 4D NIfTI image.")
        self.image = image
        self._data = image.dataobj
        self._overlap_xyz = None
        self.percent = False
        self.mean = None
        self.axis = TimeAxis(0, 1, 1)
        if image.ndim == 4:
            scale = {"sec": 1, "msec": 1e-3, "usec": 1e-6}.get(image.header.get_xyzt_units()[1])
            if scale is None:
                raise ValueError("Specify the NIfTI time unit (s, ms or us) before importing.")
            self.axis = TimeAxis(
                float(image.header["toffset"]) * scale,
                float(image.header.get_zooms()[3]) * scale,
                image.shape[3],
            )

    def read_frame(self, index):
        index = self.axis.check_index(index)
        proxy = self._data
        return np.asarray(proxy[..., index] if self.image.ndim == 4 else proxy, dtype=np.float32)

    def prepare_display(self, progress):
        with ExitStack() as stack:
            cache = None
            # Gzip seeks can decompress the entire run again, including on crosshair moves.
            path = self.image.get_filename() or ""
            if self.axis.n_frames > 1 and path.lower().endswith(".gz"):
                with suppress(OSError):
                    required = prod(self.image.shape) * np.dtype(np.float32).itemsize
                    if required < shutil.disk_usage(tempfile.gettempdir()).free:
                        cache = stack.enter_context(tempfile.TemporaryFile(buffering=0))
            return self._scan_frames(progress, cache)

    def _scan_frames(self, progress, cache):
        low = high = 0.0
        if self.axis.n_frames > 1:
            self.mean = np.zeros(self.image.shape[:3], dtype=np.float64, order="F")
        self.global_rms = np.empty(self.axis.n_frames)
        for index in range(self.axis.n_frames):
            frame = self.read_frame(index)
            if self.mean is not None:
                self.mean += frame
            samples = frame[np.isfinite(frame)]
            if not samples.size:
                raise ValueError(f"No finite functional samples in volume {index + 1}.")
            low = min(low, float(samples.min()))
            high = max(high, float(samples.max()))
            self.global_rms[index] = np.sqrt(np.square(samples, dtype=np.float64).mean())
            if cache is not None:
                try:
                    if cache.write(frame.tobytes(order="F")) != frame.nbytes:
                        cache = None
                except OSError:
                    cache = None
            if not progress(index + 1):
                return False
        if cache is not None:
            with suppress(OSError):
                self._data = np.memmap(
                    cache, dtype=np.float32, mode="r", shape=self.image.shape, order="F"
                )
        maximum = max(-low, high) or 1.0
        if self.mean is not None:
            self.mean /= self.axis.n_frames
            self.mean = self.mean.astype(np.float32)
        self.value_range = (-maximum if low < 0 else 0.0, maximum)
        self.color_limits = (0.0, maximum / 2, maximum)
        self.colormap = "bwr" if low < 0 else "hot"
        self.other_scale = ((-10.0, 10.0), (0.0, 1.5, 3.0), "bwr")
        return True

    def toggle_percent(self):
        if self.mean is None:
            raise ValueError("Percent signal change requires a time series.")
        scale = self.value_range, self.color_limits, self.colormap
        self.value_range, self.color_limits, self.colormap = self.other_scale
        self.other_scale = scale
        self.percent = not self.percent

    def _mapping(self, shape_zyx, structural_affine, functional_to_structural=None):
        """Map structural XYZ voxels to native functional voxels via RAS millimeters."""
        if not (self.image.header["sform_code"] or self.image.header["qform_code"]):
            raise ValueError("NIfTI requires a coded sform or qform.")
        if self.image.header.get_xyzt_units()[0] not in ("unknown", "mm"):
            raise ValueError("Convert the functional image to millimeters first.")
        source = _affine(self.image.affine)
        if functional_to_structural is not None:
            source = _affine(functional_to_structural) @ source
        mapping = np.linalg.solve(source, _affine(structural_affine))
        if self.image.shape[:3] == tuple(shape_zyx[::-1]) and np.allclose(
            mapping, np.eye(4), atol=1e-6, rtol=0
        ):
            return None
        return mapping

    def overlay(self, index, shape_zyx, structural_affine, functional_to_structural=None):
        mapping = self._mapping(shape_zyx, structural_affine, functional_to_structural)
        shape = tuple(shape_zyx[::-1])
        frame = self.read_frame(index)
        if mapping is not None:
            frame = affine_transform(frame, mapping, output_shape=shape, order=1, cval=np.nan)
        if not np.isfinite(frame).any():
            raise ValueError("No finite functional samples overlap the structural grid.")
        return frame.transpose(2, 1, 0)[:, ::-1, :]

    def slice_reader(self, index, shape_zyx, structural_affine):
        mapping = self._mapping(shape_zyx, structural_affine)
        frame = self.read_frame(index)
        shape = tuple(shape_zyx[::-1])
        if mapping is None:
            if not np.isfinite(frame).any():
                raise ValueError("No finite functional samples overlap the structural grid.")
        else:
            # Recheck a known overlapping voxel before scanning partial fields of view.
            xyz = self._overlap_xyz
            if xyz is None or np.any(xyz >= shape):
                xyz = np.array(shape) // 2
            point = nib.affines.apply_affine(mapping, xyz)
            sample = map_coordinates(frame, point[:, None], order=1, cval=np.nan)
            if not np.isfinite(sample[0]):
                full = self.overlay(index, shape_zyx, structural_affine)
                z, y, x = np.unravel_index(np.isfinite(full).argmax(), shape_zyx)
                self._overlap_xyz = np.array([x, shape[1] - 1 - y, z])

        def read_slice(orientation, number):
            axis = {"SAGITAL": 0, "CORONAL": 1, "AXIAL": 2}[orientation]
            if axis == 1:
                number = shape[1] - 1 - number

            def sample(volume):
                if mapping is None:
                    region = [slice(None)] * 3
                    region[axis] = number
                    return volume[tuple(region)]
                size = list(shape)
                size[axis] = 1
                offset = mapping[:3, 3] + mapping[:3, axis] * number
                return affine_transform(
                    volume, mapping[:3, :3], offset, output_shape=size, order=1, cval=np.nan
                ).squeeze(axis)

            plane = sample(frame)
            if self.percent:
                plane = percent_change(plane, sample(self.mean))
            if axis != 1:
                plane = np.flip(plane, axis=1 if axis == 2 else 0)
            return display_frame(plane.T, self.value_range)[0]

        read_slice.frame = frame
        return read_slice

    def vertex_trace(self, weights):
        if not weights.nnz:
            return None
        indices = np.array(np.unravel_index(weights.indices, self.image.shape[:3], order="F"))
        start = indices.min(axis=1)
        region = tuple(slice(a, b + 1) for a, b in zip(start, indices.max(axis=1)))
        block = np.asarray(self._data[region], dtype=np.float32)
        values = weights.data @ block[tuple(indices - start[:, None])]
        return values if np.isfinite(values).all() else None

    def voxel_trace(self, xyz, shape_zyx, structural_affine):
        if self.axis.n_frames < 2 or any(
            i < 0 or i >= size for i, size in zip(xyz, shape_zyx[::-1])
        ):
            return None
        x, y, z = xyz
        voxel = (x, shape_zyx[1] - 1 - y, z)
        mapping = self._mapping(shape_zyx, structural_affine)
        if mapping is None:
            values = np.asarray(self._data[voxel], dtype=np.float32)
        else:
            point = nib.affines.apply_affine(mapping, voxel)
            if np.any(point < 0) or np.any(point > np.array(self.image.shape[:3]) - 1):
                return None
            # Read only the interpolation neighbourhood across time.
            origin = np.floor(point).astype(int)
            region = tuple(slice(i, i + 2) for i in origin)
            block = np.asarray(self._data[region], dtype=np.float32)
            coords = np.empty((4, self.axis.n_frames))
            coords[:3] = (point - origin)[:, None]
            coords[3] = np.arange(self.axis.n_frames)
            values = map_coordinates(block, coords, order=1)
        return values if np.isfinite(values).all() else None


def percent_change(values, mean):
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.where(mean > 0, (values - mean) / mean * 100, np.nan)


def display_frame(frame, limits=None):
    """Reserve zero for background and keep the first frame's scale during playback."""
    valid = np.isfinite(frame) & (frame != 0)
    out = np.zeros(frame.shape, dtype=np.uint8)
    if valid.any():
        values = frame[valid].astype(float)
        if limits is None:
            limits = min(0, values.min()), max(0, values.max())
        low, high = limits
        out[valid] = 1 + np.clip((values - low) / (high - low) * 254, 0, 254)
    return out, limits


def structural_grid(world_to_slice, spacing):
    """Undo the inverse, scale-free transform stored by Control.OpenOtherFiles."""
    spacing = np.asarray(spacing, dtype=float)
    if spacing.shape != (3,) or not np.isfinite(spacing).all() or np.any(spacing <= 0):
        raise ValueError("Invalid structural spacing.")
    return np.linalg.inv(_affine(world_to_slice)) @ np.diag([*spacing, 1])
