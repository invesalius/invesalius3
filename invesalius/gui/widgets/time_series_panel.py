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

"""Display sampled signals and playback controls on a shared VTK time axis.

Keep seeking and timer handling here while callers supply samples and update their
own views. Potential applications include cortical source signals, scalp EEG channels
and fMRI voxel or region-of-interest time courses. The current integration displays
EEG/MEG global RMS and an optional selected-source trace.
"""

from math import floor, log10

import numpy as np
import vtkmodules.vtkRenderingContextOpenGL2  # noqa: F401
import vtkmodules.vtkRenderingFreeType  # noqa: F401
import vtkmodules.vtkRenderingOpenGL2  # noqa: F401
import wx
import wx.lib.platebtn as pbtn
import wx.svg
from vtkmodules.util.numpy_support import numpy_to_vtk, vtk_to_numpy
from vtkmodules.vtkChartsCore import vtkAxis, vtkChart, vtkChartXY
from vtkmodules.vtkCommonDataModel import vtkRectf, vtkTable
from vtkmodules.vtkRenderingContext2D import vtkPen
from vtkmodules.vtkRenderingCore import vtkTextActor
from vtkmodules.vtkViewsContext2D import vtkContextView
from vtkmodules.wx.wxVTKRenderWindowInteractor import wxVTKRenderWindowInteractor

from invesalius.i18n import tr as _


