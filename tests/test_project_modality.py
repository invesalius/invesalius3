import pytest

from invesalius.project import Project


@pytest.fixture
def project():
    # Project is a singleton: give each test a fresh one, then put the old one back.
    previous = Project.instance
    Project.instance = None
    yield Project()
    Project.instance = previous


@pytest.mark.parametrize(
    "modality, presets_table",
    [
        ("MR", "thresh_mri"),  # DICOM Modality (0008,0060)
        ("MRI", "thresh_mri"),  # set by the NIfTI importer
        ("CT", "thresh_ct"),
    ],
)
def test_threshold_presets_follow_modality(project, modality, presets_table):
    project.SetAcquisitionModality(modality)

    assert project.threshold_modes is getattr(project.presets, presets_table)
    assert project.modality == modality  # stored as given, so .inv3 files keep it
