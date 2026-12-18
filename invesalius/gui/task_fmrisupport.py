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

import matplotlib.pyplot as plt
import nibabel as nb
import numpy as np
import wx
import wx.lib.masked.numctrl

import invesalius.constants as const
import invesalius.gui.dialogs as dlg
import invesalius.gui.widgets.gradient as grad
import invesalius.session as ses
import invesalius.utils as utils
from invesalius.data.fmri import FMRISeries, display_frame, structural_grid
from invesalius.data.time_series import Playback
from invesalius.data.slice_ import Slice
from invesalius.i18n import tr as _
from invesalius.pubsub import pub as Publisher


class TaskPanel(wx.Panel):
    def __init__(self, parent):
        wx.Panel.__init__(self, parent)

        inner_panel = InnerTaskPanel(self)

        sizer = wx.BoxSizer(wx.HORIZONTAL)
        sizer.Add(inner_panel, 1, wx.EXPAND | wx.GROW | wx.BOTTOM | wx.RIGHT | wx.LEFT, 7)
        sizer.Fit(self)

        self.SetSizer(sizer)
        self.Update()
        self.SetAutoLayout(1)


class InnerTaskPanel(wx.Panel):
    def __init__(self, parent):
        wx.Panel.__init__(self, parent)
        try:
            default_colour = wx.SystemSettings.GetColour(wx.SYS_COLOUR_MENUBAR)
        except AttributeError:
            default_colour = wx.SystemSettings_GetColour(wx.SYS_COLOUR_MENUBAR)

        self.series = None
        self.timer = wx.Timer(self)
        self.Bind(wx.EVT_TIMER, self.OnTick, self.timer)
        Publisher.subscribe(self.OnCloseProject, "Close project data")

        self.SetBackgroundColour(default_colour)
        self.session = ses.Session()
        self.slc = Slice()
        self.colormaps = [
            "autumn",
            "hot",
            "plasma",
            "cividis",  # sequential
            "bwr",
            "RdBu",  # diverging
            "Set3",
            "tab10",  # categorical
            "twilight",
            "hsv",
        ]  # cyclic
        self.current_colormap = "autumn"
        self.number_colors = 10
        self.cluster_volume = None
        self.zero_value = 0

        line0 = wx.StaticText(self, -1, _("Select Modalities / File"))

        # Button for import config coil file
        tooltip = _("Load Nifti image")
        btn_load = wx.Button(self, -1, _("Load"), size=wx.Size(65, 23))
        btn_load.SetToolTip(tooltip)
        btn_load.Enable(1)
        btn_load.Bind(wx.EVT_BUTTON, self.OnLoadFmri)
        self.btn_load = btn_load

        # Create a horizontal sizer to represent button save
        line1 = wx.BoxSizer(wx.HORIZONTAL)
        line1.Add(btn_load, 1, wx.LEFT | wx.TOP | wx.RIGHT, 2)

        self.slider = wx.Slider(self, minValue=0, maxValue=1)
        self.slider.Bind(wx.EVT_SLIDER, self.OnSeek)
        self.play = wx.Button(self, label=_("Play"))
        self.play.Bind(wx.EVT_BUTTON, self.OnPlay)
        self.speed = wx.Choice(self, choices=["0.5x", "1x", "2x", "4x"])
        self.speed.SetSelection(1)
        self.speed.Bind(wx.EVT_CHOICE, self.OnSpeed)
        self.clear = wx.Button(self, label=_("Remove overlay"))
        self.clear.Bind(wx.EVT_BUTTON, self.OnClear)
        self.timestamp = wx.StaticText(self, label="0000 / 0000   0000.000 s")
        self.OnCloseProject()

        ### LINE 2
        text_thresh = wx.StaticText(self, -1, _("Select Colormap"))

        ### LINE 3
        combo_thresh = wx.ComboBox(
            self,
            -1,
            "",  # size=(15,-1),
            choices=self.colormaps,
            style=wx.CB_DROPDOWN | wx.CB_READONLY,
        )
        combo_thresh.Bind(wx.EVT_COMBOBOX, self.OnSelectColormap)
        # by default use the initial value set in self.current_colormap
        combo_thresh.SetSelection(self.colormaps.index(self.current_colormap))

        self.combo_thresh = combo_thresh

        ## LINE 4
        cmap = plt.get_cmap(self.current_colormap)
        colors_gradient = self.GenerateColormapColors(cmap)

        self.gradient = grad.GradientDisp(self, -1, -5000, 5000, -5000, 5000, colors_gradient)

        # Add all lines into main sizer
        sizer = wx.BoxSizer(wx.VERTICAL)
        sizer.AddSpacer(7)
        sizer.Add(line0, 0, wx.GROW | wx.EXPAND | wx.LEFT | wx.RIGHT, 5)
        sizer.AddSpacer(5)
        # sizer.Add(line1, 0, wx.GROW|wx.EXPAND|wx.LEFT|wx.RIGHT, 5)
        sizer.Add(line1, 0, wx.BOTTOM | wx.ALIGN_CENTER_HORIZONTAL, 3)

        sizer.AddSpacer(5)
        for widget in (self.slider, self.timestamp, self.play, self.speed, self.clear):
            sizer.Add(widget, 0, wx.EXPAND | wx.ALL, 3)
        sizer.Add(text_thresh, 0, wx.GROW | wx.EXPAND | wx.LEFT | wx.RIGHT, 5)
        sizer.AddSpacer(2)
        sizer.Add(combo_thresh, 0, wx.EXPAND | wx.GROW | wx.LEFT | wx.RIGHT, 5)

        sizer.AddSpacer(5)
        sizer.Add(self.gradient, 1, wx.EXPAND | wx.LEFT | wx.RIGHT, 5)
        sizer.AddSpacer(7)

        sizer.Fit(self)

        self.SetSizerAndFit(sizer)
        self.Update()
        self.SetAutoLayout(1)
        self.UpdateGradient(self.gradient, colors_gradient)

    def OnCloseProject(self):
        self.timer.Stop()
        self.series = self.playback = self.cluster_volume = None
        self.speed.Disable()
        self.clear.Disable()
        self.slider.Disable()
        self.play.Disable()
        self.play.SetLabel(_("Play"))
        self.timestamp.SetLabel("")

    def OnClear(self, event=None):
        self.OnCloseProject()
        self.slc.aux_matrices.pop("color_overlay", None)
        self.slc.aux_matrices_colours.pop("color_overlay", None)
        if self.slc.to_show_aux == "color_overlay":
            self.slc.to_show_aux = ""
            Publisher.sendMessage("Reload actual slice")

    def OnSpeed(self, event):
        self.playback.set_speed((0.5, 1, 2, 4)[self.speed.GetSelection()])
        self.ShowFrame()

    def OnPlay(self, event):
        if self.playback.playing:
            self.playback.pause()
        else:
            self.playback.play()
            self.timer.Start(50)
        self.ShowFrame()

    def OnTick(self, event):
        if self.series is None:
            return
        previous = self.playback.index
        if self.playback.tick() != previous or not self.playback.playing:
            self.ShowFrame()

    def OnSeek(self, event):
        self.playback.seek(self.slider.GetValue())
        self.ShowFrame()

    def ShowFrame(self):
        index = self.playback.index
        try:
            frame = self.series.overlay(index, self.slc.matrix.shape, self.grid)
            self.cluster_volume, self.limits = display_frame(frame, self.limits)
        except (ValueError, OSError, EOFError, nb.filebasedimages.ImageFileError) as exc:
            self.OnClear()
            wx.MessageBox(str(exc), _("fMRI"))
            return
        if not self.playback.playing:
            self.timer.Stop()
        self.play.SetLabel(_("Pause") if self.playback.playing else _("Play"))
        self.slider.SetValue(index)
        self.timestamp.SetLabel(
            f"{index + 1} / {self.series.axis.n_frames}   {self.playback.time:.3f} s"
        )
        self.slc.aux_matrices["color_overlay"] = self.cluster_volume
        self.slc.to_show_aux = "color_overlay"
        self.apply_colormap(self.current_colormap, self.zero_value)

    def OnSelectColormap(self, event=None):
        self.current_colormap = self.colormaps[self.combo_thresh.GetSelection()]
        colors = self.GenerateColormapColors(self.current_colormap, self.number_colors)

        self.UpdateGradient(self.gradient, colors)

        if isinstance(self.cluster_volume, np.ndarray):
            self.apply_colormap(self.current_colormap, self.zero_value)

    def GenerateColormapColors(self, colormap_name, number_colors=10):
        cmap = plt.get_cmap(colormap_name)
        colors_gradient = [
            (
                int(255 * cmap(i)[0]),
                int(255 * cmap(i)[1]),
                int(255 * cmap(i)[2]),
                int(255 * cmap(i)[3]),
            )
            for i in np.linspace(0, 1, number_colors)
        ]

        return colors_gradient

    def UpdateGradient(self, gradient, colors):
        gradient.SetGradientColours(colors)
        gradient.Refresh()
        gradient.Update()

        self.Refresh()
        self.Update()
        self.Show(True)

    def OnLoadFmri(self, event=None):
        filename = dlg.ShowImportOtherFilesDialog(id_type=const.ID_NIFTI_IMPORT)
        if not filename:
            return
        if self.slc.matrix is None:
            wx.MessageBox(_("Load a structural MRI first."), _("fMRI"))
            return
        try:
            series = FMRISeries(nb.load(utils.decode(filename, const.FS_ENCODE)))
            grid = structural_grid(self.slc.affine, self.slc.spacing)
        except (ValueError, OSError, nb.filebasedimages.ImageFileError) as exc:
            wx.MessageBox(str(exc), _("fMRI"))
            return
        if wx.MessageBox(
            _("Confirm that the structural and functional images are already registered "
              "in the same RAS space in millimeters. This viewer only resamples the grid."),
            _("fMRI"), wx.YES_NO | wx.NO_DEFAULT | wx.ICON_WARNING,
        ) != wx.YES:
            return
        self.OnCloseProject()
        self.series = series
        self.grid = grid
        self.limits = None
        self.playback = Playback(series.axis)
        self.speed.SetSelection(1)
        self.speed.Enable(series.axis.n_frames > 1)
        self.clear.Enable()
        self.playback.set_speed(1.0)
        self.slider.SetRange(0, max(1, series.axis.n_frames - 1))
        self.slider.Enable(series.axis.n_frames > 1)
        self.play.Enable(series.axis.n_frames > 1)
        self.ShowFrame()

    def apply_colormap(self, colormap, zero_value):
        cmap = plt.get_cmap(colormap)
        colors = {index: tuple(cmap((index - 1) / 254)) for index in range(1, 256)}
        colors[zero_value] = (0.0, 0.0, 0.0, 0.0)
        self.slc.aux_matrices_colours["color_overlay"] = colors
        Publisher.sendMessage("Reload actual slice")
