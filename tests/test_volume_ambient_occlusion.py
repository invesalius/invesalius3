import ast
import types
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from vtkmodules.vtkCommonCore import vtkVersion
from vtkmodules.vtkRenderingCore import vtkVolumeProperty
from vtkmodules.vtkRenderingVolumeOpenGL2 import vtkOpenGLGPUVolumeRayCastMapper


def _load_methods(rel_path, class_name, method_names, extra_globals=None):
    source = Path(rel_path).read_text(encoding="utf-8")
    tree = ast.parse(source)
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == class_name)
    funcs = [n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name in method_names]
    mod = ast.Module(body=funcs, type_ignores=[])
    ns = dict(extra_globals or {})
    exec(compile(mod, rel_path, "exec"), ns)
    return ns


def _make_volume_harness(vtk_ver=vtkVersion):
    publisher = SimpleNamespace(sendMessage=Mock())
    shading = {
        "Default": {
            "ambient": 0.15,
            "diffuse": 0.9,
            "specular": 0.3,
            "specularPower": 15,
        }
    }
    ns = _load_methods(
        "invesalius/data/volume.py",
        "Volume",
        {"SetShading", "ApplyAmbientOcclusion", "OnSetAmbientOcclusion"},
        extra_globals={"vtkVersion": vtk_ver, "Publisher": publisher, "SHADING": shading},
    )
    mapper = vtkOpenGLGPUVolumeRayCastMapper()
    props = vtkVolumeProperty()
    vol = SimpleNamespace(
        config={"useShading": False, "shading": "Default"},
        volume_mapper=mapper,
        volume_properties=props,
        ambient_occlusion_enabled=False,
    )
    for name, fn in ns.items():
        if isinstance(fn, types.FunctionType):
            setattr(vol, name, fn.__get__(vol))
    return vol, publisher


def test_apply_ambient_occlusion_enables_and_disables_on_real_vtk_mapper():
    vol, publisher = _make_volume_harness()

    assert vol.ApplyAmbientOcclusion(enabled=True) is True
    assert vol.ambient_occlusion_enabled is True
    assert vol.volume_mapper.GetGlobalIlluminationReach() == 0.5
    assert vol.volume_mapper.GetVolumetricScatteringBlending() == 1.0
    assert vol.volume_properties.GetShade() == 1

    # Preset refresh while AO is enabled should keep shading on.
    vol.SetShading()
    assert vol.volume_properties.GetShade() == 1

    vol.OnSetAmbientOcclusion(enabled=False)
    assert vol.ambient_occlusion_enabled is False
    assert vol.volume_mapper.GetGlobalIlluminationReach() == 0.0
    assert vol.volume_mapper.GetVolumetricScatteringBlending() == 0.0
    assert vol.volume_properties.GetShade() == 0
    publisher.sendMessage.assert_called_once_with("Render volume viewer")


def test_apply_ambient_occlusion_rejects_vtk_below_9():
    fake_vtk_ver = SimpleNamespace(GetVTKMajorVersion=lambda: 8)
    vol, _ = _make_volume_harness(vtk_ver=fake_vtk_ver)

    assert vol.ApplyAmbientOcclusion(enabled=True) is False
    assert vol.volume_mapper.GetGlobalIlluminationReach() == 0.0


def _make_viewer_harness():
    publisher = SimpleNamespace(sendMessage=Mock())
    wx_stub = SimpleNamespace(MessageBox=Mock(), OK=1, ICON_WARNING=2)
    const_stub = SimpleNamespace(
        STATE_MEASURE_DISTANCE=1,
        STATE_MEASURE_ANGLE=2,
        STATE_MEASURE_CURVED_LINEAR=3,
        STATE_MEASURE_ANNOTATION=4,
    )
    ns = _load_methods(
        "invesalius/data/viewer_volume.py",
        "Viewer",
        {"_is_ssao_supported", "_EnableSSAO", "_DisableSSAO"},
        extra_globals={
            "Publisher": publisher,
            "wx": wx_stub,
            "_": lambda s: s,
            "const": const_stub,
        },
    )
    viewer = SimpleNamespace(
        _disposed=False,
        ssao_enabled=False,
        ssao_pass=None,
        ssao_before_measurement=False,
        surface_added=False,
        raycasting_volume=True,
        ren=SimpleNamespace(SetPass=Mock()),
        UpdateRender=Mock(),
    )
    for name, fn in ns.items():
        if callable(fn):
            setattr(viewer, name, fn.__get__(viewer))
    return viewer, publisher, wx_stub


def test_enable_ssao_shows_warning_when_vtk_below_9():
    viewer, publisher, wx_stub = _make_viewer_harness()
    viewer._is_ssao_supported = lambda: False

    viewer._EnableSSAO()

    assert viewer.ssao_enabled is False
    wx_stub.MessageBox.assert_called_once()
    assert "VTK 9" in wx_stub.MessageBox.call_args[0][0]
    publisher.sendMessage.assert_called_once_with("SSAO preference changed", enabled=False)


def test_enable_and_disable_ssao_for_volume_rendering():
    viewer, publisher, wx_stub = _make_viewer_harness()

    viewer._EnableSSAO()
    assert viewer.ssao_enabled is True
    assert viewer.ssao_pass is None
    wx_stub.MessageBox.assert_not_called()
    publisher.sendMessage.assert_called_with("Set volume ambient occlusion", enabled=True)
    viewer.UpdateRender.assert_called_once()

    viewer._DisableSSAO()
    assert viewer.ssao_enabled is False
    viewer.ren.SetPass.assert_not_called()
    publisher.sendMessage.assert_called_with("Set volume ambient occlusion", enabled=False)