class TimeSeriesPanel(wx.Panel):
    """Plot a summary signal and an optional selected trace with playback controls.

    Handle seeking, speed and GUI timer events using the supplied Playback object.
    The caller owns signal loading and sample-dependent view updates; the panel
    keeps its chart cursor synchronized with the selected sample. Other applications
    can reuse this timing and interaction, adapting the EEG/MEG labels and RMS scale
    to their signals.
    """

    GRAPH_HEIGHT = 120
    CHART_MARGIN = 12
    AXIS_LABEL_GAP = 6
    GRAPH_OFFSET_Y = 12
    HEADER_Y = 0.9
    COLLAPSED_HEIGHT = 24

    def __init__(self, parent, title=None, *, fit_signal=False, signal_label=None):
        super().__init__(parent)
        self.title = title or _("Time series")
        self.signal_label = signal_label or _("RMS")
        self.summary_label = signal_label or _("Global RMS")
        self.fit_signal = fit_signal
        self.playback = None
        self.on_seek = self.on_tick = None
        self.on_select_dataset = None
        self._dataset_index = wx.NOT_FOUND
        self._dragging = False
        self._collapsed = False
        self._source_values = None
        self._source_plot = None
        self._zero_plot = None
        self._values = None
        self._display = None
        self._display_factor = 1.0
        self._measure = "amplitude"
        self._source_label = ""
        self.body = body = wx.Panel(self)
        for window in (self, body):
            window.SetBackgroundColour(wx.BLACK)
            window.SetForegroundColour(wx.Colour(190, 190, 190))
        # Reserve tick-label spacing without reducing the curve's height.
        canvas_height = self.GRAPH_HEIGHT + self.AXIS_LABEL_GAP
        self.canvas = wxVTKRenderWindowInteractor(body, -1, size=(100, canvas_height))
        self.canvas.SetMinSize((100, canvas_height))
        self.view = vtkContextView()
        self.view.SetRenderWindow(self.canvas.GetRenderWindow())
        self.view.SetInteractor(self.canvas.GetRenderWindow().GetInteractor())
        self.view.GetRenderer().SetBackground(0, 0, 0)
        self.chart = vtkChartXY()
        self.chart.SetInteractive(False)
        self.chart.SetShowLegend(False)
        self.chart.GetBackgroundBrush().SetColor(0, 0, 0, 255)
        self.chart.SetLayoutStrategy(vtkChart.FILL_RECT)
        self.view.GetScene().AddItem(self.chart)
        self._layout_observer = self.canvas.GetRenderWindow().AddObserver(
            "StartEvent", self._layout_chart
        )
        self.header = vtkTextActor()
        self.header.SetInput("^ " + self.title)
        self.header.GetPositionCoordinate().SetCoordinateSystemToNormalizedViewport()
        self.header.SetPosition(0.995, self.HEADER_Y)
        text = self.header.GetTextProperty()
        text.SetColor(0.75, 0.75, 0.75)
        text.SetFontSize(10)
        text.SetJustificationToRight()
        text.SetVerticalJustificationToTop()
        text.SetBackgroundOpacity(0)
        self.view.GetRenderer().AddActor2D(self.header)
        self.scale_label = vtkTextActor()
        self.scale_label.GetPositionCoordinate().SetCoordinateSystemToNormalizedViewport()
        self.scale_label.SetPosition(0.5, self.HEADER_Y)
        text = self.scale_label.GetTextProperty()
        text.SetColor(0.7, 0.7, 0.7)
        text.SetFontSize(10)
        text.SetJustificationToCentered()
        text.SetVerticalJustificationToTop()
        self.view.GetRenderer().AddActor2D(self.scale_label)
        for position in (vtkAxis.BOTTOM, vtkAxis.LEFT, vtkAxis.RIGHT):
            axis = self.chart.GetAxis(position)
            axis.SetBehavior(vtkAxis.FIXED)
            axis.SetNotation(vtkAxis.FIXED_NOTATION)
            axis.SetNumberOfTicks(5 if position == vtkAxis.BOTTOM else 3)
            axis.SetGridVisible(position == vtkAxis.LEFT)
            axis.GetPen().SetColor(90, 90, 90, 255)
            axis.GetGridPen().SetColor(30, 30, 30, 255)
            for text in (axis.GetLabelProperties(), axis.GetTitleProperties()):
                text.SetColor(
                    (170 / 255, 205 / 255, 145 / 255)
                    if position == vtkAxis.RIGHT
                    else (0.7, 0.7, 0.7)
                )
            axis.GetLabelProperties().SetFontSize(12)
            axis.GetTitleProperties().SetFontSize(16)
        self.chart.GetAxis(vtkAxis.RIGHT).SetVisible(False)
        self.chart.GetAxis(vtkAxis.BOTTOM).SetLabelOffset(self.AXIS_LABEL_GAP)
        self.chart.SetHiddenAxisBorder(self.CHART_MARGIN)
        self.canvas.Enable(1)
        self.canvas.SetName(self.title + ". " + _("Press H to hide or show the graph."))
        self.canvas.SetToolTip(_("Hide time series (H)"))
        self.canvas.Bind(wx.EVT_LEFT_DOWN, self._on_press)
        self.canvas.Bind(wx.EVT_MOTION, self._on_motion)
        self.canvas.Bind(wx.EVT_LEFT_UP, self._on_release)
        self.canvas.Bind(wx.EVT_MOUSE_CAPTURE_LOST, self._on_release)
        self.canvas.Bind(wx.EVT_CHAR_HOOK, self._on_key)

        self._icons = {}
        for name, path in {
            "previous": "M3 3h2v10H3z M12 3v10L5 8z",
            "play": "M5 3l8 5-8 5z",
            "pause": "M4 3h3v10H4z M9 3h3v10H9z",
            "next": "M11 3h2v10h-2z M4 3l7 5-7 5z",
        }.items():
            svg = (
                '<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16" viewBox="0 0 16 16">'
                f'<path fill="#b0b0b0" d="{path}"/></svg>'
            )
            self._icons[name] = wx.svg.SVGimage.CreateFromBytes(svg.encode()).ConvertToScaledBitmap(
                wx.Size(16, 16), self
            )
        self.previous = pbtn.PlateButton(
            body, bmp=self._icons["previous"], size=(28, 24), style=pbtn.PB_STYLE_SQUARE
        )
        self.play = pbtn.PlateButton(
            body, bmp=self._icons["play"], size=(28, 24), style=pbtn.PB_STYLE_SQUARE
        )
        self.next = pbtn.PlateButton(
            body, bmp=self._icons["next"], size=(28, 24), style=pbtn.PB_STYLE_SQUARE
        )
        for button, name in (
            (self.previous, _("Previous sample")),
            (self.play, _("Play")),
            (self.next, _("Next sample")),
        ):
            button.SetBackgroundColour(wx.BLACK)
            button.SetPressColor(wx.Colour(45, 45, 45))
            button.SetName(name)
            button.SetToolTip(name)
        self.speed = wx.Choice(
            body, choices=["0.01x", "0.05x", "0.1x", "0.25x", "0.5x", "1x", "2x", "4x"]
        )
        self.speed.SetBackgroundColour(wx.Colour(25, 25, 25))
        self.speed.SetForegroundColour(wx.Colour(176, 176, 176))
        self.speed.SetName(_("Playback speed"))
        self.speed.SetToolTip(_("Playback speed"))
        self.dataset = wx.Choice(body, size=(160, -1))
        self.dataset.SetBackgroundColour(wx.Colour(25, 25, 25))
        self.dataset.SetForegroundColour(wx.Colour(176, 176, 176))
        self.dataset.SetName(_("Data set"))
        self.dataset.SetToolTip(_("Select the data set to display"))
        self.dataset.Hide()
        self.position = wx.StaticText(body)
        self.position.SetForegroundColour(wx.Colour(190, 190, 190))
        self.axis_title = wx.StaticText(body, style=wx.ALIGN_CENTER)
        self.axis_title.SetForegroundColour(wx.Colour(178, 178, 178))
        font = self.axis_title.GetFont()
        font.SetPixelSize(wx.Size(0, 16))
        font.SetWeight(wx.FONTWEIGHT_BOLD)
        self.axis_title.SetFont(font)
        self.source_label = wx.StaticText(body, label=self.summary_label, style=wx.ALIGN_RIGHT)
        self.source_label.SetForegroundColour(wx.Colour(178, 178, 178))
        controls = wx.BoxSizer(wx.HORIZONTAL)
        for widget in (
            self.previous,
            self.play,
            self.next,
            self.speed,
            self.dataset,
            self.position,
        ):
            controls.Add(widget, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        footer = wx.BoxSizer(wx.HORIZONTAL)
        footer.Add(controls, 0, wx.ALIGN_CENTER_VERTICAL)
        footer.AddStretchSpacer()
        footer.Add(self.axis_title, 0, wx.ALIGN_CENTER_VERTICAL)
        footer.AddStretchSpacer()
        footer.Add(self.source_label, 0, wx.ALIGN_CENTER_VERTICAL)
        sizer = wx.BoxSizer(wx.VERTICAL)
        sizer.Add(
            self.canvas,
            1,
            wx.EXPAND | wx.LEFT | wx.RIGHT,
            16,
        )
        self._footer_item = sizer.Add(footer, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 4)
        body.SetSizer(sizer)
        outer = wx.BoxSizer(wx.VERTICAL)
        outer.Add(body, 1, wx.EXPAND)
        self.SetSizer(outer)

        self.timer = wx.Timer(self)
        self.Bind(wx.EVT_TIMER, self._on_timer, self.timer)
        self.previous.Bind(wx.EVT_BUTTON, lambda event: self._step(-1))
        self.next.Bind(wx.EVT_BUTTON, lambda event: self._step(1))
        self.play.Bind(wx.EVT_BUTTON, self._on_play)
        self.speed.Bind(wx.EVT_CHOICE, self._on_speed)
        self.dataset.Bind(wx.EVT_CHOICE, self._on_dataset)
        self.Bind(wx.EVT_WINDOW_DESTROY, self._on_destroy)

    def _layout_chart(self, render_window, event):
        width, height = render_window.GetSize()
        # Keep clipping bounds aligned with the chart's vertical offset.
        self.chart.SetSize(vtkRectf(0, -self.GRAPH_OFFSET_Y, width, height))

    def set_datasets(self, names, index, on_select):
        if tuple(self.dataset.GetItems()) != names:
            self.dataset.SetItems(names)
        self._dataset_index = index
        self.dataset.SetSelection(index)
        self.dataset.Enable(len(names) > 1)
        self.on_select_dataset = on_select
        if self.dataset.Show(bool(names)):
            self.body.Layout()

    def _signal_range(self, values, *, primary=False):
        high = float(np.max(values))
        low = float(np.min(values))
        if primary and not self.fit_signal and low >= 0:
            return 0.0, high * 1.1 or 1.0
        if not self.fit_signal:
            low, high = min(0.0, low), max(0.0, high)
        margin = (high - low) * 0.1 or 1.0
        return low - margin, high + margin

    def set_data(self, playback, values, on_seek, on_tick):
        self.clear()
        self.playback = playback
        self._values = values
        self.on_seek, self.on_tick = on_seek, on_tick
        axis = playback.axis
        self.time_scale = 1000 if axis.dt < 1 else 1
        self.time_unit = "ms" if self.time_scale == 1000 else "s"
        times = (axis.t0 + np.arange(axis.n_frames) * axis.dt) * self.time_scale
        self.chart.ClearPlots()
        self.table = vtkTable()
        for name, array in (("Time", times), ("Signal", values)):
            column = numpy_to_vtk(array, deep=True)
            column.SetName(name)
            self.table.AddColumn(column)
        curve = self.chart.AddPlot(vtkChart.LINE)
        curve.SetInputData(self.table, 0, 1)
        curve.SetColor(90, 185, 230, 255)
        curve.SetWidth(1.5)
        padding = axis.dt * self.time_scale / 2 if axis.n_frames == 1 else 0
        bottom = self.chart.GetAxis(vtkAxis.BOTTOM)
        bottom.SetTitle("")
        self.axis_title.SetLabel(_("Time") + f" ({self.time_unit})")
        bottom.SetRange(min(0.0, times[0] - padding), max(0.0, times[-1] + padding))
        ticks = np.linspace(bottom.GetMinimum(), bottom.GetMaximum(), 5)
        ticks[np.argmin(np.abs(ticks))] = 0.0
        bottom.SetCustomTickPositions(numpy_to_vtk(ticks, deep=True))
        left = self.chart.GetAxis(vtkAxis.LEFT)
        left.SetTitle(self.signal_label)
        limits = self._signal_range(values, primary=True)
        left.SetRange(*limits)
        for chart_axis in (bottom, left):
            low, high = chart_axis.GetMinimum(), chart_axis.GetMaximum()
            chart_axis.SetPrecision(max(0, 2 - floor(log10(high - low))))
        self.cursor_table = vtkTable()
        for name, array in (("Time", np.zeros(2)), ("Signal", np.array(limits))):
            column = numpy_to_vtk(array, deep=True)
            column.SetName(name)
            self.cursor_table.AddColumn(column)
        zero_time_table = vtkTable()
        zero_time_column = numpy_to_vtk(np.zeros(2), deep=True)
        zero_time_column.SetName("Time")
        zero_time_table.AddColumn(zero_time_column)
        zero_time_table.AddColumn(self.cursor_table.GetColumn(1))
        zero_time = self.chart.AddPlot(vtkChart.LINE)
        zero_time.SetInputData(zero_time_table, 0, 1)
        zero_time.SetColor(110, 110, 110, 180)
        zero_time.SetWidth(1.0)
        zero_time.GetPen().SetLineType(vtkPen.DOT_LINE)
        cursor = self.chart.AddPlot(vtkChart.LINE)
        cursor.SetInputData(self.cursor_table, 0, 1)
        cursor.SetColor(240, 155, 75, 255)
        cursor.SetWidth(1.0)
        self.speed.SetStringSelection(f"{playback.speed:g}x")
        self.sync()

    def set_display(self, factor, title, measure):
        display = factor, title, measure
        if self.playback is None or display == self._display:
            return
        self._display = display
        self._display_factor = factor
        self._measure = measure
        self.scale_label.SetInput(title)
        column = self.table.GetColumn(1)
        values = vtk_to_numpy(column)
        values[:] = self._values * factor
        column.Modified()
        self.table.Modified()
        low, high = self._signal_range(values, primary=True)
        left = self.chart.GetAxis(vtkAxis.LEFT)
        left.SetRange(low, high)
        left.SetPrecision(max(0, 2 - floor(log10(high - low))))
        cursor = self.cursor_table.GetColumn(1)
        cursor.SetValue(0, low)
        cursor.SetValue(1, high)
        cursor.Modified()
        self.cursor_table.Modified()
        if self._source_values is not None:
            source = self._source_values
            self._source_values = None
            self.set_source(source, self._source_label)
        self.chart.RecalculateBounds()

    def set_source(self, values, label):
        if self.playback is None or values is self._source_values:
            return
        for plot in (self._source_plot, self._zero_plot):
            if plot is not None:
                self.chart.RemovePlotInstance(plot)
        self._source_plot = self._zero_plot = None
        self._source_values = values
        self._source_label = label
        axis = self.chart.GetAxis(vtkAxis.RIGHT)
        axis.SetVisible(values is not None)
        if values is not None:
            displayed = np.asarray(values, dtype=np.float64) * self._display_factor
            low, high = self._signal_range(displayed)
            axis.SetTitle(_("Power") if self._measure == "power" else _("Amplitude"))
            bottom = self.chart.GetAxis(vtkAxis.BOTTOM)
            zero_table = vtkTable()
            for name, data in (
                ("Time", np.array([bottom.GetMinimum(), bottom.GetMaximum()])),
                ("Zero", np.zeros(2)),
            ):
                column = numpy_to_vtk(data, deep=True)
                column.SetName(name)
                zero_table.AddColumn(column)
            self._zero_plot = self.chart.AddPlot(vtkChart.LINE)
            self._zero_plot.SetInputData(zero_table, 0, 1)
            self.chart.SetPlotCorner(self._zero_plot, 1)
            self._zero_plot.SetColor(110, 110, 110, 180)
            self._zero_plot.SetWidth(1.0)
            self._zero_plot.GetPen().SetLineType(vtkPen.DOT_LINE)
            table = vtkTable()
            table.AddColumn(self.table.GetColumn(0))
            # STC values are big-endian; VTK needs native-endian values.
            column = numpy_to_vtk(displayed, deep=True)
            column.SetName("Source")
            table.AddColumn(column)
            self._source_plot = self.chart.AddPlot(vtkChart.LINE)
            self._source_plot.SetInputData(table, 0, 1)
            self.chart.SetPlotCorner(self._source_plot, 1)
            self._source_plot.SetColor(170, 205, 145, 255)
            self._source_plot.SetWidth(1.5)
            # Apply the full range after adding plots so their transforms use these bounds.
            axis.SetBehavior(vtkAxis.FIXED)
            axis.SetRange(low, high)
            axis.SetPrecision(max(0, 2 - floor(log10(high - low))))
            self.chart.RecalculateBounds()
            self.source_label.SetLabel(self.signal_label + " + " + label)
            self.source_label.SetForegroundColour(wx.Colour(170, 205, 145))
        else:
            self.source_label.SetLabel(self.summary_label)
            self.source_label.SetForegroundColour(wx.Colour(178, 178, 178))
        self.body.Layout()
        if self.canvas.IsShownOnScreen():
            self.canvas.Render()

    def sync(self):
        if self.playback is None:
            return
        playback = self.playback
        time = playback.time * self.time_scale
        cursor_time = self.cursor_table.GetColumn(0)
        cursor_time.SetValue(0, time)
        cursor_time.SetValue(1, time)
        cursor_time.Modified()
        self.cursor_table.Modified()
        self.position.SetLabel(
            f"{time:.2f} {self.time_unit}  ({playback.index + 1}/{playback.axis.n_frames})"
        )
        action = _("Pause") if playback.playing else _("Play")
        if self.play.GetName() != action:
            self.play.SetBitmap(self._icons["pause" if playback.playing else "play"])
            self.play.SetName(action)
            self.play.SetToolTip(action)
            self.play.Refresh()
        self.play.Enable(playback.axis.n_frames > 1)
        self.previous.Enable(playback.index > 0)
        self.next.Enable(playback.index < playback.axis.n_frames - 1)
        if playback.playing and not self.timer.IsRunning():
            self.timer.Start(33)
        elif not playback.playing:
            self.timer.Stop()
        if self.canvas.IsShownOnScreen():
            self.canvas.Render()

    def clear(self):
        self.timer.Stop()
        self._on_release(None)
        self.playback = None
        self.on_seek = self.on_tick = None
        self.on_select_dataset = None
        self._dataset_index = wx.NOT_FOUND
        self.dataset.Clear()
        self.dataset.Hide()
        self._source_values = None
        self._values = None
        self._display = None
        self._display_factor = 1.0
        self._measure = "amplitude"
        self._source_label = ""
        self.scale_label.SetInput("")
        for plot in (self._source_plot, self._zero_plot):
            if plot is not None:
                self.chart.RemovePlotInstance(plot)
        self._source_plot = self._zero_plot = None
        self.chart.GetAxis(vtkAxis.RIGHT).SetVisible(False)
        self.source_label.SetLabel(self.summary_label)
        self.source_label.SetForegroundColour(wx.Colour(178, 178, 178))

    def _on_play(self, event):
        if self.playback.playing:
            self.playback.pause()
        else:
            self.playback.play()
        self.on_tick()
        self.sync()

    def _step(self, offset):
        self.on_seek(self.playback.step(offset))
        self.sync()

    def _on_speed(self, event):
        self.playback.set_speed(float(self.speed.GetStringSelection()[:-1]))
        self.on_tick()
        self.sync()

    def _on_dataset(self, event):
        previous = self._dataset_index
        try:
            self.on_select_dataset(event.GetSelection())
        except Exception as error:
            import invesalius.gui.dialogs as dlg

            self.dataset.SetSelection(previous)
            with dlg.ErrorMessageBox(self, _("Error selecting data set"), str(error)) as dialog:
                dialog.ShowModal()

    def _on_timer(self, event):
        if self.playback is not None:
            previous = self.playback.index
            self.on_tick()
            if self.playback is not None and (
                self.playback.index != previous or not self.playback.playing
            ):
                self.sync()

    def _mouse_position(self, event):
        width, height = self.canvas.GetClientSize()
        render_width, render_height = self.canvas.GetRenderWindow().GetSize()
        return (
            event.GetX() * render_width / max(width, 1),
            (height - event.GetY()) * render_height / max(height, 1),
        )

    def _header_hit(self, event):
        x, y = self._mouse_position(event)
        renderer = self.view.GetRenderer()
        size = [0.0, 0.0]
        self.header.GetSize(renderer, size)
        right, top = self.header.GetPositionCoordinate().GetComputedDisplayValue(renderer)
        return (
            right - size[0] - 3 <= x <= right + 3
            and top - max(size[1], self.COLLAPSED_HEIGHT) <= y <= top + 3
        )

    def _seek_mouse(self, event):
        if self.playback is None or self._collapsed:
            return
        x, y = self._mouse_position(event)
        bottom = self.chart.GetAxis(vtkAxis.BOTTOM)
        left = self.chart.GetAxis(vtkAxis.LEFT)
        x1, x2 = bottom.GetPoint1()[0], bottom.GetPoint2()[0]
        y1, y2 = left.GetPoint1()[1], left.GetPoint2()[1]
        if x2 <= x1 or (not self._dragging and not (x1 <= x <= x2 and y1 <= y <= y2)):
            return
        if not self._dragging:
            self._dragging = True
            self.canvas.CaptureMouse()
        low, high = bottom.GetMinimum(), bottom.GetMaximum()
        time = low + (high - low) * (x - x1) / (x2 - x1)
        self.playback.pause()
        self.on_seek(self.playback.axis.index_at(time / self.time_scale))
        self.sync()

    def _on_press(self, event):
        self.canvas.SetFocus()
        if self._header_hit(event):
            self._on_fold(event)
        else:
            self._seek_mouse(event)

    def _on_motion(self, event):
        if self._dragging:
            self._seek_mouse(event)
        else:
            cursor = wx.CURSOR_HAND if self._header_hit(event) else wx.CURSOR_ARROW
            self.canvas.SetCursor(wx.Cursor(cursor))

    def _on_release(self, event):
        self._dragging = False
        if self.canvas.HasCapture():
            self.canvas.ReleaseMouse()

    def _on_fold(self, event):
        self._collapsed = not self._collapsed
        if self._collapsed and self.playback is not None:
            self.playback.pause()
            self.on_tick()
            self.sync()
        self._on_release(None)
        self.chart.SetVisible(not self._collapsed)
        self.scale_label.SetVisibility(not self._collapsed)
        self._footer_item.Show(not self._collapsed)
        self.canvas.SetMinSize(
            (
                100,
                self.COLLAPSED_HEIGHT
                if self._collapsed
                else self.GRAPH_HEIGHT + self.AXIS_LABEL_GAP,
            )
        )
        self.header.SetInput(("v " if self._collapsed else "^ ") + self.title)
        action = _("Show time series (H)") if self._collapsed else _("Hide time series (H)")
        self.canvas.SetToolTip(action)
        self.InvalidateBestSize()
        self.body.Layout()
        self.Layout()
        self.GetParent().Layout()
        if self.canvas.IsShownOnScreen():
            self.canvas.Render()

    def _on_key(self, event):
        if event.GetKeyCode() in (ord("H"), ord("h")):
            self._on_fold(event)
        else:
            event.Skip()

    def _on_destroy(self, event):
        if event.GetEventObject() is self:
            self.clear()
            window = self.canvas.GetRenderWindow()
            window.RemoveObserver(self._layout_observer)
            window.Finalize()
        event.Skip()
