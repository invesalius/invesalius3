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

from pathlib import Path

import nibabel as nb
import numpy as np
import wx
from matplotlib import colormaps

import invesalius.constants as const
import invesalius.gui.dialogs as dlg
import invesalius.session as ses
from invesalius.data.fmri import FMRISeries, display_frame, structural_grid
from invesalius.data.slice_ import Slice
from invesalius.data.time_series import Playback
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

        sizer = wx.BoxSizer(wx.VERTICAL)
        self.dataset = wx.Choice(self)
        self.dataset.SetName(_("fMRI data set"))
        self.dataset.Bind(wx.EVT_CHOICE, self.OnSelect)
        sizer.Add(self.dataset, 0, wx.ALL | wx.EXPAND, 7)
        buttons = wx.BoxSizer(wx.HORIZONTAL)
        add = wx.Button(self, label=_("Add fMRI..."))
        add.Bind(wx.EVT_BUTTON, self.OnLoadFmri)
        self.remove = wx.Button(self, label=_("Remove"))
        self.remove.Bind(wx.EVT_BUTTON, self.OnRemove)
        buttons.Add(add, 1, wx.RIGHT, 5)
        buttons.Add(self.remove, 1)
        sizer.Add(buttons, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 7)

        self.timer = wx.Timer(self)
        self.Bind(wx.EVT_TIMER, self.OnTick, self.timer)
        self.slider = wx.Slider(self, minValue=0, maxValue=1)
        self.slider.Bind(wx.EVT_SLIDER, self.OnSeek)
        self.play = wx.Button(self, label=_("Play"))
        self.play.Bind(wx.EVT_BUTTON, self.OnPlay)
        self.speed = wx.Choice(self, choices=["0.5x", "1x", "2x", "4x"])
        self.speed.Bind(wx.EVT_CHOICE, self.OnSpeed)
        self.timestamp = wx.StaticText(self, label="0000 / 0000   0000.000 s")
        for widget in (self.slider, self.timestamp, self.play, self.speed):
            sizer.Add(widget, 0, wx.EXPAND | wx.ALL, 3)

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
        self.OnCloseProject()

    def OnDestroy(self, event):
        if event.GetEventObject() is self:
            self.timer.Stop()
            Publisher.unsubscribe_owner(self)
        event.Skip()

    def OnCloseProject(self):
        self.timer.Stop()
        self.datasets.clear()
        self.series = self.playback = None
        self.dataset.Clear()
        self.palette.SetStringSelection("hot")
        self.colors.sync(False, 0, 1, (0, 0.5, 1))
        self.gradient.SetGradientColours([(180, 180, 180, 255)] * 2)
        self.gradient.Refresh()
        for control in (
            self.dataset,
            self.remove,
            self.palette,
            self.slider,
            self.play,
            self.speed,
        ):
            control.Disable()
        self.play.SetLabel(_("Play"))
        self.timestamp.SetLabel("")
        self.slc.aux_matrices.pop("fmri", None)
        self.slc.aux_matrices_colours.pop("fmri", None)
        if self.slc.to_show_aux == "fmri":
            self.slc.to_show_aux = ""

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

    def OnSelect(self, event):
        self.select_dataset(event.GetSelection())

    def OnLoadFmri(self, event):
        if self.slc.matrix is None:
            wx.MessageBox(_("Load a structural MRI first."), _("fMRI"))
            return
        if self.playback is not None and self.playback.playing:
            self.OnPlay(None)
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
                frame = series.overlay(0, self.slc.matrix.shape, grid)
                with wx.ProgressDialog(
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
            frame = series.overlay(0, self.slc.matrix.shape, self.grid)
        except IMAGE_ERRORS as exc:
            self.dataset.SetSelection(self.datasets.index(self.series))
            wx.MessageBox(str(exc), _("fMRI"))
            return
        self.activate(series, frame)

    def activate(self, series, frame):
        self.timer.Stop()
        self.series = series
        self.dataset.SetSelection(self.datasets.index(series))
        self.dataset.SetToolTip(series.image.get_filename())
        self.dataset.Enable()
        self.remove.Enable()
        self.palette.Enable()
        self.palette.SetStringSelection(series.colormap)
        self.playback = Playback(series.axis)
        self.playback.set_speed(1.0)
        self.speed.SetSelection(1)
        self.slider.SetRange(0, max(1, series.axis.n_frames - 1))
        for control in (self.speed, self.slider, self.play):
            control.Enable(series.axis.n_frames > 1)
        self.apply_colormap()
        self.show_frame(frame)

    def OnSpeed(self, event):
        self.playback.set_speed((0.5, 1, 2, 4)[self.speed.GetSelection()])
        self.OnTick(None)

    def OnPlay(self, event):
        if self.playback.playing:
            self.playback.pause()
        else:
            self.playback.play()
            self.timer.Start(50)
        self.OnTick(None)

    def OnSeek(self, event):
        self.playback.seek(self.slider.GetValue())
        self.OnTick(None)

    def OnTick(self, event):
        if self.playback is None:
            return
        index = self.playback.tick()
        if not self.playback.playing:
            self.timer.Stop()
        self.play.SetLabel(_("Pause") if self.playback.playing else _("Play"))
        if index == self.frame_index:
            return
        try:
            frame = self.series.overlay(index, self.slc.matrix.shape, self.grid)
        except IMAGE_ERRORS as exc:
            self.playback.pause()
            self.playback.seek(self.frame_index)
            self.timer.Stop()
            self.play.SetLabel(_("Play"))
            self.slider.SetValue(self.frame_index)
            wx.MessageBox(str(exc), _("fMRI"))
            return
        self.show_frame(frame)

    def show_frame(self, frame):
        self.frame_index = self.playback.index
        self.play.SetLabel(_("Pause") if self.playback.playing else _("Play"))
        self.slider.SetValue(self.frame_index)
        self.timestamp.SetLabel(
            f"{self.frame_index + 1} / {self.series.axis.n_frames}   {self.playback.time:.3f} s"
        )
        self.slc.aux_matrices["fmri"] = display_frame(frame, self.series.value_range)[0]
        self.slc.to_show_aux = "fmri"
        Publisher.sendMessage("Reload actual slice")

    def OnSelectColormap(self, event):
        self.series.colormap = self.palette.GetStringSelection()
        self.apply_colormap()
        Publisher.sendMessage("Reload actual slice")

    def OnColorLimitsChanged(self, event):
        self.series.color_limits = self.colors.limits(event, 0, self.series.value_range[1])
        self.apply_colormap()
        Publisher.sendMessage("Reload actual slice")

    def apply_colormap(self):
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
