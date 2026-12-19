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

import wx

from invesalius.i18n import tr as _


class ColorScale(wx.StaticBoxSizer):
    def __init__(self, parent, on_change):
        super().__init__(wx.VERTICAL, parent, _("Color scale"))
        color_grid = wx.FlexGridSizer(cols=3, vgap=3, hgap=6)
        color_grid.AddGrowableCol(1)
        self.color_sliders = []
        self.color_values = []
        for label, name, tooltip in (
            (
                _("Min"),
                _("Minimum color value"),
                _("Below this magnitude, the anatomy remains visible."),
            ),
            (
                _("Med"),
                _("Middle color value"),
                _("Activity reaches full color at this magnitude."),
            ),
            (
                _("Max"),
                _("Maximum color value"),
                _("At or above this magnitude, colors reach the end of the scale."),
            ),
        ):
            slider = wx.Slider(parent, minValue=0, maxValue=1000, style=wx.SL_HORIZONTAL)
            slider.SetName(name)
            slider.SetToolTip(
                tooltip
                + " "
                + _("Color limits are magnitudes, mirrored around zero for signed data.")
            )
            slider.Bind(wx.EVT_SLIDER, on_change)
            value = wx.StaticText(
                parent, label="", size=(75, -1), style=wx.ALIGN_RIGHT | wx.ST_NO_AUTORESIZE
            )
            color_grid.Add(wx.StaticText(parent, label=label), 0, wx.ALIGN_CENTER_VERTICAL)
            color_grid.Add(slider, 1, wx.EXPAND)
            color_grid.Add(value, 0, wx.ALIGN_CENTER_VERTICAL)
            self.color_sliders.append(slider)
            self.color_values.append(value)
        self.Add(color_grid, 0, wx.EXPAND | wx.ALL, 5)

    def sync(self, loaded, lower, upper, limits, factor=1.0):
        for slider, label, value in zip(self.color_sliders, self.color_values, limits):
            slider.Enable(loaded)
            position = round((value - lower) / (upper - lower) * 1000)
            if slider.GetValue() != position:
                slider.SetValue(position)
            text = f"{value * factor:.4g}" if loaded else "-"
            if label.GetLabel() != text:
                label.SetLabel(text)

    def limits(self, event, lower, upper):
        positions = [slider.GetValue() for slider in self.color_sliders]
        index = self.color_sliders.index(event.GetEventObject())
        if index == 0:
            positions[0] = min(positions[0], positions[1], positions[2] - 1)
        elif index == 1:
            positions[1] = max(positions[0], min(positions[1], positions[2]))
        else:
            positions[2] = max(positions[2], positions[1], positions[0] + 1)
        return [(1 - position / 1000) * lower + (position / 1000) * upper for position in positions]
