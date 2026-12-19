import nibabel as nib
import numpy as np
from scipy.sparse import csr_matrix, vstack


class FreeSurferCortex:
    def __init__(self, directory):
        from invesalius.data.source_reconstruction import (
            read_freesurfer_mesh,
            read_matching_surface,
        )

        config = {f"{side}_surface": f"surf/{side}.pial" for side in ("lh", "rh")}
        if (directory / "mri/orig.mgz").is_file():
            config["mri"] = "mri/orig.mgz"
        points, self.triangles, sizes, files, transform = read_freesurfer_mesh(config, directory)
        if len(files["white"]) != 2:
            raise ValueError("Both surf/lh.white and surf/rh.white are required.")
        self.points = {"pial": nib.affines.apply_affine(transform, points)}
        for kind in ("white", "inflated"):
            if len(files[kind]) == 2:
                self.points[kind] = read_matching_surface(
                    files[kind], kind, sizes, self.triangles, transform
                )
        self.points["mid"] = (self.points["white"] + self.points["pial"]) / 2
        self.hemispheres = np.repeat([0, 1], sizes)

    def project(self, image):
        return CorticalProjection(
            image.shape[:3], self.points["pial"], np.linalg.inv(image.affine), self.points["white"]
        )


class CorticalProjection:
    def __init__(self, shape, points, to_voxel, inner=None):
        shape = tuple(shape)
        if points.ndim != 2 or points.shape[1] != 3 or not len(points):
            raise ValueError("Expected a nonempty surface with XYZ coordinates.")
        if inner is not None and inner.shape != points.shape:
            raise ValueError("Cortical surfaces must have matching vertices.")
        corners = np.indices((2, 2, 2)).reshape(3, -1).T
        blocks = []
        for start in range(0, len(points), 8192):
            region = slice(start, start + 8192)
            xyz = points[region, None, :].astype(float)
            if inner is not None:
                depth = np.linspace(0, 1, 6)[None, :, None]
                xyz = xyz + depth * (inner[region, None, :] - xyz)
            coords = nib.affines.apply_affine(to_voxel, xyz)
            if not np.isfinite(coords).all():
                raise ValueError("Invalid cortical coordinates.")
            valid = ((coords >= 0) & (coords <= np.asarray(shape) - 1)).all(axis=2)
            rows = np.nonzero(valid)[0]
            samples = coords[valid]
            low = np.floor(samples).astype(int)
            fraction = (samples - low)[:, None, :]
            ijk = np.minimum(low[:, None, :] + corners, np.asarray(shape) - 1)
            cols = np.ravel_multi_index(ijk.transpose(2, 0, 1), shape, order="F")
            weights = np.where(corners, fraction, 1 - fraction).prod(axis=2)
            weights /= valid.sum(axis=1)[rows, None]
            block = csr_matrix(
                (weights.astype(np.float32).ravel(), (np.repeat(rows, 8), cols.ravel())),
                shape=(len(xyz), np.prod(shape)),
            )
            block.eliminate_zeros()
            blocks.append(block)
        self.weights = vstack(blocks, format="csr")
        self.missing = np.diff(self.weights.indptr) == 0
        if self.missing.all():
            raise ValueError(
                "The surface does not overlap the functional volume. Check registration."
            )

    def sample(self, frame):
        values = self.weights @ frame.ravel(order="F")
        values[self.missing] = np.nan
        return values
