from types import SimpleNamespace
from unittest.mock import Mock

import wx
from vtkmodules.vtkRenderingCore import vtkRenderer, vtkRenderWindow

from invesalius.gui.widgets.canvas_renderer import CanvasRendererCTX


def test_overlay_hides_when_empty_and_crops_visible_content():
    app = wx.App.Get() or wx.App(False)
    window = vtkRenderWindow()
    window.SetSize(40, 30)
    renderer = vtkRenderer()
    window.AddRenderer(renderer)
    canvas = CanvasRendererCTX(SimpleNamespace(interactor=Mock()), renderer, renderer)

    canvas.OnPaint(None, None)
    assert not canvas.actor.GetVisibility()

    element = SimpleNamespace(
        layer=0,
        draw_to_canvas=lambda gc, ctx: ctx.draw_circle(
            (12, 10), radius=3, fill_colour=(255, 0, 0, 255)
        ),
    )
    canvas.draw_list.append(element)
    canvas.OnPaint(None, None)
    assert canvas.actor.GetVisibility()
    left, right, bottom, top = canvas.mapper.GetCustomDisplayExtents()
    assert 0 < left < 12 < right < 39
    assert 0 < bottom < 10 < top < 29
    assert canvas.actor.GetPosition() == (left, bottom)

    canvas.draw_list.clear()
    canvas.OnPaint(None, None)
    assert not canvas.actor.GetVisibility()
    assert canvas._ordered_draw_list == []

    canvas.draw_list.append(element)
    canvas.OnPaint(None, None)
    assert canvas.actor.GetVisibility()
    assert app is not None
