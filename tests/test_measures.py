from types import SimpleNamespace

import pytest

pytest.importorskip("wx")

from vtkmodules.vtkFiltersSources import vtkSphereSource

import invesalius.constants as const
from invesalius.data import measures


def make_sphere(center):
    source = vtkSphereSource()
    source.SetCenter(center)
    source.SetRadius(10)
    source.SetThetaResolution(16)
    source.SetPhiResolution(16)
    source.Update()
    return source.GetOutput()


@pytest.fixture
def spheres(monkeypatch):
    near, far = make_sphere((0, 0, 0)), make_sphere((100, 0, 0))
    # The far surface comes first, so that taking the first one fails
    surfaces = {0: SimpleNamespace(polydata=far), 1: SimpleNamespace(polydata=near)}
    project = SimpleNamespace(surface_dict=surfaces)
    monkeypatch.setattr(measures.prj, "Project", lambda: project)
    monkeypatch.setattr(measures.Publisher, "sendMessage", lambda *args, **kwargs: None)
    # Draw immediately, there is no wx event loop in the tests
    monkeypatch.setattr(measures.wx, "CallAfter", lambda function, *args: function(*args))
    return SimpleNamespace(near=near, far=far, project=project)


def load_curved(polydata, n_points, visible=True):
    points = [polydata.GetPoint(i) for i in (20, 60, 100, 140)[:n_points]]
    measurement = SimpleNamespace(
        type=const.CURVED_LINEAR,
        location=const.SURFACE,
        colour=(1, 0, 0),
        points=points,
        value=50.0,
        visible=visible,
    )
    manager = SimpleNamespace(measures=[], current=None)
    measures.MeasurementManager._load_measurements(manager, {0: measurement})
    return manager.measures[0][1]


def test_find_nearest_surface(spheres):
    points = [spheres.near.GetPoint(i) for i in (20, 60)]
    assert measures.find_nearest_surface(points, max_distance=1.0) is spheres.near


def test_find_nearest_surface_ignores_distant_surfaces(spheres):
    assert measures.find_nearest_surface([(50, 0, 0)], max_distance=1.0) is None


@pytest.mark.parametrize("multi_point_setting", [False, True])
@pytest.mark.parametrize("n_points", [2, 3, 4])
def test_curved_measurement_is_reloaded(monkeypatch, spheres, n_points, multi_point_setting):
    session = SimpleNamespace(GetConfig=lambda key, default=None: multi_point_setting)
    monkeypatch.setattr(measures.ses, "Session", lambda: session)

    mr = load_curved(spheres.near, n_points)

    assert isinstance(mr, measures.GeodesicMeasure)
    assert mr.surface_polydata is spheres.near
    assert len(mr.points) == n_points
    assert mr.IsComplete()
    assert mr.GetValue() > 0
    assert mr.GetValue() != 50.0  # measured again on the surface


@pytest.mark.parametrize("n_points", [2, 3])
def test_curved_measurement_keeps_value_without_surface(spheres, n_points):
    spheres.project.surface_dict = {}

    mr = load_curved(spheres.near, n_points)

    assert mr.GetValue() == 50.0
    assert mr.line_actor is not None
    assert mr.text_actor is not None


def test_hidden_curved_measurement_stays_hidden(spheres):
    mr = load_curved(spheres.near, 4, visible=False)

    actors = mr.GetActors()
    assert len(actors) == 6  # four points, line and text
    assert not any(actor.GetVisibility() for actor in actors)
