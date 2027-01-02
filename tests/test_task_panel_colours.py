import sys
from types import SimpleNamespace

import pytest
import wx

from invesalius.gui import task_navigator, task_slice


@pytest.mark.parametrize(
    ("panel_type", "args", "link_label"),
    [
        (task_slice.InnerTaskPanel, (), "Create new mask"),
        (task_navigator.ImportsPage, (None,), "Import DICOM images..."),
    ],
)
@pytest.mark.parametrize("dark", [False, True])
def test_macos_task_panels_use_readable_colours(monkeypatch, panel_type, args, link_label, dark):
    app = wx.GetApp() or wx.App(False)
    frame = wx.Frame(None)
    background = wx.Colour(40, 40, 40)
    foreground = wx.Colour(240, 240, 240)
    system_colours = {
        wx.SYS_COLOUR_WINDOW: background,
        wx.SYS_COLOUR_WINDOWTEXT: foreground,
        wx.SYS_COLOUR_MENUBAR: background,
    }
    get_colour = wx.SystemSettings.GetColour
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(
        wx.SystemSettings, "GetAppearance", lambda: SimpleNamespace(IsDark=lambda: dark)
    )
    monkeypatch.setattr(
        wx.SystemSettings, "GetColour", lambda key: system_colours.get(key) or get_colour(key)
    )
    monkeypatch.setattr(task_navigator.ImportsPage, "LoadRecentProjects", lambda self: None)

    try:
        panel = panel_type(frame, *args)
        assert panel.GetBackgroundColour() == (background if dark else wx.WHITE)
        link = wx.FindWindowByLabel(link_label, panel)
        assert link.GetForegroundColour() == (foreground if dark else wx.BLACK)
    finally:
        frame.Destroy()
        app.ProcessPendingEvents()
