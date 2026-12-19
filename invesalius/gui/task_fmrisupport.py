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

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import nibabel as nb
import numpy as np
import wx
from matplotlib import colormaps

import invesalius.constants as const
import invesalius.gui.dialogs as dlg
import invesalius.session as ses
from invesalius.data.fmri import FMRISeries, percent_change, structural_grid
from invesalius.data.slice_ import Slice
from invesalius.data.time_series import Playback
from invesalius.data.visualization.fmri_visualizer import FMRIMode
from invesalius.gui.widgets.color_scale import ColorScale
from invesalius.gui.widgets.gradient import GradientDisp
from invesalius.i18n import tr as _
from invesalius.pubsub import pub as Publisher

IMAGE_ERRORS = (ValueError, OSError, EOFError, nb.filebasedimages.ImageFileError)


class TaskPanel(wx.Panel):
    def __init__(self, parent):
        super().__init__(parent)
        self.slc = Slice()
        self.datasets = []
        self.series = self.playback = None
        self.mode = FMRIMode(self)
        self.cross_enabled = False
        self.voxel = self.trace = self.pending = None
        self.vertex = None
        self.reader = ThreadPoolExecutor(max_workers=1)
        self.trace_timer = wx.Timer(self)
        self.Bind(wx.EVT_TIMER, self.ReadVoxel, self.trace_timer)

        sizer = wx.BoxSizer(wx.VERTICAL)
        self.dataset = wx.Choice(self)
        self.dataset.SetMinSize(self.FromDIP((80, -1)))
        self.dataset.SetName(_("fMRI data set"))
        self.dataset.Bind(wx.EVT_CHOICE, self.OnSelect)
        row = wx.BoxSizer(wx.HORIZONTAL)
        row.Add(self.dataset, 1, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 5)
        add = wx.Button(self, label=_("Add"), style=wx.BU_EXACTFIT)
        add.Bind(wx.EVT_BUTTON, self.OnLoadFmri)
        self.remove = wx.Button(self, label=_("Remove"), style=wx.BU_EXACTFIT)
        self.remove.Bind(wx.EVT_BUTTON, self.OnRemove)
        row.Add(add, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 5)
        row.Add(self.remove, 0, wx.ALIGN_CENTER_VERTICAL)
        sizer.Add(row, 0, wx.ALL | wx.EXPAND, 7)

        anatomy = wx.BoxSizer(wx.HORIZONTAL)
        self.view = wx.Choice(self)
        self.view.SetName(_("3D fMRI surface"))
        self.view.Bind(wx.EVT_CHOICE, self.OnView)
        self.load_cortex = wx.Button(self, label=_("FreeSurfer..."))
        self.load_cortex.Bind(wx.EVT_BUTTON, self.OnLoadCortex)
        anatomy.Add(self.view, 1, wx.RIGHT, 5)
        anatomy.Add(self.load_cortex)
        sizer.Add(anatomy, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 7)

        self.percent = wx.CheckBox(self, label=_("BOLD change from mean (%)"))
        self.percent.SetToolTip(
            _("For BOLD time series only. Global RMS remains in original units.")
        )
        self.percent.Bind(wx.EVT_CHECKBOX, self.OnPercent)
        sizer.Add(self.percent, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 7)
        self.palette = wx.Choice(
            self,
            choices=[
                "autumn",
                "hot",
                "plasma",
                "cividis",
                "bwr",
                "RdBu",
                "Set3",
                "tab10",
                "twilight",
                "hsv",
            ],
        )
        self.palette.SetName(_("Select colormap"))
        self.palette.Bind(wx.EVT_CHOICE, self.OnSelectColormap)
        self.gradient = GradientDisp(self, -1, 0, 255, 0, 255, [])
        self.colors = ColorScale(self, self.OnColorLimitsChanged)
        for item in (self.palette, self.gradient, self.colors):
            sizer.Add(item, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 7)
        self.SetSizerAndFit(sizer)
        self.Bind(wx.EVT_WINDOW_DESTROY, self.OnDestroy)
        Publisher.subscribe(self.OnCloseProject, "Close project data")
        Publisher.subscribe(self.OnCrossTool, "Toggle toolbar item")
        Publisher.subscribe(self.OnCrossPosition, "Set cross focal point")
        Publisher.subscribe(self.OnSurfacePoint, "Surface point picked")
        self.OnCloseProject()

    def OnDestroy(self, event):
        if event.GetEventObject() is self:
            self.voxel = None
            self.mode.painting.unregister(self.mode)
            Publisher.unsubscribe_owner(self.mode)
            self.reset_trace()
            Publisher.sendMessage("Set viewer timeline", owner=self, visible=False)
            self.reader.shutdown(wait=False, cancel_futures=True)
            Publisher.unsubscribe_owner(self)
        event.Skip()

    def OnCloseProject(self):
        self.voxel = None
        self.mode.painting.reset(self.mode)
        self.mode.cortex = None
        self.mode.view = "brain"
        self.sync_view()
        self.view.Disable()
        self.load_cortex.Disable()
        self.reset_trace()
        self.datasets.clear()
        self.series = self.playback = None
        self.dataset.Clear()
        self.percent.SetValue(False)
        self.percent.Disable()
        self.palette.SetStringSelection("hot")
        self.colors.sync(False, 0, 1, (0, 0.5, 1))
        self.gradient.SetGradientColours([(180, 180, 180, 255)] * 2)
        self.gradient.Refresh()
        for control in (self.dataset, self.remove, self.palette):
            control.Disable()
        self.dataset.UnsetToolTip()
        Publisher.sendMessage("Set viewer timeline", owner=self, visible=False)
        self.slc.aux_slice_readers.pop("fmri", None)
        self.slc.aux_matrices_colours.pop("fmri", None)
        if self.slc.to_show_aux == "fmri":
            self.slc.to_show_aux = ""

    def sync_view(self):
        if not self.view:
            return
        views = {"": _("3D off"), "brain": _("Brain")}
        cortex = self.mode.cortex
        if cortex is not None:
            views.update(pial=_("Pial"), white=_("White"), mid=_("Midthickness"))
            if "inflated" in cortex.points:
                views["inflated"] = _("Inflated")
        self.views = tuple(views)
        self.view.SetItems(list(views.values()))
        self.view.SetSelection(self.views.index(self.mode.view if self.mode.token else ""))

    def OnView(self, event):
        try:
            with wx.BusyCursor():
                self.mode.select_view(self.views[event.GetSelection()])
        except IMAGE_ERRORS as exc:
            self.sync_view()
            wx.MessageBox(str(exc), _("fMRI"))

    def OnLoadCortex(self, event):
        with wx.DirDialog(self, _("Select FreeSurfer subject folder")) as dialog:
            if dialog.ShowModal() != wx.ID_OK:
                return
            directory = Path(dialog.GetPath())
        message = _(
            "Confirm that the FreeSurfer subject and fMRI share the same scanner RAS space in millimeters."
        )
        if self.mode.default_surface() is None:
            message += "\n" + _("The pial surface will be added to the project as Brain.")
        if wx.MessageBox(message, _("fMRI"), wx.YES_NO | wx.NO_DEFAULT | wx.ICON_WARNING) != wx.YES:
            return
        try:
            with wx.BusyCursor():
                self.mode.load_cortex(directory)
        except (*IMAGE_ERRORS, IndexError, nb.spatialimages.HeaderDataError) as exc:
            self.sync_view()
            wx.MessageBox(str(exc), _("fMRI"))

    def OnRemove(self, event):
        if len(self.datasets) == 1:
            self.OnCloseProject()
            Publisher.sendMessage("Reload actual slice")
            return
        index = self.dataset.GetSelection()
        self.select_dataset(index - 1 if index else 1)
        if self.series is not self.datasets[index]:
            self.datasets.pop(index)
            self.dataset.Delete(index)
            self.dataset.SetSelection(self.datasets.index(self.series))
            Publisher.sendMessage("Update viewer timeline", owner=self)

    def OnSelect(self, event):
        self.select_dataset(event.GetSelection())

    def OnLoadFmri(self, event):
        if self.slc.matrix is None:
            wx.MessageBox(_("Load a structural MRI first."), _("fMRI"))
            return
        if self.playback is not None and self.playback.playing:
            self.playback.pause()
            self.tick()
            Publisher.sendMessage("Update viewer timeline", owner=self)
        session = ses.Session()
        key = "last_directory_%d" % const.ID_NIFTI_IMPORT
        with wx.FileDialog(
            self,
            message=_("Select fMRI images"),
            wildcard=dlg.WILDCARD_NIFTI,
            defaultDir=session.GetConfig(key, ""),
            style=wx.FD_OPEN | wx.FD_MULTIPLE | wx.FD_FILE_MUST_EXIST,
        ) as dialog:
            if dialog.ShowModal() != wx.ID_OK:
                return
            paths = dialog.GetPaths()
            session.SetConfig(key, dialog.GetDirectory())
        if (
            wx.MessageBox(
                _(
                    "Confirm that the structural and functional images are already registered "
                    "in the same RAS space in millimeters. This viewer only resamples the grid."
                ),
                _("fMRI"),
                wx.YES_NO | wx.NO_DEFAULT | wx.ICON_WARNING,
            )
            != wx.YES
        ):
            return
        for path in paths:
            try:
                series = FMRISeries(nb.load(path, keep_file_open=True))
                grid = structural_grid(self.slc.affine, self.slc.spacing)
                frame = series.slice_reader(0, self.slc.matrix.shape, grid)
                # The native Windows dialog can crash when successive imports finish immediately.
                with wx.GenericProgressDialog(
                    _("fMRI"),
                    Path(path).name,
                    maximum=series.axis.n_frames,
                    parent=self,
                    style=wx.PD_AUTO_HIDE | wx.PD_APP_MODAL | wx.PD_CAN_ABORT,
                ) as progress:
                    if not series.prepare_display(lambda n: progress.Update(n)[0]):
                        return
            except IMAGE_ERRORS as exc:
                wx.MessageBox(f"{Path(path).name}\n{exc}", _("fMRI"))
                continue
            self.grid = grid
            self.datasets.append(series)
            self.dataset.Append(Path(path).name)
            self.activate(series, frame)

    def select_dataset(self, index):
        series = self.datasets[index]
        try:
            frame = series.slice_reader(0, self.slc.matrix.shape, self.grid)
        except IMAGE_ERRORS as exc:
            self.dataset.SetSelection(self.datasets.index(self.series))
            Publisher.sendMessage("Update viewer timeline", owner=self)
            wx.MessageBox(str(exc), _("fMRI"))
            return
        self.activate(series, frame)

    def activate(self, series, frame):
        painting = self.mode.painting
        restart = self.mode.token is not None
        if restart:
            painting.stop(self.mode.name)
        self.series = series
        self.reset_trace()
        self.dataset.SetSelection(self.datasets.index(series))
        self.dataset.SetToolTip(series.image.get_filename())
        self.dataset.Enable()
        self.remove.Enable()
        self.view.Enable()
        self.load_cortex.Enable()
        self.palette.Enable()
        self.percent.Enable(series.axis.n_frames > 1)
        self.percent.SetValue(series.percent)
        self.palette.SetStringSelection(series.colormap)
        self.playback = Playback(series.axis)
        self.playback.set_speed(1.0)
        self.apply_colormap()
        self.show_frame(frame)
        painting.set_available(self.mode, True)
        if restart:
            try:
                painting.select(self.mode.default_surface(), self.mode.name)
            except IMAGE_ERRORS as exc:
                wx.MessageBox(str(exc), _("fMRI"))
        Publisher.sendMessage("Set viewer timeline", owner=self, visible=series.axis.n_frames > 1)

    def create_timeline(self, parent):
        from invesalius.gui.widgets.time_series_panel import TimeSeriesPanel

        timeline = TimeSeriesPanel(parent, _("fMRI time series"), fit_signal=True)
        timeline.speed.AppendItems(["8x", "16x", "32x"])
        return timeline

    def update_timeline(self, timeline):
        if timeline.playback is not self.playback:
            timeline.set_data(self.playback, self.series.global_rms, self.set_frame, self.tick)
        timeline.set_datasets(
            tuple(self.dataset.GetItems()), self.dataset.GetSelection(), self.select_dataset
        )
        label = (
            _("Vertex") + f" {self.vertex}"
            if self.vertex is not None
            else _("Voxel") + f" {self.voxel}"
        )
        timeline.set_source(self.trace, label + (" (%)" if self.series.percent else ""))

    def OnSurfacePoint(self, actor, vertex):
        if (
            self.mode.token is None
            or vertex < 0
            or actor.GetMapper().GetInputDataObject(0, 0) is not self.mode.surface_map.polydata
            or vertex >= self.mode.scalars.GetNumberOfTuples()
        ):
            return
        self.reset_trace()
        self.vertex = vertex
        if self.series.axis.n_frames > 1:
            self.trace_timer.StartOnce(40)
            Publisher.sendMessage("Update viewer timeline", owner=self)

    def OnCrossTool(self, _id, value):
        if _id == const.SLICE_STATE_CROSS:
            self.cross_enabled = bool(value)
            if not value and (self.voxel is not None or self.vertex is not None):
                self.voxel = None
                self.reset_trace()
                Publisher.sendMessage("Update viewer timeline", owner=self)

    def OnCrossPosition(self, position):
        if not self.cross_enabled or self.slc.matrix is None:
            return
        try:
            point = np.asarray(position[:3], dtype=float)
        except (TypeError, ValueError):
            return
        if point.shape != (3,) or not np.isfinite(point).all():
            return
        voxel = tuple(round(float(i)) for i in point / self.slc.spacing)
        if voxel != self.voxel or self.vertex is not None:
            self.voxel = voxel
            had_trace = self.trace is not None
            self.reset_trace()
            if had_trace:
                Publisher.sendMessage("Update viewer timeline", owner=self)

    def reset_trace(self):
        self.vertex = None
        self.trace_timer.Stop()
        if self.pending is not None:
            self.pending.cancel()
        self.pending = self.trace = None
        if self.series is not None and self.series.axis.n_frames > 1 and self.voxel is not None:
            self.trace_timer.StartOnce(40)

    def ReadVoxel(self, event):
        if self.series is None or self.series.axis.n_frames < 2:
            return
        if self.vertex is not None:
            weights = self.mode.projection.weights.getrow(self.vertex)
            self.pending = self.reader.submit(self.series.vertex_trace, weights)
        elif self.voxel is not None:
            self.pending = self.reader.submit(
                self.series.voxel_trace, self.voxel, self.slc.matrix.shape, self.grid
            )
        else:
            return
        self.pending.add_done_callback(lambda future: wx.CallAfter(self.ShowVoxel, future))

    def ShowVoxel(self, future):
        if not self or future is not self.pending:
            return
        self.pending = None
        try:
            self.trace = future.result()
            if self.series.percent and self.trace is not None:
                mean = self.trace.mean(dtype=np.float64)
                self.trace = percent_change(self.trace, mean) if mean > 0 else None
        except IMAGE_ERRORS as exc:
            wx.MessageBox(str(exc), _("fMRI"))
            return
        Publisher.sendMessage("Update viewer timeline", owner=self)

    def set_frame(self, index):
        self.playback.seek(index)
        self.tick()

    def tick(self):
        index = self.playback.tick()
        if index == self.frame_index:
            return
        try:
            frame = self.series.slice_reader(index, self.slc.matrix.shape, self.grid)
        except IMAGE_ERRORS as exc:
            self.playback.pause()
            self.playback.seek(self.frame_index)
            wx.MessageBox(str(exc), _("fMRI"))
            return
        self.show_frame(frame)

    def show_frame(self, frame):
        self.frame_index = self.playback.index
        self.slc.aux_slice_readers["fmri"] = frame
        self.slc.to_show_aux = "fmri"
        self.mode.update()
        Publisher.sendMessage("Reload actual slice")

    def OnPercent(self, event):
        self.series.toggle_percent()
        self.palette.SetStringSelection(self.series.colormap)
        self.apply_colormap(resample=True)
        vertex = self.vertex
        self.reset_trace()
        if vertex is not None:
            self.vertex = vertex
            self.trace_timer.StartOnce(40)
        Publisher.sendMessage("Update viewer timeline", owner=self)
        Publisher.sendMessage("Reload actual slice")

    def OnSelectColormap(self, event):
        self.series.colormap = self.palette.GetStringSelection()
        self.apply_colormap()
        Publisher.sendMessage("Reload actual slice")

    def OnColorLimitsChanged(self, event):
        self.series.color_limits = self.colors.limits(event, 0, self.series.value_range[1])
        self.apply_colormap()
        Publisher.sendMessage("Reload actual slice")

    def apply_colormap(self, resample=False):
        series = self.series
        minimum, middle, maximum = series.color_limits
        self.colors.sync(True, 0, series.value_range[1], series.color_limits)
        values = np.linspace(*series.value_range, 255)
        margin = (maximum - minimum) * 1e-5
        middle = np.clip(middle, minimum + margin, maximum - margin)
        strength = np.interp(np.abs(values), (minimum, middle, maximum), (0, 0.5, 1))
        positions = (1 + np.sign(values) * strength) / 2 if series.value_range[0] < 0 else strength
        colors = colormaps[series.colormap](positions)
        colors[:, 3] = np.minimum(1, 2 * strength)
        self.slc.aux_matrices_colours["fmri"] = {
            0: (0.0, 0.0, 0.0, 0.0),
            **dict(enumerate(map(tuple, colors), 1)),
        }
        self.gradient.SetGradientColours((colors[::2] * 255).astype(int).tolist())
        self.gradient.Refresh()
        self.mode.set_colors()
        if resample:
            self.mode.update()
        elif self.mode.token is not None:
            self.mode.painting.update(self.mode.name, self.mode.token, self.mode.surface_map)
