# slice_ has to be imported before project to avoid a circular import.
from invesalius.data.slice_ import Slice  # noqa: F401
from invesalius.project import Project


def test_close_removes_dynamic_project_attributes():
    project = Project()
    original_state = project.__dict__.copy()

    try:
        project.dicom_sample = object()
        project.matrix_shape = (10, 20, 30)
        project.matrix_filename = "temporary.dat"

        project.Close()

        assert not hasattr(project, "dicom_sample")
        assert not hasattr(project, "matrix_shape")
        assert not hasattr(project, "matrix_filename")
        assert hasattr(project, "mask_dict")
    finally:
        # Restore the singleton so this test cannot contaminate other tests.
        project.__dict__.clear()
        project.__dict__.update(original_state)
