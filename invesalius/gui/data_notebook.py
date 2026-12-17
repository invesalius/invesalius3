# -*- coding: UTF-8 -*-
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
import os
import pathlib
import sys
import tempfile

import numpy as np
import wx
import wx.grid

#  import invesalius.gui.widgets.listctrl as listmix
import wx.lib.platebtn as pbtn
import wx.lib.scrolledpanel as scrolled
from PIL import Image

import invesalius.constants as const
import invesalius.data.slice_ as slice_
import invesalius.gui.dialogs as dlg
import invesalius.session as ses
from invesalius import inv_paths
from invesalius.data.eeg import EEGMontage
from invesalius.i18n import tr as _
from invesalius.navigation.eeg_electrodes import EEGElectrodeManager
from invesalius.project import Project
from invesalius.pubsub import pub as Publisher

(
    BTN_NEW,
    BTN_REMOVE,
    BTN_DUPLICATE,
    BTN_OPEN,
    BTN_IMPORT_MASK,
    BTN_EXPORT_MASK,
    BTN_EXPORT_SURFACE,
) = (wx.NewIdRef() for i in range(7))

TYPE = {
    const.LINEAR: _("Linear"),
    const.ANGULAR: _("Angular"),
    const.DENSITY_ELLIPSE: _("Density Ellipse"),
    const.DENSITY_POLYGON: _("Density Polygon"),
    const.ANNOTATION: _("Annotation"),
    const.CURVED_LINEAR: _("Curved Linear"),
}

LOCATION = {
    const.SURFACE: _("3D"),
    const.AXIAL: _("Axial"),
    const.CORONAL: _("Coronal"),
    const.SAGITAL: _("Sagittal"),
}


# Panel that initializes notebook and related tabs
class NotebookPanel(wx.Panel):
    IMAGE_PAGE_INDEX = 0
    MASK_PAGE_INDEX = 1
    SURFACE_PAGE_INDEX = 2
    MEASURE_PAGE_INDEX = 3

    def __init__(self, parent):
        wx.Panel.__init__(self, parent)

        book = wx.Notebook(self, -1, style=wx.BK_DEFAULT)
        # TODO: check under Windows and Linux
        # this was necessary under cOS:
        # if wx.Platform == "__WXMAC__":
        if sys.platform != "win32":
            book.SetWindowVariant(wx.WINDOW_VARIANT_SMALL)

        self.image_page = ImagePage(book)
        book.AddPage(self.image_page, _("Images"))
        book.AddPage(MaskPage(book), _("Masks"))
        book.AddPage(SurfacePage(book), _("3D surfaces"))
        book.AddPage(MeasurePage(book), _("Measures"))
        # book.AddPage(AnnotationsListCtrlPanel(book), _("Notes"))

        book.SetSelection(self.MASK_PAGE_INDEX)

        sizer = wx.BoxSizer(wx.VERTICAL)
        sizer.Add(book, 1, wx.EXPAND)
        self.SetSizer(sizer)

        book.Refresh()
        self.book = book
        self.eeg_electrodes = EEGElectrodeManager()
        self.eeg_page = None
        self.navigation_on = False
        self._navigation_mode = ses.Session().GetConfig("mode") == const.MODE_NAVIGATOR
        self._project_enabled = False
        self.__bind_events()
        self._SyncEEGPage()

    def __bind_events(self):
        Publisher.subscribe(self._FoldSurface, "Fold surface task")
        Publisher.subscribe(self._FoldSurface, "Fold surface page")
        Publisher.subscribe(self._FoldMeasure, "Fold measure task")
        Publisher.subscribe(self._FoldMask, "Fold mask task")
        Publisher.subscribe(self._FoldMask, "Fold mask page")
        Publisher.subscribe(self._FoldImage, "Fold image page")
        Publisher.subscribe(self._OnNavigationStatus, "Navigation status")
        Publisher.subscribe(self._OnNavigationMode, "Set navigation mode")
        Publisher.subscribe(self._OnEEGRegistrationModeChanged, "EEG registration mode changed")
        Publisher.subscribe(self._OnEEGElectrodesChanged, "EEG electrodes changed")
        Publisher.subscribe(self._OnProjectStateEnabled, "Enable state project")
        Publisher.subscribe(self._OnCloseProject, "Close project data")
        Publisher.subscribe(self._OnSelectEEGElectrode, "Select EEG electrode")

    def _OnSelectEEGElectrode(self, electrode_uuid):
        if self.eeg_electrodes.get(electrode_uuid) is None:
            return
        self._SyncEEGPage(select=True)
        if self.eeg_page is not None:
            self.eeg_page.listctrl.SelectElectrode(electrode_uuid)

    def _OnNavigationMode(self, status, markers=(), main_coil=None):
        self._navigation_mode = bool(status)
        wx.CallAfter(self._SyncEEGPage)

    def _OnProjectStateEnabled(self, state):
        self._project_enabled = bool(state)
        wx.CallAfter(self._SyncEEGPage)

    def _OnEEGRegistrationModeChanged(self, active):
        self._SyncEEGPage(select=active)

    def _OnEEGElectrodesChanged(self):
        wx.CallAfter(self._SyncEEGPage)

    def _OnCloseProject(self):
        self._project_enabled = False
        wx.CallAfter(self._SyncEEGPage)

    def _SyncEEGPage(self, select=False):
        has_electrodes = bool(self.eeg_electrodes.electrodes)
        should_show = (
            self._project_enabled
            and self._navigation_mode
            and (self.eeg_electrodes.registration_active or has_electrodes)
        )

        if should_show:
            if self.eeg_page is None:
                self.eeg_page = EEGElectrodePage(
                    self.book,
                    self.eeg_electrodes,
                    navigation_on=self.navigation_on,
                )
                self.book.AddPage(self.eeg_page, _("EEG electrodes"))
            self.eeg_page.RefreshElectrodes()
            if select:
                self.book.SetSelection(self._GetEEGPageIndex())
        elif self.eeg_page is not None:
            page_index = self._GetEEGPageIndex()
            if page_index != wx.NOT_FOUND:
                page = self.eeg_page
                self.book.RemovePage(page_index)
                page.Destroy()
            self.eeg_page = None

        self.Layout()

    def _GetEEGPageIndex(self):
        if self.eeg_page is None:
            return wx.NOT_FOUND
        for page_index in range(self.book.GetPageCount()):
            if self.book.GetPage(page_index) is self.eeg_page:
                return page_index
        return wx.NOT_FOUND

    def _FoldImage(self):
        """
        Fold Images notebook page.
        """
        self.book.SetSelection(self.IMAGE_PAGE_INDEX)

    def _FoldSurface(self):
        """
        Fold surface notebook page.
        """
        self.book.SetSelection(self.SURFACE_PAGE_INDEX)

    def _FoldMeasure(self):
        """
        Fold measure notebook page.
        """
        self.book.SetSelection(self.MEASURE_PAGE_INDEX)

    def _FoldMask(self):
        """
        Fold mask notebook page.
        """
        self.book.SetSelection(self.MASK_PAGE_INDEX)

    def _OnNavigationStatus(self, nav_status, vis_status):
        self.navigation_on = bool(nav_status)
        if self.eeg_page is not None:
            self.eeg_page.SetNavigationStatus(self.navigation_on)
        self.book.GetPage(self.MASK_PAGE_INDEX).Enable(not self.navigation_on)
        self.book.GetPage(self.IMAGE_PAGE_INDEX).Enable(not self.navigation_on)
        if self.navigation_on:
            if self.eeg_electrodes.registration_active:
                self._SyncEEGPage(select=True)
            else:
                self.book.SetSelection(self.SURFACE_PAGE_INDEX)


class MeasurePage(wx.Panel):
    """
    Page related to mask items.
    """

    def __init__(self, parent):
        wx.Panel.__init__(self, parent)
        self.__init_gui()

    def __init_gui(self):
        # listctrl were existing masks will be listed
        self.listctrl = MeasuresListCtrlPanel(self, size=wx.Size(256, 150))
        # button control with tools (eg. remove, add new, etc)
        self.buttonctrl = MeasureButtonControlPanel(self)

        sizer = wx.BoxSizer(wx.VERTICAL)
        sizer.Add(self.listctrl, 1, wx.EXPAND)
        sizer.Add(self.buttonctrl, 0, wx.EXPAND | wx.TOP, 2)
        self.SetSizer(sizer)
        self.Fit()


class MeasureButtonControlPanel(wx.Panel):
    """
    Button control panel that includes data notebook operations.
    TODO: Enhace interface with parent class - it is really messed up
    """

    def __init__(self, parent):
        wx.Panel.__init__(self, parent, pos=wx.Point(0, 50), size=wx.Size(256, 22))
        self.parent = parent
        self.__init_gui()

    def __init_gui(self):
        # Bitmaps to be used in plate buttons
        BMP_NEW = wx.Bitmap(os.path.join(inv_paths.ICON_DIR, "data_new.png"), wx.BITMAP_TYPE_PNG)
        BMP_REMOVE = wx.Bitmap(
            os.path.join(inv_paths.ICON_DIR, "data_remove.png"), wx.BITMAP_TYPE_PNG
        )
        BMP_DUPLICATE = wx.Bitmap(
            os.path.join(inv_paths.ICON_DIR, "data_duplicate.png"), wx.BITMAP_TYPE_PNG
        )

        # Plate buttons based on previous bitmaps
        button_style = pbtn.PB_STYLE_SQUARE | pbtn.PB_STYLE_DEFAULT
        button_new = pbtn.PlateButton(
            self, BTN_NEW, "", BMP_NEW, style=button_style, size=wx.Size(24, 20)
        )
        button_new.SetToolTip(_("Create a new measure"))

        button_remove = pbtn.PlateButton(
            self, BTN_REMOVE, "", BMP_REMOVE, style=button_style, size=wx.Size(24, 20)
        )
        button_remove.SetToolTip(_("Remove measure"))

        button_duplicate = pbtn.PlateButton(
            self, BTN_DUPLICATE, "", BMP_DUPLICATE, style=button_style, size=wx.Size(24, 20)
        )
        button_duplicate.SetToolTip(_("Duplicate measure"))
        button_duplicate.Disable()

        # Add all controls to gui
        sizer = wx.BoxSizer(wx.HORIZONTAL)
        sizer.Add(button_new, 0, wx.GROW | wx.EXPAND | wx.LEFT)
        sizer.Add(button_remove, 0, wx.GROW | wx.EXPAND)
        sizer.Add(button_duplicate, 0, wx.GROW | wx.EXPAND)
        self.SetSizer(sizer)
        self.Fit()

        menu = wx.Menu()
        menu.Append(const.MEASURE_LINEAR, _("Measure distance"))
        menu.Append(const.MEASURE_ANGULAR, _("Measure angle"))
        menu.Bind(wx.EVT_MENU, self.OnMenu)
        self.menu = menu

        # Bindings
        self.Bind(wx.EVT_BUTTON, self.OnButton)

    def OnButton(self, evt):
        id = evt.GetId()
        if id == BTN_NEW:
            self.OnNew()
        elif id == BTN_REMOVE:
            self.OnRemove()
        elif id == BTN_DUPLICATE:
            self.OnDuplicate()

    def OnNew(self):
        self.PopupMenu(self.menu)

    def OnMenu(self, evt):
        id = evt.GetId()
        if id == const.MEASURE_LINEAR:
            Publisher.sendMessage("Set tool linear measure")
        else:
            Publisher.sendMessage("Set tool angular measure")

    def OnRemove(self):
        self.parent.listctrl.RemoveMeasurements()

    def OnDuplicate(self):
        selected_items = self.parent.listctrl.GetSelected()
        if selected_items:
            Publisher.sendMessage("Duplicate measurement", selected_items)
        else:
            dlg.MaskSelectionRequiredForDuplication()


class MaskPage(wx.Panel):
    """
    Page related to mask items.
    """

    def __init__(self, parent):
        wx.Panel.__init__(self, parent)
        self.categories = {}
        self.sizer = wx.BoxSizer(wx.VERTICAL)
        self.SetSizer(self.sizer)
        self.__init_gui()

        Publisher.subscribe(self.AddMask, "Add mask")
        Publisher.subscribe(self.RefreshMasks, "Refresh Masks")
        Publisher.subscribe(self.OnCloseProject, "Close project data")
        Publisher.subscribe(self.EditMaskThreshold, "Set mask threshold in notebook")
        Publisher.subscribe(self.EditMaskColour, "Change mask colour in notebook")
        Publisher.subscribe(self.OnChangeCurrentMask, "Change mask selected")
        Publisher.subscribe(self.hide_current_mask, "Hide current mask")
        Publisher.subscribe(self.show_current_mask, "Show current mask")
        Publisher.subscribe(self.update_current_colour, "Set GUI items colour")
        Publisher.subscribe(self.update_selection_state, "Update mask selection state")

    def __init_gui(self):
        # button control with tools (eg. remove, add new, etc)
        self.buttonctrl = ButtonControlPanel(self)

        self.scroll_panel = scrolled.ScrolledPanel(self)
        self.scroll_panel.SetupScrolling()

        # sizer for scrollable content
        self.scroll_sizer = wx.BoxSizer(wx.VERTICAL)
        self.scroll_panel.SetSizer(self.scroll_sizer)

        self.sizer.Add(self.scroll_panel, 1, wx.EXPAND | wx.ALL, 2)
        self.sizer.Add(self.buttonctrl, 0, wx.EXPAND | wx.TOP, 2)

        self.create_category("General")

    def create_category_header(self, parent, category):
        """Create header panel with category controls"""
        header_panel = wx.Panel(parent)
        header_sizer = wx.BoxSizer(wx.HORIZONTAL)

        expand_btn = wx.Button(header_panel, size=(20, 20), label="▼")
        expand_btn.Bind(wx.EVT_BUTTON, lambda evt: self.toggle_category_expansion(category))

        category_label = wx.StaticText(header_panel, label=category)
        category_label.SetFont(category_label.GetFont().Bold())

        header_sizer.Add(expand_btn, 0, wx.ALIGN_CENTER_VERTICAL | wx.LEFT, 2)
        header_sizer.Add(category_label, 1, wx.ALIGN_CENTER_VERTICAL | wx.LEFT, 5)

        header_panel.SetSizer(header_sizer)

        return header_panel, expand_btn

    def create_category(self, category):
        header_panel, expand_btn = self.create_category_header(self.scroll_panel, category)

        # content panel that will be shown/hidden manually
        content_panel = wx.Panel(self.scroll_panel)
        listctrl = MasksListCtrlPanel(content_panel, size=wx.Size(256, 150))
        listctrl.category = category
        content_sizer = wx.BoxSizer(wx.VERTICAL)
        content_sizer.Add(listctrl, 1, wx.EXPAND)
        content_panel.SetSizer(content_sizer)

        self.categories[category] = {
            "header": header_panel,
            "content": content_panel,
            "expand_btn": expand_btn,
            "list": listctrl,
            "expanded": True,
        }

        self.scroll_sizer.Add(header_panel, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 2)
        self.scroll_sizer.Add(content_panel, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 2)

        return listctrl

    def toggle_category_expansion(self, category):
        if category not in self.categories:
            return

        category_info = self.categories[category]
        content_panel = category_info["content"]
        expand_btn = category_info["expand_btn"]
        is_expanded = category_info["expanded"]

        if is_expanded:
            content_panel.Hide()
            expand_btn.SetLabel("▶")
            self.categories[category]["expanded"] = False
        else:
            content_panel.Show()
            expand_btn.SetLabel("▼")
            self.categories[category]["expanded"] = True

        self.update_scroll_layout()

    def update_selection_state(self, category=None):
        """Limit selection to a single category and notify other components."""
        # Without a category, default to no selection broadcast
        if not category or category not in self.categories:
            Publisher.sendMessage("Update selected masks list", indices=[])
            Publisher.sendMessage("Select all masks changed", select_all_active=False)
            return

        # Clear selections in all other categories
        for cat, info in self.categories.items():
            if cat != category:
                lst = info["list"]
                if hasattr(lst, "ClearSelection"):
                    lst.ClearSelection()
        # Collect selection only from the given category
        listctrl = self.categories[category]["list"]
        selected_indices = list(listctrl.GetSelected())
        # Notify slice controller about selection changes
        Publisher.sendMessage("Update selected masks list", indices=selected_indices)
        # Notify task panel about batch mode state for "Create All Surfaces"
        is_batch_mode = len(selected_indices) > 1
        Publisher.sendMessage("Select all masks changed", select_all_active=is_batch_mode)

    def AddMask(self, mask):
        category = getattr(mask, "category", "General")
        if category not in self.categories:
            self.create_category(category)

        self.categories[category]["list"].AddMask(mask)
        self.update_scroll_layout()

        self.update_selection_state(category)

    def RefreshMasks(self, clear_project=False):
        """Destroy all components and clear sizer"""

        self.scroll_sizer.Clear(delete_windows=True)
        self.categories.clear()

        self.create_category("General")

        if not clear_project:
            mask_dict = Project().mask_dict
            for i in sorted(mask_dict.keys()):
                mask = mask_dict[i]
                self.AddMask(mask)
        self.update_scroll_layout()

    def OnPaneChanged(self, evt):
        self.update_scroll_layout()

    def update_scroll_layout(self):
        """Update scroll panel layout"""
        self.scroll_sizer.Layout()
        min_size = self.scroll_sizer.GetMinSize()
        self.scroll_panel.SetVirtualSize(min_size)
        self.scroll_panel.FitInside()
        self.Layout()

    def update_current_colour(self, colour):
        """Handle updating the current mask colour in the respective category list"""
        for category_info in self.categories.values():
            listctrl = category_info["list"]
            if hasattr(listctrl, "current_index") and listctrl.current_index >= 0:
                listctrl.update_current_colour(colour)

    def hide_current_mask(self):
        """Handle hiding the current mask in the respective category list"""
        for category_info in self.categories.values():
            listctrl = category_info["list"]
            if hasattr(listctrl, "current_index") and listctrl.current_index >= 0:
                listctrl.hide_current_mask()

    def show_current_mask(self):
        """Handle showing the current mask in the respective category list"""
        for category_info in self.categories.values():
            listctrl = category_info["list"]
            if hasattr(listctrl, "current_index") and listctrl.current_index >= 0:
                listctrl.show_current_mask()

    def OnChangeCurrentMask(self, index):
        """Handle mask selection change in the appropriate category list"""
        selected_listctrl = None
        local_idx_to_select = -1
        selected_category = None

        for category, category_info in self.categories.items():
            listctrl = category_info["list"]
            if index in listctrl.mask_list_index:
                selected_listctrl = listctrl
                selected_category = category
                local_idx_to_select = listctrl.mask_list_index[index]
                break

        if selected_listctrl and local_idx_to_select != -1:
            for category_info in self.categories.values():
                listctrl = category_info["list"]
                if listctrl is not selected_listctrl:
                    for local_idx in listctrl.mask_list_index.values():
                        listctrl.SetItemImage(local_idx, 0)

            selected_listctrl.OnChangeCurrentMask(local_idx_to_select)

            if selected_category:
                self.update_selection_state(selected_category)

    def EditMaskThreshold(self, index, threshold_range):
        """Edit mask threshold in the appropriate category list"""
        for category_info in self.categories.values():
            listctrl = category_info["list"]
            if index in listctrl.mask_list_index:
                listctrl.EditMaskThreshold(index, threshold_range)
                return

    def EditMaskColour(self, index, colour):
        """Edit mask colour in the appropriate category list"""
        for category_info in self.categories.values():
            listctrl = category_info["list"]
            if index in listctrl.mask_list_index:
                listctrl.EditMaskColour(index, colour)
                return

    def OnCloseProject(self):
        wx.CallAfter(self.RefreshMasks, True)


class ButtonControlPanel(wx.Panel):
    """
    Button control panel that includes data notebook operations.
    TODO: Enhace interface with parent class - it is really messed up
    """

    def __init__(self, parent):
        wx.Panel.__init__(self, parent, pos=wx.Point(0, 50), size=wx.Size(256, 22))
        self.parent = parent
        self.__init_gui()

    def __init_gui(self):
        # Bitmaps to be used in plate buttons
        BMP_NEW = wx.Bitmap(os.path.join(inv_paths.ICON_DIR, "data_new.png"), wx.BITMAP_TYPE_PNG)
        BMP_REMOVE = wx.Bitmap(
            os.path.join(inv_paths.ICON_DIR, "data_remove.png"), wx.BITMAP_TYPE_PNG
        )
        BMP_DUPLICATE = wx.Bitmap(
            os.path.join(inv_paths.ICON_DIR, "data_duplicate.png"), wx.BITMAP_TYPE_PNG
        )
        BMP_IMPORT = wx.Bitmap(
            os.path.join(inv_paths.ICON_DIR, "mask_import_original_min.png"), wx.BITMAP_TYPE_PNG
        )
        BMP_EXPORT = wx.Bitmap(
            os.path.join(inv_paths.ICON_DIR, "mask_export_original_min.png"), wx.BITMAP_TYPE_PNG
        )

        # Plate buttons based on previous bitmaps
        button_style = pbtn.PB_STYLE_SQUARE | pbtn.PB_STYLE_DEFAULT
        button_new = pbtn.PlateButton(
            self, BTN_NEW, "", BMP_NEW, style=button_style, size=wx.Size(24, 20)
        )
        button_new.SetToolTip(_("Create a new mask"))

        button_remove = pbtn.PlateButton(
            self, BTN_REMOVE, "", BMP_REMOVE, style=button_style, size=wx.Size(24, 20)
        )
        button_remove.SetToolTip(_("Remove mask"))

        button_duplicate = pbtn.PlateButton(
            self, BTN_DUPLICATE, "", BMP_DUPLICATE, style=button_style, size=wx.Size(24, 20)
        )
        button_duplicate.SetToolTip(_("Duplicate mask"))

        button_import = pbtn.PlateButton(
            self, BTN_IMPORT_MASK, "", BMP_IMPORT, style=button_style, size=wx.Size(24, 20)
        )
        button_import.SetToolTip(_("Import mask"))

        button_export = pbtn.PlateButton(
            self, BTN_EXPORT_MASK, "", BMP_EXPORT, style=button_style, size=wx.Size(24, 20)
        )
        button_export.SetToolTip(_("Export mask"))

        # Add all controls to gui
        sizer = wx.BoxSizer(wx.HORIZONTAL)
        sizer.Add(button_new, 0, wx.GROW | wx.EXPAND | wx.LEFT)
        sizer.Add(button_remove, 0, wx.GROW | wx.EXPAND)
        sizer.Add(button_duplicate, 0, wx.GROW | wx.EXPAND)
        sizer.Add(button_import, 0, wx.GROW | wx.EXPAND)
        sizer.Add(button_export, 0, wx.GROW | wx.EXPAND)
        self.SetSizer(sizer)
        self.Fit()
        self.Layout()

        # Bindings
        self.Bind(wx.EVT_BUTTON, self.OnButton)

    def OnButton(self, evt):
        id = evt.GetId()
        if id == BTN_NEW:
            self.OnNew()
        elif id == BTN_REMOVE:
            self.OnRemove()
        elif id == BTN_DUPLICATE:
            self.OnDuplicate()
        elif id == BTN_IMPORT_MASK:
            self.OnImportMask()
        elif id == BTN_EXPORT_MASK:
            self.OnExportMask()

    def OnNew(self):
        dialog = dlg.NewMask()

        try:
            if dialog.ShowModal() == wx.ID_OK:
                ok = 1
            else:
                ok = 0
        except wx.PyAssertionError:  # TODO FIX: win64
            ok = 1

        if ok:
            mask_name, thresh, colour = dialog.GetValue()
            if mask_name:
                Publisher.sendMessage(
                    "Create new mask", mask_name=mask_name, thresh=thresh, colour=colour
                )
        dialog.Destroy()

    def OnImportMask(self):
        Publisher.sendMessage("Show import mask dialog")

    def OnExportMask(self):
        all_selected_indices = []
        for category_info in self.parent.categories.values():
            listctrl = category_info["list"]
            selected = listctrl.GetSelected()
            all_selected_indices.extend(selected)

        if all_selected_indices:
            Publisher.sendMessage("Show export mask dialog", mask_indexes=all_selected_indices)
        else:
            dlg.MaskSelectionRequiredForDuplication()

    def OnRemove(self):
        all_selected_indices = []
        # Snapshot to avoid "dictionary changed size during iteration"
        categories_snapshot = list(self.parent.categories.values())
        # First pass: collect selections
        selections = []
        for category_info in categories_snapshot:
            listctrl = category_info["list"]
            selected = list(listctrl.GetSelected())
            all_selected_indices.extend(selected)
            if selected:
                selections.append((listctrl, selected))
        # Second pass: perform removals (delete highest index first)
        for listctrl, selected in selections:
            listctrl.RemoveMasks(sorted(set(selected), reverse=True))

    def OnDuplicate(self):
        all_selected_indices = []
        for category_info in self.parent.categories.values():
            listctrl = category_info["list"]
            selected = listctrl.GetSelected()
            all_selected_indices.extend(selected)

        if all_selected_indices:
            Publisher.sendMessage("Duplicate masks", mask_indexes=all_selected_indices)
        else:
            dlg.MaskSelectionRequiredForDuplication()


class InvListCtrl(wx.ListCtrl):
    def __init__(
        self,
        parent,
        ID=-1,
        pos=wx.DefaultPosition,
        size=wx.DefaultSize,
        style=wx.LC_REPORT | wx.LC_EDIT_LABELS | wx.BORDER_SUNKEN,
    ):
        wx.ListCtrl.__init__(self, parent, ID, pos, size, style=style)
        self.__bind_events_wx()

    def __bind_events_wx(self):
        self.Bind(wx.EVT_LEFT_DOWN, self.OnClickItem)
        self.Bind(wx.EVT_LEFT_DCLICK, self.OnDblClickItem)

    def CreateColourBitmap(self, colour):
        """
        Create a wx Image with a mask colour.
        colour: colour in rgb format(0 - 1)
        """
        image = self.image_gray
        new_image = Image.new("RGB", image.size)
        for x in range(image.size[0]):
            for y in range(image.size[1]):
                pixel_colour = [int(i * image.getpixel((x, y))) for i in colour]
                new_image.putpixel((x, y), tuple(pixel_colour))

        wx_image = wx.Image(new_image.size[0], new_image.size[1])
        try:
            wx_image.SetData(new_image.tostring())
        except Exception:
            wx_image.SetData(new_image.tobytes())
        return wx.Bitmap(wx_image.Scale(16, 16))

    def OnClickItem(self, evt):
        self._click_check = False
        item_idx, flag = self.HitTest(evt.GetPosition())
        if item_idx > -1:
            column_clicked = self.get_column_clicked(evt.GetPosition())
            if column_clicked == 0:
                self._click_check = True
                item = self.GetItem(item_idx, 0)
                flag = not bool(item.GetImage())
                self.SetItemImage(item_idx, int(flag))
                self.OnCheckItem(item_idx, flag)
                return
            elif column_clicked == 1:
                self.OnChangeColor(item_idx)
                return
            elif column_clicked == 5:
                self.OnChangeTransparency(item_idx)
                return
            if evt:
                evt.Skip()

    def OnChangeColor(self, item_idx):
        pass

    def OnChangeTransparency(self, item_idx):
        pass

    def OnDblClickItem(self, evt):
        self._click_check = False
        item_idx, flag = self.HitTest(evt.GetPosition())
        if item_idx > -1:
            column_clicked = self.get_column_clicked(evt.GetPosition())
            if column_clicked == 2:
                item = self.GetItem(item_idx, 2)
                item.SetId(item_idx)
                self.enter_edition(item)
                return
        evt.Skip()

    def enter_edition(self, item):
        ctrl = self.EditLabel(item.GetId())
        w, h = ctrl.GetClientSize()
        w = self.GetColumnWidth(2)
        ctrl.SetClientSize(w, h)
        ctrl.SetValue(item.GetText())
        ctrl.SelectAll()

    def get_column_clicked(self, position):
        """Return the column index at the given client-relative position.
        evt.GetPosition() is already client-relative, so no offset subtraction is needed.
        """
        epx = position[0]
        width_sum = 0
        for i in range(self.GetColumnCount()):
            width_sum += self.GetColumnWidth(i)
            if epx <= width_sum:
                return i
        return -1


class MasksListCtrlPanel(InvListCtrl):
    def __init__(
        self,
        parent,
        ID=-1,
        pos=wx.DefaultPosition,
        size=wx.DefaultSize,
        style=wx.LC_REPORT | wx.LC_EDIT_LABELS | wx.BORDER_SUNKEN,
    ):
        super().__init__(parent, ID, pos, size, style=style)
        self._click_check = False
        self.mask_list_index = {}
        self.current_index = 0
        self.current_color = [255, 255, 255]
        self.__init_columns()
        self.__init_image_list()
        self.__bind_events_wx()
        self.__bind_events()

    def __bind_events_wx(self):
        self.Bind(wx.EVT_LIST_END_LABEL_EDIT, self.OnEditLabel)
        self.Bind(wx.EVT_KEY_UP, self.OnKeyEvent)
        # TODO: fix right click dropdown menu
        # self.Bind(wx.EVT_LIST_ITEM_RIGHT_CLICK, self.on_mouse_right_click)
        self.Bind(wx.EVT_LIST_ITEM_SELECTED, self.on_selection_changed)
        self.Bind(wx.EVT_LIST_ITEM_DESELECTED, self.on_selection_changed)

    def __bind_events(self):
        Publisher.subscribe(self.OnCloseProject, "Close project data")
        Publisher.subscribe(self.OnSelectMaskName, "Select mask name in combo")

    def OnSelectMaskName(self, index):
        """Programmatically synchronize the list selection and eye icons"""
        # Temporarily unbind to avoid infinite loops when we programmatically select
        self.Unbind(wx.EVT_LIST_ITEM_SELECTED)
        self.Unbind(wx.EVT_LIST_ITEM_DESELECTED)

        for global_idx, local_pos in self.mask_list_index.items():
            if global_idx == index:
                self.SetItemState(local_pos, wx.LIST_STATE_SELECTED, wx.LIST_STATE_SELECTED)
                self.SetItemImage(local_pos, 1)  # Eye icon ON
            else:
                self.SetItemState(local_pos, 0, wx.LIST_STATE_SELECTED)
                self.SetItemImage(local_pos, 0)  # Eye icon OFF

        self.Bind(wx.EVT_LIST_ITEM_SELECTED, self.on_selection_changed)
        self.Bind(wx.EVT_LIST_ITEM_DESELECTED, self.on_selection_changed)

    def on_selection_changed(self, evt):
        """Handle selection changes in the mask list"""
        # Authoritatively switch the current mask when selection changes in the list.
        # This ensures 3D preview and project state stay in sync with list highlight.
        selected_indices = self.GetSelected()
        if len(selected_indices) == 1:
            global_idx = selected_indices[0]
            Publisher.sendMessage("Change mask selected", index=global_idx)
            Publisher.sendMessage("Show mask", index=global_idx, value=True)
            if global_idx in self.mask_list_index:
                self.current_index = self.mask_list_index[global_idx]
            # Switch background image to match the mask's derived source
            if hasattr(self, "category"):
                Publisher.sendMessage("Update mask selection state", category=self.category)
            mask = Project().mask_dict[global_idx]
            Publisher.sendMessage("Switch active image by label", label=mask.derived_from)
        elif len(selected_indices) > 1 and hasattr(self, "category"):
            # More than one mask selected, so the task panel can show "Create All Surfaces"
            Publisher.sendMessage("Update mask selection state", category=self.category)

        if evt:
            evt.Skip()

    def on_mouse_right_click(self, event):
        start_idx = 1
        focused_item = self.GetFocusedItem()

        # Create the context menu and add all the menu items
        mask_context_menu = wx.Menu()

        colour_id = mask_context_menu.Append(start_idx, _("Change color"))
        mask_context_menu.Bind(wx.EVT_MENU, self.change_mask_color, colour_id)

        duplicate_id = mask_context_menu.Append(start_idx + 1, _("Duplicate"))
        mask_context_menu.Bind(wx.EVT_MENU, self.duplicate_masks, duplicate_id)

        mask_context_menu.AppendSeparator()

        delete_id = mask_context_menu.Append(start_idx + 2, _("Delete"))
        mask_context_menu.Bind(wx.EVT_MENU, self.delete_mask, delete_id)

        mask_context_menu.AppendSeparator()

        export_id = mask_context_menu.Append(start_idx + 3, _("Export as NIfTI"))
        mask_context_menu.Bind(wx.EVT_MENU, self.export_mask_nifti, export_id)

        # Select the focused mask and show it in the slice viewer
        Publisher.sendMessage("Change mask selected", index=focused_item)
        Publisher.sendMessage("Show mask", index=focused_item, value=True)

        self.PopupMenu(mask_context_menu)
        mask_context_menu.Destroy()

    def update_current_colour(self, colour):
        self.current_colour = colour

    def OnChangeColor(self, item_idx):
        """Open color picker for the clicked mask"""
        global_mask_id = None
        for mask_id, local_pos in self.mask_list_index.items():
            if local_pos == item_idx:
                global_mask_id = mask_id
                break

        if global_mask_id is None:
            return

        Publisher.sendMessage("Change mask selected", index=global_mask_id)
        self.change_mask_color(None)

    def change_mask_color(self, event):
        current_color = self.current_color

        new_color = dlg.ShowColorDialog(color_current=current_color)

        if not new_color:
            return

        Publisher.sendMessage("Change mask colour", colour=new_color)

    def duplicate_masks(self, event):
        selected_items = self.GetSelected()
        if selected_items:
            Publisher.sendMessage("Duplicate masks", mask_indexes=selected_items)
        else:
            dlg.MaskSelectionRequiredForDuplication()

    def delete_mask(self, event):
        result = dlg.ShowConfirmationDialog(msg=_("Delete mask?"))
        if result != wx.ID_OK:
            return
        self.RemoveMasks()

    def export_mask_nifti(self, event):
        selected_items = self.GetSelected()
        if selected_items:
            Publisher.sendMessage("Export masks to nifti", mask_indexes=selected_items)

    def OnKeyEvent(self, event):
        keycode = event.GetKeyCode()
        # Delete key
        if (sys.platform == "darwin") and (keycode == wx.WXK_BACK):
            self.RemoveMasks()
        elif keycode == wx.WXK_DELETE:
            self.RemoveMasks()

    def RemoveMasks(self, selected_items=None):
        """
        Remove selected items.
        """
        if not selected_items:
            selected_items = self.GetSelected()

        if selected_items:
            Publisher.sendMessage("Remove masks", mask_indexes=selected_items)
            wx.CallAfter(Publisher.sendMessage, "Refresh Masks")
        else:
            dlg.MaskSelectionRequiredForRemoval()

    def OnCloseProject(self):
        self.DeleteAllItems()
        self.mask_list_index = {}

    def OnChangeCurrentMask(self, index):
        try:
            self.SetItemImage(index, 1)
            self.current_index = index
        except wx.PyAssertionError:
            # in SetItem(): invalid item index in SetItem
            pass
        for local_idx in self.mask_list_index.values():
            if local_idx != index:
                self.SetItemImage(local_idx, 0)

    def hide_current_mask(self):
        if self.mask_list_index:
            self.SetItemImage(self.current_index, 0)

    def show_current_mask(self):
        if self.mask_list_index:
            self.SetItemImage(self.current_index, 1)

    def __init_columns(self):
        self.InsertColumn(0, "", wx.LIST_FORMAT_CENTER)
        self.InsertColumn(1, "", wx.LIST_FORMAT_CENTER)
        self.InsertColumn(2, _("Name"))
        self.InsertColumn(3, _("Threshold"), wx.LIST_FORMAT_RIGHT)
        self.InsertColumn(4, _("Derived"))

        self.SetColumnWidth(0, 25)
        self.SetColumnWidth(1, 25)
        self.SetColumnWidth(2, 95)
        self.SetColumnWidth(3, 90)
        self.SetColumnWidth(4, 90)

        # Set tooltip to inform users about color clicking
        self.SetToolTip(_("Change mask color"))

    def __init_image_list(self):
        self.imagelist = wx.ImageList(16, 16)

        image = wx.Image(os.path.join(inv_paths.ICON_DIR, "object_invisible.png"))
        bitmap = wx.Bitmap(image.Scale(16, 16))
        bitmap.SetWidth(16)
        bitmap.SetHeight(16)
        self.imagelist.Add(bitmap)

        image = wx.Image(os.path.join(inv_paths.ICON_DIR, "object_visible.png"))
        bitmap = wx.Bitmap(image.Scale(16, 16))
        bitmap.SetWidth(16)
        bitmap.SetHeight(16)
        self.imagelist.Add(bitmap)

        self.SetImageList(self.imagelist, wx.IMAGE_LIST_SMALL)

        self.image_gray = Image.open(os.path.join(inv_paths.ICON_DIR, "object_colour.png"))

    def OnEditLabel(self, evt):
        if not evt.IsEditCancelled():
            index = evt.GetIndex()
            self.SetItem(index, 2, evt.GetLabel())
            Publisher.sendMessage("Change mask name", index=evt.GetIndex(), name=evt.GetLabel())
        evt.Skip()

    def ClearSelection(self):
        """Unselect all items in this list control."""
        count = self.GetItemCount()
        for i in range(count):
            # Clear the SELECTED state bit
            self.SetItemState(i, 0, wx.LIST_STATE_SELECTED)

    def OnCheckItem(self, index, flag):
        global_idx = -1
        for g_id, l_id in self.mask_list_index.items():
            if l_id == index:
                global_idx = g_id
                break

        if global_idx == -1:
            return

        if flag:
            Publisher.sendMessage("Change mask selected", index=global_idx)
            self.current_index = index

        Publisher.sendMessage("Show mask", index=global_idx, value=flag)

        # Switch background image to match the mask's source (Original vs Filtered)
        mask = Project().mask_dict[global_idx]
        Publisher.sendMessage("Switch active image by label", label=mask.derived_from)

    def InsertNewItem(
        self,
        index=0,
        label=_("Mask"),
        threshold="(1000, 4500)",
        colour=None,
        derived_from="original",
    ):
        image = self.CreateColourBitmap(colour)
        image_index = self.imagelist.Add(image)

        self.InsertItem(index, "")
        self.SetItemImage(index, 0)
        self.SetItem(index, 1, "", imageId=image_index)
        self.SetItem(index, 2, label)
        self.SetItem(index, 3, threshold)
        self.SetItem(index, 4, _("Original") if derived_from == "original" else derived_from)
        #  self.SetItemImage(index, 1)
        #  for key in self.mask_list_index.keys():
        #  if key != index:
        #  self.SetItemImage(key, 0)
        #  self.current_index = index

    def AddMask(self, mask):
        if mask.index not in self.mask_list_index:
            local_position = len(self.mask_list_index)
            self.mask_list_index[mask.index] = local_position
            self.InsertNewItem(
                local_position, mask.name, str(mask.threshold_range), mask.colour, mask.derived_from
            )

            # Set checkbox state based on mask.is_shown
            if mask.is_shown:
                self.SetItemImage(local_position, 1)  # Checked
                # Trigger the show mask message to enable menu items
                Publisher.sendMessage("Show mask", index=mask.index, value=True)
            else:
                self.SetItemImage(local_position, 0)  # Unchecked
                Publisher.sendMessage("Show mask", index=mask.index, value=False)

    def EditMaskThreshold(self, global_mask_id, threshold_range):
        if global_mask_id in self.mask_list_index:
            local_pos = self.mask_list_index[global_mask_id]
            try:
                if 0 <= local_pos < self.GetItemCount():
                    self.SetItem(local_pos, 3, str(threshold_range))
            except wx.wxAssertionError:
                pass  # ignore assertion errors for invalid indices

    def EditMaskColour(self, global_mask_id, colour):
        if global_mask_id in self.mask_list_index:
            local_pos = self.mask_list_index[global_mask_id]
            try:
                if 0 <= local_pos < self.GetItemCount():
                    self.imagelist.Replace(local_pos + 2, self.CreateColourBitmap(colour))
                    self.RefreshItem(local_pos)
            except wx.wxAssertionError:
                pass  # ignore assertion errors for invalid indices

    def GetSelected(self):
        """
        Return all items selected (highlighted).
        """
        selected = []
        for global_mask_id, local_pos in self.mask_list_index.items():
            if self.IsSelected(local_pos):
                selected.append(global_mask_id)
        selected.sort(reverse=True)
        return selected


# -------------------------------------------------
# -------------------------------------------------
class SurfacePage(wx.Panel):
    """
    Page related to surface items.
    """

    def __init__(self, parent):
        wx.Panel.__init__(self, parent)
        self.categories = {}
        self.sizer = wx.BoxSizer(wx.VERTICAL)
        self.SetSizer(self.sizer)

        self.__init_gui()

        Publisher.subscribe(self.AddSurface, "Update surface info in GUI")
        Publisher.subscribe(self.OnRepopulateSurfaces, "Repopulate surfaces")
        Publisher.subscribe(self.OnCloseProject, "Close project data")
        Publisher.subscribe(self.EditSurfaceTransparency, "Set surface transparency")
        Publisher.subscribe(self.EditSurfaceColour, "Set surface colour")
        Publisher.subscribe(self.OnShowSingle, "Show single surface")
        Publisher.subscribe(self.OnShowMultiple, "Show multiple surfaces")
        Publisher.subscribe(self.update_current_surface_data, "Update surface info in GUI")
        Publisher.subscribe(self.update_select_all_checkbox, "Update surface select all checkbox")
        Publisher.subscribe(self.UpdateVisibilityButton, "Update surface visibility button")

    def __init_gui(self):
        # button control with tools (eg. remove, add new, etc)
        self.buttonctrl = SurfaceButtonControlPanel(self)

        # Create scrolled panel for categories
        self.scroll_panel = scrolled.ScrolledPanel(self)
        self.scroll_panel.SetupScrolling()

        # Sizer for scrollable content
        self.scroll_sizer = wx.BoxSizer(wx.VERTICAL)
        self.scroll_panel.SetSizer(self.scroll_sizer)

        self.sizer.Add(self.scroll_panel, 1, wx.EXPAND | wx.ALL, 2)
        self.sizer.Add(self.buttonctrl, 0, wx.EXPAND | wx.TOP, 2)

        self.create_category("General")

    def create_category_header(self, parent, category):
        """Create header panel with category controls"""
        header_panel = wx.Panel(parent)
        header_sizer = wx.BoxSizer(wx.HORIZONTAL)

        expand_btn = wx.Button(header_panel, size=(20, 20), label="▼")
        expand_btn.Bind(wx.EVT_BUTTON, lambda evt: self.toggle_category_expansion(category))

        # Category label
        category_label = wx.StaticText(header_panel, label=category)
        category_label.SetFont(category_label.GetFont().Bold())

        invisible_image = wx.Image(os.path.join(inv_paths.ICON_DIR, "object_invisible.png"))
        invisible_bitmap = wx.Bitmap(invisible_image.Scale(16, 16))
        visible_image = wx.Image(os.path.join(inv_paths.ICON_DIR, "object_visible.png"))
        visible_bitmap = wx.Bitmap(visible_image.Scale(16, 16))

        # Visibility toggle button with icon
        visibility_btn = wx.BitmapButton(header_panel, size=(24, 24))
        visibility_btn.SetBitmap(visible_bitmap)
        visibility_btn.Bind(wx.EVT_BUTTON, lambda evt: self.on_category_visibility_toggle(category))

        # Select all checkbox
        select_all_cb = wx.CheckBox(header_panel, label="", style=wx.CHK_3STATE)
        select_all_cb.SetToolTip("Select/Unselect all surfaces in this category")
        select_all_cb.Bind(
            wx.EVT_CHECKBOX, lambda evt: self.on_category_select_all(category, evt.IsChecked())
        )

        header_sizer.Add(expand_btn, 0, wx.ALIGN_CENTER_VERTICAL | wx.LEFT, 2)
        header_sizer.Add(category_label, 1, wx.ALIGN_CENTER_VERTICAL | wx.LEFT, 5)
        header_sizer.Add(visibility_btn, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 2)
        header_sizer.Add(select_all_cb, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 5)

        header_panel.SetSizer(header_sizer)

        return (
            header_panel,
            expand_btn,
            visibility_btn,
            select_all_cb,
            invisible_bitmap,
            visible_bitmap,
        )

    def create_category(self, category):
        (
            header_panel,
            expand_btn,
            visibility_btn,
            select_all_cb,
            invisible_bitmap,
            visible_bitmap,
        ) = self.create_category_header(self.scroll_panel, category)

        content_panel = wx.Panel(self.scroll_panel)
        listctrl = SurfacesListCtrlPanel(content_panel, size=wx.Size(256, 150), category=category)
        content_sizer = wx.BoxSizer(wx.VERTICAL)
        content_sizer.Add(listctrl, 1, wx.EXPAND)
        content_panel.SetSizer(content_sizer)

        # Store references
        self.categories[category] = {
            "header": header_panel,
            "content": content_panel,
            "expand_btn": expand_btn,
            "visibility_btn": visibility_btn,
            "select_all_cb": select_all_cb,
            "list": listctrl,
            "invisible_bitmap": invisible_bitmap,
            "visible_bitmap": visible_bitmap,
            "expanded": True,
        }

        self.scroll_sizer.Add(header_panel, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 2)
        self.scroll_sizer.Add(content_panel, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 2)
        self.UpdateVisibilityButton()

        return listctrl

    def toggle_category_expansion(self, category):
        if category not in self.categories:
            return

        category_info = self.categories[category]
        content_panel = category_info["content"]
        expand_btn = category_info["expand_btn"]
        is_expanded = category_info["expanded"]

        if is_expanded:
            content_panel.Hide()
            expand_btn.SetLabel("▶")
            self.categories[category]["expanded"] = False
        else:
            content_panel.Show()
            expand_btn.SetLabel("▼")
            self.categories[category]["expanded"] = True

        self.update_scroll_layout()

    def on_category_visibility_toggle(self, category):
        if category not in self.categories:
            return

        new_visibility = not self.HasVisibleSurfaces(category)
        listctrl = self.categories[category]["list"]
        for global_surface_id, local_pos in listctrl.surface_list_index.items():
            listctrl.SetItemImage(local_pos, int(new_visibility))
            Publisher.sendMessage(
                "Show surface", index=global_surface_id, visibility=new_visibility
            )
        self.UpdateVisibilityButton()

    def HasVisibleSurfaces(self, category):
        listctrl = self.categories[category]["list"]
        for local_pos in listctrl.surface_list_index.values():
            try:
                if listctrl.GetItem(local_pos, 0).GetImage() == 1:
                    return True
            except wx.wxAssertionError:
                continue
        return False

    def UpdateVisibilityButton(self):
        for category, category_info in self.categories.items():
            has_visible_surfaces = self.HasVisibleSurfaces(category)
            button = category_info["visibility_btn"]
            button.SetBitmap(
                category_info["visible_bitmap" if has_visible_surfaces else "invisible_bitmap"]
            )
            button.SetToolTip(
                _("Hide all surfaces") if has_visible_surfaces else _("Show all surfaces")
            )
            button.Enable(bool(category_info["list"].surface_list_index))

    def on_category_select_all(self, category, select_all):
        """Select or unselect all surfaces in the given category"""
        if category not in self.categories:
            return

        listctrl = self.categories[category]["list"]

        for local_pos in listctrl.surface_list_index.values():
            if select_all:
                listctrl.SetItemState(local_pos, wx.LIST_STATE_SELECTED, wx.LIST_STATE_SELECTED)
            else:
                listctrl.SetItemState(local_pos, 0, wx.LIST_STATE_SELECTED)

    def update_select_all_checkbox(self, category):
        """Update the select all checkbox state based on current selection"""
        if category not in self.categories:
            return

        listctrl = self.categories[category]["list"]
        select_all_cb = self.categories[category]["select_all_cb"]

        total_items = len(listctrl.surface_list_index)
        if total_items == 0:
            select_all_cb.Set3StateValue(wx.CHK_UNCHECKED)
            return

        selected_items = len(listctrl.GetSelected())

        if selected_items == 0:
            select_all_cb.Set3StateValue(wx.CHK_UNCHECKED)
        elif selected_items == total_items:
            select_all_cb.Set3StateValue(wx.CHK_CHECKED)
        else:
            select_all_cb.Set3StateValue(wx.CHK_UNDETERMINED)

    def AddSurface(self, surface):
        category = getattr(surface, "category", "General")
        if category not in self.categories:
            self.create_category(category)

        self.categories[category]["list"].InsertSurfaceItem(surface)
        self.update_scroll_layout()
        self.update_select_all_checkbox(category)

        self.UpdateVisibilityButton()

    def OnRepopulateSurfaces(self, clear_project=False):
        wx.CallAfter(self.RepopulateSurfaces, clear_project)

    def RepopulateSurfaces(self, clear_project=False):
        # Properly destroy all components and clear sizer
        self.scroll_sizer.Clear(delete_windows=True)
        self.categories.clear()

        if not clear_project:
            self.create_category("General")
            surface_dict = Project().surface_dict
            for i in sorted(surface_dict.keys()):
                surface = surface_dict[i]
                self.AddSurface(surface)
        else:
            # Just create an empty General category for clean state
            self.create_category("General")

        self.update_scroll_layout()
        self.UpdateVisibilityButton()

    def OnPaneChanged(self, evt):
        self.update_scroll_layout()

    def update_scroll_layout(self):
        """Update scroll panel layout"""
        self.scroll_sizer.Layout()
        min_size = self.scroll_sizer.GetMinSize()
        self.scroll_panel.SetVirtualSize(min_size)
        self.scroll_panel.FitInside()
        self.Layout()

    def OnCloseProject(self):
        self.RepopulateSurfaces(clear_project=True)

    def EditSurfaceColour(self, surface_index, colour):
        """Edit surface colour in the appropriate category list"""
        for category_info in self.categories.values():
            listctrl = category_info["list"]
            if surface_index in listctrl.surface_list_index:
                listctrl.EditSurfaceColour(surface_index, colour)
                return

    def EditSurfaceTransparency(self, surface_index, transparency):
        for category_info in self.categories.values():
            listctrl = category_info["list"]
            if surface_index in listctrl.surface_list_index:
                listctrl.EditSurfaceTransparency(surface_index, transparency)
                return

    def update_current_surface_data(self, surface):
        for category_info in self.categories.values():
            listctrl = category_info["list"]
            listctrl.update_current_surface_data(surface)

    def OnShowSingle(self, index, visibility):
        for category_info in self.categories.values():
            listctrl = category_info["list"]
            for key in list(listctrl.surface_list_index.keys()):
                show = (key == index) and visibility
                local_idx = listctrl.surface_list_index[key]
                listctrl.SetItemImage(local_idx, int(show))
                Publisher.sendMessage("Show surface", index=key, visibility=show)
        self.UpdateVisibilityButton()

    def OnShowMultiple(self, index_list, visibility):
        for category_info in self.categories.values():
            listctrl = category_info["list"]
            for key in list(listctrl.surface_list_index.keys()):
                show = (key in index_list) and visibility
                local_idx = listctrl.surface_list_index[key]
                # InvListCtrl/SurfacesListCtrlPanel does not expose GetItemImage in all builds.
                # Read the current image through GetItem and only publish when visibility changes.
                current_img = listctrl.GetItem(local_idx, 0).GetImage()
                if current_img != int(show):
                    listctrl.SetItemImage(local_idx, int(show))
                    Publisher.sendMessage("Show surface", index=key, visibility=show)
        self.UpdateVisibilityButton()


class SurfaceButtonControlPanel(wx.Panel):
    """
    Button control panel that includes data notebook operations.
    TODO: Enhace interface with parent class - it is really messed up
    """

    def __init__(self, parent):
        wx.Panel.__init__(self, parent, pos=wx.Point(0, 50), size=wx.Size(256, 22))
        self.parent = parent
        self.__init_gui()

    def __init_gui(self):
        # Bitmaps to be used in plate buttons
        BMP_NEW = wx.Bitmap(os.path.join(inv_paths.ICON_DIR, "data_new.png"), wx.BITMAP_TYPE_PNG)
        BMP_REMOVE = wx.Bitmap(
            os.path.join(inv_paths.ICON_DIR, "data_remove.png"), wx.BITMAP_TYPE_PNG
        )
        BMP_DUPLICATE = wx.Bitmap(
            os.path.join(inv_paths.ICON_DIR, "data_duplicate.png"), wx.BITMAP_TYPE_PNG
        )
        BMP_OPEN = wx.Bitmap(
            os.path.join(inv_paths.ICON_DIR, "surface_import_original_min.png"), wx.BITMAP_TYPE_PNG
        )

        BMP_EXPORT = wx.Bitmap(
            os.path.join(inv_paths.ICON_DIR, "surface_export_original_min.png"), wx.BITMAP_TYPE_PNG
        )

        # Plate buttons based on previous bitmaps
        button_style = pbtn.PB_STYLE_SQUARE | pbtn.PB_STYLE_DEFAULT
        button_new = pbtn.PlateButton(
            self, BTN_NEW, "", BMP_NEW, style=button_style, size=wx.Size(24, 20)
        )
        button_new.SetToolTip(_("Create a new surface"))

        button_remove = pbtn.PlateButton(
            self, BTN_REMOVE, "", BMP_REMOVE, style=button_style, size=wx.Size(24, 20)
        )
        button_remove.SetToolTip(_("Remove surface"))

        button_duplicate = pbtn.PlateButton(
            self, BTN_DUPLICATE, "", BMP_DUPLICATE, style=button_style, size=wx.Size(24, 20)
        )
        button_duplicate.SetToolTip(_("Duplicate surface"))

        button_open = pbtn.PlateButton(
            self, BTN_OPEN, "", BMP_OPEN, style=button_style, size=wx.Size(24, 20)
        )
        button_open.SetToolTip(_("Import a surface file into InVesalius"))

        button_export = pbtn.PlateButton(
            self, BTN_EXPORT_SURFACE, "", BMP_EXPORT, style=button_style, size=wx.Size(24, 20)
        )
        button_export.SetToolTip(_("Export surface"))

        # Add all controls to gui
        sizer = wx.BoxSizer(wx.HORIZONTAL)
        sizer.Add(button_new, 0, wx.GROW | wx.EXPAND | wx.LEFT)
        sizer.Add(button_remove, 0, wx.GROW | wx.EXPAND)
        sizer.Add(button_duplicate, 0, wx.GROW | wx.EXPAND)
        sizer.Add(button_open, 0, wx.GROW | wx.EXPAND)
        sizer.Add(button_export, 0, wx.GROW | wx.EXPAND)
        self.SetSizer(sizer)
        self.Fit()

        # Bindings
        self.Bind(wx.EVT_BUTTON, self.OnButton)

    def OnButton(self, evt):
        id = evt.GetId()
        if id == BTN_NEW:
            self.OnNew()
        elif id == BTN_REMOVE:
            self.OnRemove()
        elif id == BTN_DUPLICATE:
            self.OnDuplicate()
        elif id == BTN_OPEN:
            self.OnOpenMesh()
        elif id == BTN_EXPORT_SURFACE:
            self.OnExportSurface()

    def OnNew(self):
        sl = slice_.Slice()
        dialog = dlg.SurfaceCreationDialog(
            None, -1, _("New surface"), mask_edited=sl.current_mask.was_edited
        )
        try:
            if dialog.ShowModal() == wx.ID_OK:
                ok = 1
            else:
                ok = 0
        except wx.PyAssertionError:  # TODO FIX: win64
            ok = 1

        if ok:
            surface_options = dialog.GetValue()

            Publisher.sendMessage("Create surface from index", surface_parameters=surface_options)
        dialog.Destroy()

    def OnRemove(self):
        all_selected_indices = []
        for category_info in self.parent.categories.values():
            listctrl = category_info["list"]
            selected = listctrl.GetSelected()
            all_selected_indices.extend(selected)

        if all_selected_indices:
            Publisher.sendMessage("Remove surfaces", surface_indexes=all_selected_indices)
            wx.CallAfter(Publisher.sendMessage, "Repopulate surfaces")
        else:
            dlg.SurfaceSelectionRequiredForRemoval()

    def OnDuplicate(self):
        all_selected_indices = []
        for category_info in self.parent.categories.values():
            listctrl = category_info["list"]
            selected = listctrl.GetSelected()
            all_selected_indices.extend(selected)

        if all_selected_indices:
            Publisher.sendMessage("Duplicate surfaces", surface_indexes=all_selected_indices)
        else:
            dlg.SurfaceSelectionRequiredForDuplication()

    def OnOpenMesh(self):
        filename = dlg.ShowImportMeshFilesDialog()
        if filename:
            Publisher.sendMessage("Import surface file", filename=filename)

    def OnExportSurface(self):
        from invesalius.data.slice_ import Slice
        from invesalius.data.visualization.surface_painting_visualizer import SurfacePainting
        from invesalius.gui.task_exporter import (
            INDEX_TO_EXTENSION,
            INDEX_TO_TYPE_3D,
            WILDCARD_SAVE_3D,
        )

        project_obj = Project()
        n_surface = 0
        presentation = SurfacePainting().presentation

        for index in project_obj.surface_dict:
            if presentation.visible(project_obj.surface_dict[index]):
                n_surface += 1

        if not n_surface:
            wx.MessageBox(
                _("You need to create a surface and make it visible before exporting it."),
                _("InVesalius 3"),
                wx.OK | wx.ICON_INFORMATION,
            )
            return

        if sys.platform == "win32":
            project_name = pathlib.Path(project_obj.name).stem
        else:
            project_name = pathlib.Path(project_obj.name).stem + ".stl"

        session = ses.Session()
        last_directory = session.GetConfig("last_directory_3d_surface", "")

        dlg_message = _("Save 3D surface as...")
        dlg_style = wx.FD_SAVE | wx.FD_OVERWRITE_PROMPT

        convert_to_world = False
        if Slice().has_affine():
            export_dlg = dlg.FileSelectionDialog(
                title=dlg_message, default_dir=last_directory, wildcard=WILDCARD_SAVE_3D
            )
            conversion_radio_box = wx.RadioBox(
                export_dlg,
                -1,
                _("Export in"),
                choices=const.SURFACE_SPACE_CHOICES,
                style=wx.RA_SPECIFY_ROWS,
            )
            export_dlg.sizer.Hide(0)
            export_dlg.sizer.Add(conversion_radio_box, 0, wx.LEFT)
            export_dlg.sizer.Layout()
            export_dlg.FitSizers()

            if export_dlg.ShowModal() == wx.ID_OK:
                convert_to_world = conversion_radio_box.GetSelection() == const.SURFACE_SPACE_WORLD
            else:
                export_dlg.Destroy()
                return
            export_dlg.Destroy()

        export_dlg = wx.FileDialog(
            None,
            dlg_message,
            last_directory,
            project_name,
            WILDCARD_SAVE_3D,
            dlg_style,
        )
        export_dlg.SetFilterIndex(3)  # default STL

        if export_dlg.ShowModal() == wx.ID_OK:
            filetype_index = export_dlg.GetFilterIndex()
            filetype = INDEX_TO_TYPE_3D[filetype_index]
            filename = export_dlg.GetPath()
            extension = INDEX_TO_EXTENSION[filetype_index]
            if sys.platform != "win32":
                if filename.split(".")[-1] != extension:
                    filename = filename + "." + extension

            if filename:
                last_directory = os.path.split(filename)[0]
                session.SetConfig("last_directory_3d_surface", last_directory)

            Publisher.sendMessage(
                "Export surface to file",
                filename=filename,
                filetype=filetype,
                convert_to_world=convert_to_world,
            )
        export_dlg.Destroy()


class SurfacesListCtrlPanel(InvListCtrl):
    def __init__(
        self,
        parent,
        ID=-1,
        pos=wx.DefaultPosition,
        size=wx.DefaultSize,
        style=wx.LC_REPORT | wx.LC_EDIT_LABELS | wx.BORDER_SUNKEN,
        category="General",
    ):
        super().__init__(parent, ID, pos, size, style=style)
        self._click_check = False
        self.category = category
        self.__init_columns()
        self.__init_image_list()
        self.__init_evt()
        self.__bind_events_wx()

        # Color of the currently selected surface when opening context menu, default is white
        self.current_color = [255, 255, 255]
        self.current_transparency = 0
        self.surface_list_index = {}
        self.surface_bmp_idx_to_name = {}
        self.item_images = {}  # maps row index -> image index (0 or 1)

    def __init_evt(self):
        pass

    def __bind_events_wx(self):
        self.Bind(wx.EVT_LIST_END_LABEL_EDIT, self.OnEditLabel)
        self.Bind(wx.EVT_LIST_ITEM_SELECTED, self.on_selection_changed)
        self.Bind(wx.EVT_LIST_ITEM_DESELECTED, self.on_selection_changed)
        self.Bind(wx.EVT_KEY_UP, self.OnKeyEvent)
        self.Bind(wx.EVT_LIST_ITEM_RIGHT_CLICK, self.on_mouse_right_click)

    def on_selection_changed(self, evt):
        Publisher.sendMessage("Update surface select all checkbox", category=self.category)
        if evt:
            evt.Skip()

    def on_mouse_right_click(self, event):
        start_idx = 1
        local_idx = event.GetIndex()

        global_surface_id = None
        for g_id, l_id in self.surface_list_index.items():
            if l_id == local_idx:
                global_surface_id = g_id
                break

        if global_surface_id is None:
            return

        # Select the surface that was clicked
        Publisher.sendMessage("Change surface selected", surface_index=global_surface_id)

        # Create the context menu and add all the menu items
        surface_context_menu = wx.Menu()

        from invesalius.data.visualization.surface_painting_visualizer import SurfacePainting

        surface = Project().surface_dict[global_surface_id]
        painting = SurfacePainting()
        modes = painting.available_modes(surface)
        if modes:
            modes_menu = wx.Menu()
            for name, label in [("", _("Original"))] + [(mode.name, mode.name) for mode in modes]:
                item = modes_menu.AppendRadioItem(wx.ID_ANY, label)
                item.Check(surface.painting_mode == name)
                modes_menu.Bind(
                    wx.EVT_MENU,
                    lambda evt, name=name: painting.select(surface, name),
                    item,
                )
            surface_context_menu.AppendSubMenu(modes_menu, _("Color map mode"))
        if ses.Session().GetConfig("mode") == const.MODE_NAVIGATOR:
            peeling = painting.peeling
            if peeling.available(surface):
                item = surface_context_menu.AppendCheckItem(wx.ID_ANY, _("Use peel for Original"))
                item.Check(peeling.selected)
                item.Enable(peeling.can_select(surface))
                surface_context_menu.Bind(
                    wx.EVT_MENU,
                    lambda evt: peeling.select(surface, evt.IsChecked()),
                    item,
                )
            if self.category == "General" and surface.frozen_map is None:
                item = surface_context_menu.AppendCheckItem(wx.ID_ANY, _("Assign as brain"))
                item.Enable(not surface.peel_only)
                surface_context_menu.Bind(
                    wx.EVT_MENU_OPEN,
                    lambda evt, item=item: item.Check(surface.anatomical_role == "brain"),
                )
                surface_context_menu.Bind(
                    wx.EVT_MENU,
                    lambda evt: self.assign_brain(surface, evt.IsChecked()),
                    item,
                )
        if surface_context_menu.GetMenuItemCount():
            surface_context_menu.AppendSeparator()

        colour_id = surface_context_menu.Append(start_idx, _("Change color"))
        colour_id.Enable(surface.can_edit_colour)
        surface_context_menu.Bind(
            wx.EVT_MENU,
            lambda evt: self.change_surface_color(surface_index=global_surface_id),
            colour_id,
        )

        transparency_id = surface_context_menu.Append(start_idx + 1, _("Change transparency"))
        surface_context_menu.Bind(
            wx.EVT_MENU,
            lambda evt: self.change_transparency(surface_index=global_surface_id),
            transparency_id,
        )

        duplicate_id = surface_context_menu.Append(start_idx + 2, _("Duplicate"))
        surface_context_menu.Bind(wx.EVT_MENU, self.duplicate_surface, duplicate_id)

        surface_context_menu.AppendSeparator()

        properties_id = surface_context_menu.Append(start_idx + 3, _("Properties"))
        surface_context_menu.Bind(
            wx.EVT_MENU,
            lambda evt: self.OnShowProperties(surface_index=global_surface_id),
            properties_id,
        )

        surface_context_menu.AppendSeparator()

        delete_id = surface_context_menu.Append(start_idx + 4, _("Delete"))
        surface_context_menu.Bind(wx.EVT_MENU, self.delete_surface, delete_id)

        self.PopupMenu(surface_context_menu)
        surface_context_menu.Destroy()

    def assign_brain(self, surface, assigned):
        Project().SetBrainSurface(surface if assigned else None)
        ses.Session().ChangeProject()

    def update_current_surface_data(self, surface):
        self.current_color = [int(255 * c) for c in surface.colour][:3]
        self.current_transparency = int(100 * surface.transparency)

    def OnClickItem(self, evt):
        self._click_check = False
        item_idx, flag = self.HitTest(evt.GetPosition())
        if item_idx > -1:
            column_clicked = self.get_column_clicked(evt.GetPosition())
            if column_clicked == 0:
                self._click_check = True
                item = self.GetItem(item_idx, 0)
                flag = not bool(item.GetImage())
                self.SetItemImage(item_idx, int(flag))
                self.OnCheckItem(item_idx, flag)
                return
            elif column_clicked == 1:
                self.OnChangeColor(item_idx)
                return
            elif column_clicked in (2, 3, 4):
                # Let the native list handle selection, including Ctrl/Shift clicks.
                global_surface_id = None
                for surface_id, local_pos in self.surface_list_index.items():
                    if local_pos == item_idx:
                        global_surface_id = surface_id
                        break
                if global_surface_id is not None:
                    Publisher.sendMessage(
                        "Change surface selected", surface_index=global_surface_id
                    )
            elif column_clicked == 5:
                self.OnChangeTransparency(item_idx)
                return
        evt.Skip()

    def OnDblClickItem(self, evt):
        item_idx, _ = self.HitTest(evt.GetPosition())
        if item_idx > -1 and self.get_column_clicked(evt.GetPosition()) == 2:
            self.ShowRenameDialog(item_idx)
            return
        super().OnDblClickItem(evt)

    def ShowRenameDialog(self, item_idx):
        """Show a dialog to rename the surface."""
        import wx

        # Get current name (Col 2 for surfaces)
        current_name = self.GetItemText(item_idx, 2)

        # Show rename dialog
        dlg = wx.TextEntryDialog(
            self, _("Enter new name:"), _("Rename Surface"), value=current_name
        )

        if dlg.ShowModal() == wx.ID_OK:
            new_name = dlg.GetValue()
            if new_name and new_name != current_name:
                # Update the list
                self.SetItem(item_idx, 2, new_name)

                # Find global ID
                global_surface_id = None
                for surface_id, local_pos in self.surface_list_index.items():
                    if local_pos == item_idx:
                        global_surface_id = surface_id
                        break

                if global_surface_id is not None:
                    Publisher.sendMessage(
                        "Change surface name", index=global_surface_id, name=new_name
                    )

        dlg.Destroy()

    def OnChangeColor(self, item_idx):
        global_surface_id = None
        for surface_id, local_pos in self.surface_list_index.items():
            if local_pos == item_idx:
                global_surface_id = surface_id
                break

        if global_surface_id is None:
            return

        Publisher.sendMessage("Change surface selected", surface_index=global_surface_id)
        self.change_surface_color(surface_index=global_surface_id)

    def change_surface_color(self, event=None, surface_index=None):
        if surface_index is not None:
            global_surface_id = surface_index
        else:
            local_idx = self.GetFocusedItem()
            global_surface_id = None
            for g_id, l_id in self.surface_list_index.items():
                if l_id == local_idx:
                    global_surface_id = g_id
                    break

        if global_surface_id is None:
            return

        surface = Project().surface_dict[global_surface_id]
        if not surface.can_edit_colour:
            return
        current_color = [int(255 * value) for value in surface.colour[:3]]

        new_color = dlg.ShowColorDialog(color_current=current_color)

        if not new_color:
            return

        new_vtk_color = [c / 255.0 for c in new_color]

        Publisher.sendMessage(
            "Set surface colour", surface_index=global_surface_id, colour=new_vtk_color
        )

        Publisher.sendMessage("Change surface selected", surface_index=global_surface_id)

    def OnChangeTransparency(self, item_idx):
        global_surface_id = None
        for surface_id, local_pos in self.surface_list_index.items():
            if local_pos == item_idx:
                global_surface_id = surface_id
                break

        if global_surface_id is None:
            return

        Publisher.sendMessage("Change surface selected", surface_index=global_surface_id)
        self.change_transparency(surface_index=global_surface_id)

    def change_transparency(self, event=None, surface_index=None):
        if surface_index is not None:
            global_surface_id = surface_index
        else:
            local_idx = self.GetFocusedItem()
            global_surface_id = None
            for g_id, l_id in self.surface_list_index.items():
                if l_id == local_idx:
                    global_surface_id = g_id
                    break

        if global_surface_id is None:
            return

        initial_value = self.current_transparency

        transparency_dialog = dlg.SurfaceTransparencyDialog(
            self,
            surface_index=global_surface_id,
            transparency=initial_value,
        )

        if transparency_dialog.ShowModal() == wx.ID_OK:
            new_value = transparency_dialog.get_value()
        else:
            new_value = initial_value

        transparency_dialog.Destroy()

        Publisher.sendMessage(
            "Set surface transparency",
            surface_index=global_surface_id,
            transparency=new_value / 100.0,
        )

        Publisher.sendMessage("Change surface selected", surface_index=global_surface_id)

    def duplicate_surface(self, event):
        selected_items = self.GetSelected()
        if selected_items:
            Publisher.sendMessage("Duplicate surfaces", surface_indexes=selected_items)
        else:
            dlg.SurfaceSelectionRequiredForDuplication()

    def delete_surface(self, event):
        result = dlg.ShowConfirmationDialog(msg=_("Delete surface?"))
        if result != wx.ID_OK:
            return
        self.RemoveSurfaces()

    def OnShowProperties(self, event=None, surface_index=None):
        """Show properties for the selected surface"""
        if surface_index is None:
            local_idx = self.GetFocusedItem()
            global_surface_id = None
            for g_id, l_id in self.surface_list_index.items():
                if l_id == local_idx:
                    global_surface_id = g_id
                    break
        else:
            global_surface_id = surface_index

        if global_surface_id is None:
            return

        # Get the surface from the project
        proj = Project()
        if global_surface_id not in proj.surface_dict:
            return

        surface = proj.surface_dict[global_surface_id]
        polydata = surface.polydata

        # Show progress window
        progress = dlg.CalculateSurfacePropertiesProgressWindow()
        wx.SafeYield()

        try:
            # Calculate properties
            num_triangles = polydata.GetNumberOfCells()
            num_points = polydata.GetNumberOfPoints()
            progress.Update()

            # Calculate edges using vtkExtractEdges
            from vtkmodules.vtkFiltersCore import vtkExtractEdges

            edges_filter = vtkExtractEdges()
            edges_filter.SetInputData(polydata)
            edges_filter.Update()
            num_edges = edges_filter.GetOutput().GetNumberOfLines()
            progress.Update()

            # Calculate shells using vtkConnectivityFilter
            from vtkmodules.vtkFiltersCore import vtkConnectivityFilter

            connectivity_filter = vtkConnectivityFilter()
            connectivity_filter.SetInputData(polydata)
            connectivity_filter.SetExtractionModeToAllRegions()
            connectivity_filter.Update()
            num_shells = connectivity_filter.GetNumberOfExtractedRegions()
            progress.Update()

            # Format the message
            message = (
                f"Surface: {surface.name}\n\n"
                f"Number of triangles: {num_triangles:,}\n"
                f"Number of points: {num_points:,}\n"
                f"Number of edges: {num_edges:,}\n"
                f"Number of shells: {num_shells:,}"
            )

        finally:
            # Close progress window
            progress.Close()

        # Show message box
        wx.MessageBox(message, _("Surface Properties"), wx.OK | wx.ICON_INFORMATION)

    def OnKeyEvent(self, event):
        keycode = event.GetKeyCode()
        # Delete key
        if (sys.platform == "darwin") and (keycode == wx.WXK_BACK):
            self.RemoveSurfaces()
        elif keycode == wx.WXK_DELETE:
            self.RemoveSurfaces()

    def RemoveSurfaces(self, selected_items=None):
        """
        Remove item given its index.
        """
        if not selected_items:
            selected_items = self.GetSelected()

        if selected_items:
            Publisher.sendMessage("Remove surfaces", surface_indexes=selected_items)
            # Defer rebuild to avoid destroying list controls in the same
            # native event cycle that triggered the deletion (macOS crash).
            wx.CallAfter(Publisher.sendMessage, "Repopulate surfaces")
        else:
            dlg.SurfaceSelectionRequiredForRemoval()

    def OnCloseProject(self):
        self.DeleteAllItems()
        self.surface_list_index = {}
        self.surface_bmp_idx_to_name = {}

    def OnItemSelected_(self, evt):
        # Note: DON'T rename to OnItemSelected!!!
        # Otherwise the parent's method will be overwritten and other
        # things will stop working, e.g.: OnCheckItem

        # last_surface_index = evt.Index
        # Publisher.sendMessage('Change measurement selected', last_index)
        evt.Skip()

    def GetSelected(self):
        """
        Return all items selected (highlighted).
        """
        selected = []
        for global_surface_id, local_pos in self.surface_list_index.items():
            if self.IsSelected(local_pos):
                selected.append(global_surface_id)
        selected.sort(reverse=True)
        return selected

    def __init_columns(self):
        self.InsertColumn(0, "", wx.LIST_FORMAT_CENTER)
        self.InsertColumn(1, "", wx.LIST_FORMAT_CENTER)
        self.InsertColumn(2, _("Name"))
        self.InsertColumn(3, _("Volume (mm³)"))
        self.InsertColumn(4, _("Area (mm²)"))
        self.InsertColumn(5, _("Transparency"), wx.LIST_FORMAT_RIGHT)

        self.SetColumnWidth(0, 25)
        self.SetColumnWidth(1, 25)
        self.SetColumnWidth(2, 85)
        self.SetColumnWidth(3, 85)
        self.SetColumnWidth(4, 85)
        self.SetColumnWidth(5, 80)

    def __init_image_list(self):
        self.imagelist = wx.ImageList(16, 16)

        image = wx.Image(os.path.join(inv_paths.ICON_DIR, "object_invisible.png"))
        bitmap = wx.Bitmap(image.Scale(16, 16))
        bitmap.SetWidth(16)
        bitmap.SetHeight(16)
        self.imagelist.Add(bitmap)

        image = wx.Image(os.path.join(inv_paths.ICON_DIR, "object_visible.png"))
        bitmap = wx.Bitmap(image.Scale(16, 16))
        bitmap.SetWidth(16)
        bitmap.SetHeight(16)
        self.imagelist.Add(bitmap)

        self.SetImageList(self.imagelist, wx.IMAGE_LIST_SMALL)

        self.image_gray = Image.open(os.path.join(inv_paths.ICON_DIR, "object_colour.png"))

    def OnBeginLabelEdit(self, evt):
        if evt.GetColumn() == 1:
            evt.Skip()
        else:
            evt.Veto()

    def OnEditLabel(self, evt):
        if not evt.IsEditCancelled():
            index = evt.GetIndex()
            self.SetItem(index, 2, evt.GetLabel())
            Publisher.sendMessage("Change surface name", index=evt.GetIndex(), name=evt.GetLabel())
        evt.Skip()

    def OnCheckItem(self, index, flag):
        global_idx = -1
        for g_id, l_id in self.surface_list_index.items():
            if l_id == index:
                global_idx = g_id
                break

        if global_idx == -1:
            return

        Publisher.sendMessage("Show surface", index=global_idx, visibility=flag)
        Publisher.sendMessage("Update surface visibility button")

    def InsertSurfaceItem(self, surface):
        index = surface.index
        name = surface.name
        colour = surface.colour
        volume = f"{surface.volume:.3f}"
        area = f"{surface.area:.3f}"
        transparency = f"{int(100 * surface.transparency)}%"

        if index not in self.surface_list_index:
            image = self.CreateColourBitmap(colour)
            image_index = self.imagelist.Add(image)

            local_position = self.GetItemCount()
            self.surface_list_index[index] = local_position

            self.InsertNewItem(
                local_position, name, volume, area, transparency, colour, image_index
            )
        else:
            local_position = self.surface_list_index[index]
            self.UpdateItemInfo(local_position, name, volume, area, transparency, colour)
        self.SetItemImage(local_position, int(surface.is_shown))

    def InsertNewItem(
        self,
        index=0,
        label="Surface 1",
        volume="0 mm3",
        area="0 mm2",
        transparency="0%%",
        colour=None,
        image_index=0,
    ):
        self.InsertItem(index, "")
        self.SetItemImage(index, 1)
        self.SetItem(index, 1, "", imageId=image_index)
        self.SetItem(index, 2, label)
        self.SetItem(index, 3, volume)
        self.SetItem(index, 4, area)
        self.SetItem(index, 5, transparency)
        self.SetItemImage(index, 1)

    def UpdateItemInfo(
        self,
        index=0,
        label="Surface 1",
        volume="0 mm3",
        area="0 mm2",
        transparency="0%%",
        colour=None,
    ):
        self.SetItem(index, 2, label)
        self.SetItem(index, 3, volume)
        self.SetItem(index, 4, area)
        self.SetItem(index, 5, transparency)
        self.SetItemImage(index, 1)

    def EditSurfaceTransparency(self, surface_index, transparency):
        if surface_index in self.surface_list_index:
            local_pos = self.surface_list_index[surface_index]
            self.SetItem(local_pos, 5, f"{int(transparency * 100)}%")

    def EditSurfaceColour(self, surface_index, colour):
        if surface_index in self.surface_list_index:
            local_pos = self.surface_list_index[surface_index]
            image = self.CreateColourBitmap(colour)
            item = self.GetItem(local_pos, 1)
            image_index = item.GetImage()
            if image_index != -1:
                self.imagelist.Replace(image_index, image)
                self.RefreshItem(local_pos)

    def GetItemImage(self, idx):
        """
        Return the image index (0 = hidden, 1 = visible) for the given row.
        Defaults to 0 if not set.
        """
        return self.item_images.get(idx, 0)

    def SetItemImage(self, idx, img_idx):
        """
        Set the image index for a row and store it internally.
        """
        # Call parent method (actual UI update)
        super().SetItemImage(idx, img_idx)
        # Store the state (0 or 1)
        self.item_images[idx] = img_idx


# -------------------------------------------------
# -------------------------------------------------


class EEGElectrodePage(wx.Panel):
    """Data notebook page that presents the registered EEG electrodes."""

    def __init__(self, parent, eeg_electrodes, navigation_on=False):
        super().__init__(parent)
        self.eeg_electrodes = eeg_electrodes

        self.listctrl = EEGElectrodeListCtrl(
            self,
            eeg_electrodes,
            navigation_on=navigation_on,
        )
        self.buttonctrl = EEGElectrodeButtonControlPanel(self, eeg_electrodes, self.listctrl)

        sizer = wx.BoxSizer(wx.VERTICAL)
        sizer.Add(self.listctrl, 1, wx.EXPAND | wx.ALL, 2)
        sizer.Add(self.buttonctrl, 0, wx.EXPAND | wx.TOP, 2)
        self.SetSizer(sizer)
        self.RefreshElectrodes()

    def RefreshElectrodes(self):
        self.listctrl.RefreshElectrodes()
        self.buttonctrl.UpdateButtons()

    def SetNavigationStatus(self, navigation_on):
        self.listctrl.SetNavigationStatus(navigation_on)


class EEGElectrodeButtonControlPanel(wx.Panel):
    """Labelling, export and visibility controls for EEG electrodes."""

    def __init__(self, parent, eeg_electrodes, listctrl):
        super().__init__(parent, pos=wx.Point(0, 50), size=wx.Size(256, 22))
        self.eeg_electrodes = eeg_electrodes
        self.listctrl = listctrl

        self.visible_bitmap = self._LoadBitmap("object_visible.png")
        self.invisible_bitmap = self._LoadBitmap("object_invisible.png")
        remove_bitmap = wx.Bitmap(
            os.path.join(inv_paths.ICON_DIR, "data_remove.png"), wx.BITMAP_TYPE_PNG
        )

        button_style = pbtn.PB_STYLE_SQUARE | pbtn.PB_STYLE_DEFAULT
        self.remove_button = pbtn.PlateButton(
            self, wx.ID_ANY, "", remove_bitmap, style=button_style, size=wx.Size(24, 20)
        )
        self.remove_button.SetToolTip(_("Delete selected EEG electrodes"))

        export_bitmap = wx.Bitmap(
            os.path.join(inv_paths.ICON_DIR, "surface_export_original_min.png"),
            wx.BITMAP_TYPE_PNG,
        )

        self.export_button = pbtn.PlateButton(
            self,
            wx.ID_ANY,
            "",
            export_bitmap,
            style=button_style,
            size=wx.Size(24, 20),
        )

        self.export_button.SetToolTip(_("Export EEG montage"))

        import_bitmap = wx.Bitmap(
            os.path.join(inv_paths.ICON_DIR, "surface_import_original_min.png"),
            wx.BITMAP_TYPE_PNG,
        )

        self.import_button = pbtn.PlateButton(
            self, wx.ID_ANY, "", import_bitmap, style=button_style, size=wx.Size(24, 20)
        )
        self.import_button.SetToolTip(_("Import EEG montage"))
        auto_label_bitmap = wx.Bitmap(
            wx.Image(str(inv_paths.ICON_DIR / "wand_sparkles.png")).Scale(
                18, 18, wx.IMAGE_QUALITY_HIGH
            )
        )
        self.auto_label_button = pbtn.PlateButton(
            self,
            wx.ID_ANY,
            "",
            auto_label_bitmap,
            size=wx.Size(24, 20),
            style=button_style,
        )
        self.auto_label_button.SetToolTip(_("Assign EEG labels using a montage template"))

        labels_bitmap = self._LoadBitmap("text_original.png")
        self.labels_button = pbtn.PlateButton(
            self,
            wx.ID_ANY,
            "",
            labels_bitmap,
            size=wx.Size(24, 20),
            style=button_style | pbtn.PB_STYLE_TOGGLE,
        )
        self.visibility_button = wx.BitmapButton(self, size=wx.Size(24, 20))

        sizer = wx.BoxSizer(wx.HORIZONTAL)
        sizer.Add(self.remove_button, 0, wx.GROW | wx.EXPAND | wx.LEFT)
        sizer.Add(self.import_button, 0, wx.GROW | wx.EXPAND | wx.LEFT, 2)
        sizer.Add(self.export_button, 0, wx.GROW | wx.EXPAND | wx.LEFT, 2)
        sizer.Add(self.auto_label_button, 0, wx.GROW | wx.EXPAND | wx.LEFT, 2)
        sizer.AddStretchSpacer()
        sizer.Add(self.labels_button, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 2)
        sizer.Add(self.visibility_button, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 2)
        self.SetSizer(sizer)
        self.Fit()

        self.remove_button.Bind(wx.EVT_BUTTON, self.OnDeleteSelected)
        self.import_button.Bind(wx.EVT_BUTTON, self.OnImport)
        self.export_button.Bind(wx.EVT_BUTTON, self.OnExport)
        self.auto_label_button.Bind(wx.EVT_BUTTON, self.OnAutoLabel)
        self.labels_button.Bind(wx.EVT_TOGGLEBUTTON, self.OnToggleLabels)
        self.visibility_button.Bind(wx.EVT_BUTTON, self.OnToggleVisibility)
        self.listctrl.Bind(wx.EVT_LIST_ITEM_SELECTED, self.OnSelectionChanged)
        self.listctrl.Bind(wx.EVT_LIST_ITEM_DESELECTED, self.OnSelectionChanged)

    def UpdateButtons(self):
        self.remove_button.Enable(self.listctrl.GetFirstSelected() != wx.NOT_FOUND)
        self.export_button.Enable(bool(self.eeg_electrodes.electrodes))
        self.auto_label_button.Enable(len(self.eeg_electrodes.electrodes) >= 3)
        # PlateButton has no public setter for its toggle value.
        self.labels_button._pressed = self.eeg_electrodes.labels_visible
        self.labels_button._SetState(
            pbtn.PLATE_PRESSED if self.eeg_electrodes.labels_visible else pbtn.PLATE_NORMAL
        )
        self._UpdateLabelsButtonTooltip()
        self.UpdateVisibilityButton()

    @staticmethod
    def _LoadBitmap(icon_name):
        image = wx.Image(os.path.join(inv_paths.ICON_DIR, icon_name))
        return wx.Bitmap(image.Scale(16, 16))

    def UpdateVisibilityButton(self):
        electrodes = self.eeg_electrodes.electrodes
        has_visible_electrodes = any(electrode.visible for electrode in electrodes)
        self.visibility_button.SetBitmap(
            self.visible_bitmap if has_visible_electrodes else self.invisible_bitmap
        )
        tooltip = (
            _("Hide all EEG electrodes") if has_visible_electrodes else _("Show all EEG electrodes")
        )
        self.visibility_button.SetToolTip(tooltip)
        self.visibility_button.Enable(bool(electrodes))

    def OnToggleVisibility(self, _evt):
        if any(electrode.visible for electrode in self.eeg_electrodes.electrodes):
            self.eeg_electrodes.set_all_visible(False)
        else:
            self.eeg_electrodes.set_all_visible(True)

    def OnToggleLabels(self, _evt):
        self.eeg_electrodes.set_labels_visible(not self.eeg_electrodes.labels_visible)
        self.UpdateButtons()

    def _UpdateLabelsButtonTooltip(self):
        tooltip = (
            _("Hide EEG electrode labels")
            if self.eeg_electrodes.labels_visible
            else _("Show EEG electrode labels")
        )
        self.labels_button.SetToolTip(tooltip)

    def OnSelectionChanged(self, evt):
        self.UpdateButtons()
        evt.Skip()

    def OnDeleteSelected(self, _evt):
        electrodes = self.listctrl.GetSelectedElectrodes()
        if not electrodes:
            return

        message = (
            _("Delete selected EEG electrode?")
            if len(electrodes) == 1
            else _("Delete the selected EEG electrodes ({count})?").format(count=len(electrodes))
        )
        result = dlg.ShowConfirmationDialog(msg=message)
        if result == wx.ID_OK:
            self.eeg_electrodes.remove_many(electrode.electrode_uuid for electrode in electrodes)

    def OnAutoLabel(self, _evt):
        try:
            templates = EEGMontage.get_templates()
            names = sorted(templates, key=lambda name: len(templates[name]["electrodes"]))
            choices = [
                _("{name} ({count} electrodes)").format(
                    name=name, count=len(templates[name]["electrodes"])
                )
                for name in names
            ]
            choice = wx.SingleChoiceDialog(
                self, _("Select the EEG montage template:"), _("Auto label EEG electrodes"), choices
            )
            try:
                if choice.ShowModal() != wx.ID_OK:
                    return
                name = names[choice.GetSelection()]
            finally:
                choice.Destroy()
            electrodes = self.eeg_electrodes.electrodes
            with wx.BusyCursor():
                labels, distances = EEGMontage.match_template(
                    templates[name],
                    [electrode.position for electrode in electrodes],
                    Project().image_fiducials,
                )
            self.eeg_electrodes.apply_labels(
                {electrode.electrode_uuid: label for electrode, label in zip(electrodes, labels)},
                {
                    electrode.electrode_uuid: float(distance)
                    for electrode, distance in zip(electrodes, distances)
                },
                montage_name=name,
            )
        except (OSError, ValueError, KeyError, TypeError) as error:
            wx.MessageBox(str(error), _("EEG auto labelling error"), wx.OK | wx.ICON_ERROR)

    def OnImport(self, _evt):
        session = ses.Session()
        dialog = wx.FileDialog(
            self,
            message=_("Open an EEG montage"),
            defaultDir=session.GetConfig("last_directory_eeg_montage", ""),
            wildcard=_("EEG montages (*.tsv, *.hpts, *.sfp, *.elc, *.fif)")
            + "|*.tsv;*.hpts;*.sfp;*.elc;*.fif",
            style=wx.FD_OPEN | wx.FD_FILE_MUST_EXIST,
        )
        try:
            if dialog.ShowModal() != wx.ID_OK:
                return
            filename = dialog.GetPath()
        finally:
            dialog.Destroy()
        try:
            import_options = {}
            if (
                not EEGMontage.get_registration_path(filename).is_file()
                and pathlib.Path(filename).suffix.lower() != ".fif"
            ):
                import_options = dlg.ShowEEGMontageImportDialog(self)
                if import_options is None:
                    return
            with wx.BusyCursor():
                electrodes = EEGMontage.read_montage(filename, **import_options)
            if self.eeg_electrodes.electrodes:
                message = _(
                    "Replace the current EEG electrodes with the imported montage (%d electrodes)?"
                ) % len(electrodes)
                if dlg.ShowConfirmationDialog(msg=message) != wx.ID_OK:
                    return
            project_to_scalp = False
            if self.eeg_electrodes.prepare_scalp_surface(create=False):
                choice = wx.MessageBox(
                    _(
                        "Project the imported EEG electrodes onto the existing smoothed scalp surface? "
                        "Electrode orientations will follow the scalp normals in either case."
                    ),
                    _("Project EEG electrodes"),
                    wx.YES_NO | wx.CANCEL | wx.NO_DEFAULT | wx.ICON_QUESTION,
                    parent=self,
                )
                if choice == wx.CANCEL:
                    return
                project_to_scalp = choice == wx.YES
            with wx.BusyCursor():
                self.eeg_electrodes.replace_electrodes(
                    electrodes, project_to_scalp=project_to_scalp
                )
            session.SetConfig("last_directory_eeg_montage", os.path.dirname(filename))
        except (OSError, ValueError, RuntimeError) as error:
            wx.MessageBox(str(error), _("EEG import error"), wx.OK | wx.ICON_ERROR)

    def OnExport(self, _evt):
        session = ses.Session()
        export_selection = dlg.ShowEEGMontageExportDialog(
            self,
            default_directory=session.GetConfig("last_directory_eeg_montage", ""),
        )
        if export_selection is None:
            return

        output_path, export_format = export_selection
        output_directory, filename = os.path.split(output_path)
        try:
            existing_paths = [
                path
                for path in EEGMontage.get_export_paths(
                    output_directory,
                    export_format,
                    filename,
                )
                if path.exists()
            ]
            if existing_paths:
                result = dlg.ShowConfirmationDialog(
                    msg=_("The montage export files already exist. Overwrite them?")
                )
                if result != wx.ID_OK:
                    return

            EEGMontage.export_montage(
                self.eeg_electrodes.electrodes, output_directory, export_format, filename
            )
            session.SetConfig("last_directory_eeg_montage", output_directory)
            wx.MessageBox(
                _("EEG montage exported successfully."),
                _("Success"),
                wx.OK | wx.ICON_INFORMATION,
            )
        except (OSError, ValueError) as error:
            wx.MessageBox(str(error), _("Export error"), wx.OK | wx.ICON_ERROR)


class EEGElectrodeListCtrl(wx.ListCtrl):
    """EEG electrodes with visibility controls and template matching results."""

    def __init__(self, parent, eeg_electrodes, navigation_on=False):
        super().__init__(parent, style=wx.LC_REPORT | wx.BORDER_SUNKEN)
        self.eeg_electrodes = eeg_electrodes
        self.electrode_uuids = []
        self.navigation_on = bool(navigation_on)
        self.highlighted_electrode_uuid = None
        self._refreshing = False

        self.InsertColumn(0, "", wx.LIST_FORMAT_CENTER, width=25)
        self.InsertColumn(1, _("ID"), width=40)
        self.InsertColumn(2, _("Matched Name"), width=100)
        self.InsertColumn(3, _("Distance (mm)"), width=100)
        self.InsertColumn(4, _("Confidence"), width=100)
        self.SetToolTip(_("Confidence is based on distance to the fitted montage template."))

        self.visibility_images = wx.ImageList(16, 16)
        for icon_name in ("object_invisible.png", "object_visible.png"):
            image = wx.Image(os.path.join(inv_paths.ICON_DIR, icon_name))
            self.visibility_images.Add(wx.Bitmap(image.Scale(16, 16)))
        self.SetImageList(self.visibility_images, wx.IMAGE_LIST_SMALL)
        self.Bind(wx.EVT_LEFT_DOWN, self.OnLeftDown)
        self.Bind(wx.EVT_KEY_DOWN, self.OnKeyDown)
        self.Bind(wx.EVT_LIST_ITEM_SELECTED, self.OnItemSelected)
        self.Bind(wx.EVT_LIST_ITEM_DESELECTED, self.OnItemDeselected)

        self.Bind(wx.EVT_LIST_ITEM_RIGHT_CLICK, self.OnItemRightClick)
        self.Bind(wx.EVT_CONTEXT_MENU, self.OnContextMenu)

    def OnLeftDown(self, evt):
        row, _flags = self.HitTest(evt.GetPosition())
        if row != wx.NOT_FOUND and evt.GetPosition()[0] <= self.GetColumnWidth(0):
            electrode = self._GetElectrode(row)
            if electrode is not None:
                self.eeg_electrodes.set_visible(electrode.electrode_uuid, not electrode.visible)
            return
        evt.Skip()

    def OnItemRightClick(self, evt):
        self._ShowContextMenu(evt.GetIndex())

    def OnContextMenu(self, evt):
        if evt.GetPosition() == wx.DefaultPosition:
            self._ShowContextMenu(self.GetFocusedItem())

    def _ShowContextMenu(self, row):
        electrode = self._GetElectrode(row)
        if electrode is None:
            return
        self.SelectElectrode(electrode.electrode_uuid)
        menu = wx.Menu()
        item = menu.Append(wx.ID_ANY, _("Change label..."))
        menu.Bind(wx.EVT_MENU, lambda event: self.OnChangeLabel(electrode.electrode_uuid), item)
        try:
            self.PopupMenu(menu)
        finally:
            menu.Destroy()

    def OnChangeLabel(self, electrode_uuid):
        electrode = self.eeg_electrodes.get(electrode_uuid)
        if electrode is None:
            return
        try:
            template = EEGMontage.get_templates().get(electrode.montage_name)
            if template is None:
                raise ValueError(_("Run auto labelling to select an EEG montage first."))
            labels = list(template["electrodes"])
            dialog = wx.SingleChoiceDialog(
                self,
                _("Select a label from montage %s:") % electrode.montage_name,
                _("Change label"),
                labels,
            )
            try:
                if electrode.label in labels:
                    dialog.SetSelection(labels.index(electrode.label))
                if dialog.ShowModal() != wx.ID_OK:
                    return
                label = dialog.GetStringSelection()
            finally:
                dialog.Destroy()
            self.eeg_electrodes.rename(electrode_uuid, label)
        except (OSError, ValueError, KeyError, TypeError) as error:
            wx.MessageBox(str(error), _("EEG label error"), wx.OK | wx.ICON_ERROR)

    def RefreshElectrodes(self):
        selected_uuids = {electrode.electrode_uuid for electrode in self.GetSelectedElectrodes()}
        focused_row = self.GetFocusedItem()
        focused_uuid = (
            self.electrode_uuids[focused_row]
            if 0 <= focused_row < len(self.electrode_uuids)
            else None
        )
        self._refreshing = True
        self.Freeze()
        try:
            self.DeleteAllItems()
            self.electrode_uuids = []

            for index, electrode in enumerate(self.eeg_electrodes.electrodes, 1):
                self.electrode_uuids.append(electrode.electrode_uuid)
                row = self.InsertItem(self.GetItemCount(), "", int(electrode.visible))
                self.SetItem(row, 1, str(index))
                self.SetItem(row, 2, electrode.label)
                distance = electrode.distance_mm
                confidence, colour = "—", wx.Colour(100, 100, 100)
                if distance is not None:
                    if distance < 5.0:
                        confidence, colour = _("High"), wx.Colour(0, 120, 0)
                    elif distance < 10.0:
                        confidence, colour = _("Medium"), wx.Colour(140, 100, 0)
                    else:
                        confidence, colour = _("Low"), wx.Colour(180, 0, 0)
                self.SetItem(row, 3, f"{distance:.2f}" if distance is not None else "—")
                self.SetItem(row, 4, confidence)
                self.SetItemTextColour(row, colour)
                if electrode.electrode_uuid in selected_uuids:
                    self.Select(row)
                if electrode.electrode_uuid == focused_uuid:
                    self.Focus(row)
        finally:
            self._refreshing = False
            self.Thaw()
        if self.highlighted_electrode_uuid not in self.electrode_uuids:
            self._ClearHighlight()

    def OnKeyDown(self, evt):
        if evt.CmdDown() and evt.GetKeyCode() == ord("A"):
            self.SetItemState(-1, wx.LIST_STATE_SELECTED, wx.LIST_STATE_SELECTED)
            return
        evt.Skip()

    def _GetElectrode(self, row):
        if not 0 <= row < len(self.electrode_uuids):
            return None
        return self.eeg_electrodes.get(self.electrode_uuids[row])

    def GetSelectedElectrodes(self):
        electrodes = []
        row = self.GetFirstSelected()
        while row != wx.NOT_FOUND:
            electrode = self._GetElectrode(row)
            if electrode is not None:
                electrodes.append(electrode)
            row = self.GetNextSelected(row)
        return electrodes

    def SelectElectrode(self, electrode_uuid):
        if electrode_uuid not in self.electrode_uuids:
            return
        row = self.electrode_uuids.index(electrode_uuid)
        self.SetItemState(-1, 0, wx.LIST_STATE_SELECTED)
        self.Focus(row)
        self.Select(row)
        self.EnsureVisible(row)

    def SetNavigationStatus(self, navigation_on):
        self.navigation_on = bool(navigation_on)
        if self.navigation_on:
            self._ClearHighlight()

    def OnItemSelected(self, evt):
        if not self._refreshing and not self.navigation_on:
            electrode = self._GetElectrode(evt.GetIndex())
            if electrode is not None:
                Publisher.sendMessage(
                    "Highlight EEG electrode", electrode_uuid=electrode.electrode_uuid
                )
                self.highlighted_electrode_uuid = electrode.electrode_uuid
        evt.Skip()

    def OnItemDeselected(self, evt):
        if self._refreshing:
            evt.Skip()
            return
        electrode = self._GetElectrode(evt.GetIndex())
        if electrode is not None and electrode.electrode_uuid == self.highlighted_electrode_uuid:
            self._ClearHighlight()
        evt.Skip()

    def _ClearHighlight(self):
        if self.highlighted_electrode_uuid is None:
            return
        Publisher.sendMessage("Unhighlight EEG electrode")
        self.highlighted_electrode_uuid = None


class MeasuresListCtrlPanel(InvListCtrl):
    def __init__(
        self,
        parent,
        ID=-1,
        pos=wx.DefaultPosition,
        size=wx.DefaultSize,
        style=wx.LC_REPORT | wx.LC_EDIT_LABELS | wx.BORDER_SUNKEN,
    ):
        super().__init__(parent, ID, pos, size, style=style)
        self._click_check = False
        self._last_edit_index = None
        self._last_edit_time = 0
        self.__init_columns()
        self.__init_image_list()
        self.__init_evt()
        self.__bind_events_wx()
        self._list_index = {}
        self._bmp_idx_to_name = {}
        self.dict_visibility = {}

    def SetItemImage(self, item, image, info=0):
        if image != -1:
            self.dict_visibility[item] = image

        # Always show the visibility icon, regardless of selection state
        super().SetItemImage(item, image, info)

    def OnClickItem(self, evt):
        self._click_check = False
        pos_x = evt.GetPosition()[0]
        item_idx, flag = self.HitTest(evt.GetPosition())
        if item_idx > -1:
            column_clicked = self.get_column_clicked(evt.GetPosition())
            if column_clicked == 0:
                self._click_check = True
                current_vis = self.dict_visibility.get(item_idx, 1)
                flag = not bool(current_vis)
                self.SetItemImage(item_idx, int(flag))
                self.OnCheckItem(item_idx, flag)
                return
            elif column_clicked == 1:
                # Clicking anywhere in the Name column (including color icon) opens rename dialog
                self.ShowRenameDialog(item_idx)
            elif column_clicked == 4:
                # Check if this is an annotation (column 3 contains the type)
                item_type = self.GetItemText(item_idx, 3)
                if "Annotation" in item_type:
                    # Deselect any old selections
                    for i in self.GetSelected():
                        self.Select(i, False)

                    # Select the row first so the user knows which annotation is being edited
                    self.Select(item_idx)
                    self.Focus(item_idx)
                    # For annotations, clicking Value column opens edit dialog
                    Publisher.sendMessage("Edit measurement", index=item_idx)
                else:
                    # For non-annotations, clicking Value column rotates/highlights
                    Publisher.sendMessage("Show measurement position", index=item_idx)
            elif column_clicked in (2, 3):
                # Clicking Location or Type column rotates/highlights
                Publisher.sendMessage("Show measurement position", index=item_idx)
        evt.Skip()

    def OnDblClickItem(self, evt):
        import time

        item_idx, flag = self.HitTest(evt.GetPosition())
        if item_idx > -1:
            column_clicked = self.get_column_clicked(evt.GetPosition())
            # Only display position for Location, Type, and Value columns (2, 3, 4)
            # Name column (1) and visibility column (0) don't trigger position display
            if column_clicked in (2, 3, 4):
                current_time = time.time()
                # Prevent duplicate calls within 500ms for the same item
                if self._last_edit_index != item_idx or current_time - self._last_edit_time > 0.5:
                    self._last_edit_index = item_idx
                    self._last_edit_time = current_time
                    Publisher.sendMessage("Show measurement position", index=item_idx)
        # Don't call evt.Skip() to prevent the event from propagating to OnItemActivated

    def __init_evt(self):
        Publisher.subscribe(self.AddItem_, "Update measurement info in GUI")
        Publisher.subscribe(self.EditItemColour, "Set measurement colour")
        Publisher.subscribe(self.OnCloseProject, "Close project data")
        Publisher.subscribe(self.OnShowSingle, "Show single measurement")
        Publisher.subscribe(self.OnShowMultiple, "Show multiple measurements")
        Publisher.subscribe(self.OnLoadData, "Load measurement dict")
        Publisher.subscribe(self.OnRemoveGUIMeasure, "Remove GUI measurement")

    def __bind_events_wx(self):
        self.Bind(wx.EVT_LIST_END_LABEL_EDIT, self.OnEditLabel)
        self.Bind(wx.EVT_LIST_ITEM_SELECTED, self.OnItemSelected_)
        self.Bind(wx.EVT_LIST_ITEM_DESELECTED, self.OnItemDeselected_)
        self.Bind(wx.EVT_LEFT_DCLICK, self.OnDblClickItem)
        self.Bind(wx.EVT_KEY_UP, self.OnKeyEvent)
        self.Bind(wx.EVT_LIST_ITEM_ACTIVATED, self.OnItemActivated)

    def OnItemActivated(self, evt):
        import time

        # Kept for redundancy on some platforms
        # This event is triggered by double-click on some platforms
        # We handle it the same way as OnDblClickItem
        item_idx = evt.GetIndex()
        current_time = time.time()
        # Prevent duplicate calls within 500ms for the same item
        if self._last_edit_index != item_idx or current_time - self._last_edit_time > 0.5:
            self._last_edit_index = item_idx
            self._last_edit_time = current_time
            # Display position in slices/3D
            Publisher.sendMessage("Show measurement position", index=item_idx)

    def OnKeyEvent(self, event):
        keycode = event.GetKeyCode()
        # Delete key
        if (sys.platform == "darwin") and (keycode == wx.WXK_BACK):
            self.RemoveMeasurements()
        elif keycode == wx.WXK_DELETE:
            self.RemoveMeasurements()

    def OnRemoveGUIMeasure(self, measure_index):
        if measure_index in self._list_index:
            self.DeleteItem(measure_index)

            old_dict = self._list_index
            new_dict = {}
            new_vis = {}
            j = 0
            for i in old_dict:
                if i != measure_index:
                    new_dict[j] = old_dict[i]
                    if i in self.dict_visibility:
                        new_vis[j] = self.dict_visibility[i]
                    j += 1
            self._list_index = new_dict
            self.dict_visibility = new_vis

    def RemoveMeasurements(self):
        """
        Remove items selected.
        """
        # it is necessary to update internal dictionary
        # that maps bitmap given item index
        selected_items = self.GetSelected()
        selected_items.sort(reverse=True)

        old_dict = self._list_index
        if selected_items:
            for index in selected_items:
                new_dict = {}
                new_vis = {}
                self.DeleteItem(index)
                for i in old_dict:
                    if i < index:
                        new_dict[i] = old_dict[i]
                        if i in self.dict_visibility:
                            new_vis[i] = self.dict_visibility[i]
                    if i > index:
                        new_dict[i - 1] = old_dict[i]
                        if i in self.dict_visibility:
                            new_vis[i - 1] = self.dict_visibility[i]
                old_dict = new_dict
                self.dict_visibility = new_vis
            self._list_index = new_dict
            Publisher.sendMessage("Remove measurements", indexes=selected_items)
        else:
            dlg.MeasureSelectionRequiredForRemoval()

    def OnCloseProject(self):
        self.DeleteAllItems()
        self._list_index = {}
        self._bmp_idx_to_name = {}
        self.dict_visibility = {}

    def OnItemSelected_(self, evt):
        # Note: DON'T rename to OnItemSelected!!!
        # Otherwise the parent's method will be overwritten and other
        # things will stop working, e.g.: OnCheckItem
        evt.Skip()

    def OnItemDeselected_(self, evt):
        evt.Skip()

    def GetSelected(self):
        """
        Return all items selected (highlighted).
        """
        selected = []
        for index in self._list_index:
            if self.IsSelected(index):
                selected.append(index)
        # it is important to revert items order, so
        # listctrl update is ok
        selected.sort(reverse=True)

        return selected

    def __init_columns(self):
        self.InsertColumn(0, "", wx.LIST_FORMAT_CENTER)
        self.InsertColumn(1, _("Name"))
        self.InsertColumn(2, _("Location"))
        self.InsertColumn(3, _("Type"))
        self.InsertColumn(4, _("Value"))

        self.SetColumnWidth(0, 25)
        self.SetColumnWidth(1, 90)
        self.SetColumnWidth(2, 50)
        self.SetColumnWidth(3, 75)
        self.SetColumnWidth(4, 90)

    def __init_image_list(self):
        self.imagelist = wx.ImageList(16, 16)

        image = wx.Image(os.path.join(inv_paths.ICON_DIR, "object_invisible.png"))
        bitmap = wx.Bitmap(image.Scale(16, 16))
        bitmap.SetWidth(16)
        bitmap.SetHeight(16)
        self.imagelist.Add(bitmap)

        image = wx.Image(os.path.join(inv_paths.ICON_DIR, "object_visible.png"))
        bitmap = wx.Bitmap(image.Scale(16, 16))
        bitmap.SetWidth(16)
        bitmap.SetHeight(16)
        self.imagelist.Add(bitmap)

        self.SetImageList(self.imagelist, wx.IMAGE_LIST_SMALL)

        self.image_gray = Image.open(os.path.join(inv_paths.ICON_DIR, "object_colour.png"))

    def OnBeginLabelEdit(self, evt):
        if evt.GetColumn() == 1:
            evt.Skip()
        else:
            evt.Veto()

    def OnEditLabel(self, evt):
        if not evt.IsEditCancelled():
            index = evt.GetIndex()
            self.SetItem(index, 1, evt.GetLabel())
            Publisher.sendMessage(
                "Change measurement name", index=evt.GetIndex(), name=evt.GetLabel()
            )
        evt.Skip()

    def ShowRenameDialog(self, item_idx):
        """Show a dialog to rename the measurement/annotation."""
        import wx

        # Get current name
        current_name = self.GetItemText(item_idx, 1)

        # Get type to determine dialog title (column 3 contains the type)
        item_type = self.GetItemText(item_idx, 3)

        # Set appropriate dialog title based on type
        if "Annotation" in item_type:
            dialog_title = _("Rename Annotation")
        else:
            dialog_title = _("Rename Measurement")

        # Deselect any old selections
        for i in self.GetSelected():
            self.Select(i, False)

        # Select the row first so the user can orient themselves before the dialog opens
        self.Select(item_idx)
        self.Focus(item_idx)

        # Show rename dialog
        dlg = wx.TextEntryDialog(self, _("Enter new name:"), dialog_title, value=current_name)

        if dlg.ShowModal() == wx.ID_OK:
            new_name = dlg.GetValue()
            if new_name and new_name != current_name:
                # Update the list
                self.SetItem(item_idx, 1, new_name)
                # Send message to update backend
                Publisher.sendMessage("Change measurement name", index=item_idx, name=new_name)

        dlg.Destroy()

    def OnCheckItem(self, index, flag):
        Publisher.sendMessage("Show measurement", index=index, visibility=flag)

    def OnShowSingle(self, index, visibility):
        for key in self._list_index.keys():
            if key != index:
                self.SetItemImage(key, not visibility)
                Publisher.sendMessage("Show measurement", index=key, visibility=not visibility)
        self.SetItemImage(index, visibility)
        Publisher.sendMessage("Show measurement", index=index, visibility=visibility)

    def OnShowMultiple(self, index_list, visibility):
        for key in self._list_index.keys():
            if key not in index_list:
                self.SetItemImage(key, not visibility)
                Publisher.sendMessage("Show measurement", index=key, visibility=not visibility)
        for index in index_list:
            self.SetItemImage(index, visibility)
            Publisher.sendMessage("Show measurement", index=index, visibility=visibility)

    def OnLoadData(self, measurement_dict, spacing=(1.0, 1.0, 1.0)):
        for i in sorted(measurement_dict):
            m = measurement_dict[i]
            image = self.CreateColourBitmap(m.colour)
            image_index = self.imagelist.Add(image)

            # index_list = self._list_index.keys()
            self._list_index[m.index] = image_index

            colour = [255 * c for c in m.colour]
            type = TYPE[m.type]
            location = LOCATION[m.location]
            if m.type == const.LINEAR:
                value = f"{m.value:.2f} mm"
            elif m.type == const.ANGULAR:
                value = f"{m.value:.2f}°"
            elif m.type == const.ANNOTATION:
                value = m.value
            else:
                value = f"{m.value:.3f}"
            self.InsertNewItem(m.index, m.name, colour, location, type, value)

            if not m.visible:
                self.SetItemImage(i, False)

    def AddItem_(self, index, name, colour, location, type_, value):
        if index not in self._list_index:
            image = self.CreateColourBitmap(colour)
            image_index = self.imagelist.Add(image)

            index_list = self._list_index.keys()
            self._list_index[index] = image_index

            if (index in index_list) and index_list:
                try:
                    self.UpdateItemInfo(index, name, colour, location, type_, value)
                except wx.wxAssertionError:
                    self.InsertNewItem(index, name, colour, location, type_, value)
            else:
                self.InsertNewItem(index, name, colour, location, type_, value)
        else:
            try:
                self.UpdateItemInfo(index, name, colour, location, type_, value)
            except wx.wxAssertionError:
                self.InsertNewItem(index, name, colour, location, type_, value)

    def InsertNewItem(
        self,
        index=0,
        label="Measurement 1",
        colour=None,
        location="SURFACE",
        type_="LINEAR",
        value="0 mm",
    ):
        self.InsertItem(index, "")
        self.SetItem(index, 1, label, imageId=self._list_index[index])
        self.SetItem(index, 2, location)
        self.SetItem(index, 3, type_)
        self.SetItem(index, 4, value)
        self.SetItemImage(index, 1)

        # Deselect any old selections
        for i in self.GetSelected():
            self.Select(i, False)

        # Select the newly added item automatically
        self.Select(index, True)

        self.Refresh()

    def UpdateItemInfo(
        self,
        index=0,
        label="Measurement 1",
        colour=None,
        location="SURFACE",
        type_="LINEAR",
        value="0 mm",
    ):
        self.SetItem(index, 1, label, imageId=self._list_index[index])
        self.SetItem(index, 2, location)
        self.SetItem(index, 3, type_)
        self.SetItem(index, 4, value)
        self.SetItemImage(index, 1)
        self.Refresh()

    def EditItemColour(self, measure_index, colour):
        """ """
        image = self.CreateColourBitmap(colour)
        image_index = self._list_index[measure_index]
        self.imagelist.Replace(image_index, image)
        self.Refresh()


# *******************************************************************
# *******************************************************************


class AnnotationsListCtrlPanel(wx.ListCtrl):
    # TODO: Remove edimixin, allow only visible and invisible
    def __init__(
        self,
        parent,
        ID=-1,
        pos=wx.DefaultPosition,
        size=wx.DefaultSize,
        style=wx.LC_REPORT | wx.LC_EDIT_LABELS | wx.BORDER_SUNKEN,
    ):
        wx.ListCtrl.__init__(self, parent, ID, pos, size, style=style)
        self._click_check = False
        self.__init_columns()
        self.__init_image_list()
        self.__init_evt()

        # just testing
        self.Populate()

    def __init_evt(self):
        self.Bind(wx.EVT_LIST_ITEM_ACTIVATED, self.OnItemActivated)

    def __init_columns(self):
        self.InsertColumn(0, "", wx.LIST_FORMAT_CENTER)
        self.InsertColumn(1, _("Name"))
        self.InsertColumn(2, _("Type"), wx.LIST_FORMAT_CENTER)
        self.InsertColumn(3, _("Value"))

        self.SetColumnWidth(0, 25)
        self.SetColumnWidth(1, 90)
        self.SetColumnWidth(2, 50)
        self.SetColumnWidth(3, 120)

    def __init_image_list(self):
        self.imagelist = wx.ImageList(16, 16)

        image = wx.Image(os.path.join(inv_paths.ICON_DIR, "object_visible.png"))
        bitmap = wx.Bitmap(image.Scale(16, 16))
        bitmap.SetWidth(16)
        bitmap.SetHeight(16)
        img_check = self.imagelist.Add(bitmap)  # noqa: F841

        image = wx.Image(os.path.join(inv_paths.ICON_DIR, "object_invisible.png"))
        bitmap = wx.Bitmap(image.Scale(16, 16))
        bitmap.SetWidth(16)
        bitmap.SetHeight(16)
        img_null = self.imagelist.Add(bitmap)  # noqa: F841

        image = wx.Image(os.path.join(inv_paths.ICON_DIR, "object_colour.png"))
        bitmap = wx.Bitmap(image.Scale(16, 16))
        bitmap.SetWidth(16)
        bitmap.SetHeight(16)
        self.img_colour = self.imagelist.Add(bitmap)

        self.SetImageList(self.imagelist, wx.IMAGE_LIST_SMALL)

    def OnItemActivated(self, evt):
        self.ToggleItem(evt.Index)

    def OnCheckItem(self, index, flag):
        # TODO: use pubsub to communicate to models
        if flag:
            print("checked, ", index)
        else:
            print("unchecked, ", index)

    def InsertNewItem(self, index=0, name="Axial 1", type_="2d", value="bla", colour=None):
        self.InsertItem(index, "")
        self.SetItem(index, 1, name, imageId=self.img_colour)
        self.SetItem(index, 2, type_)
        self.SetItem(index, 3, value)

    def Populate(self):
        dict = (
            (0, "Axial 1", "2D", "blalbalblabllablalbla"),
            (1, "Coronal 1", "2D", "hello here we are again"),
            (2, "Volume 1", "3D", "hey ho, lets go"),
        )
        for data in dict:
            self.InsertNewItem(data[0], data[1], data[2], data[3])


# ---------------------------------------------------------------------------
# Images Tab — lists original and filtered image versions
# ---------------------------------------------------------------------------


class ImageButtonControlPanel(wx.Panel):
    def __init__(self, parent):
        wx.Panel.__init__(self, parent, pos=wx.Point(0, 50), size=wx.Size(256, 22))
        self.parent = parent
        self.__init_gui()

    def __init_gui(self):
        import os

        import wx.lib.platebtn as pbtn

        from invesalius import inv_paths

        BMP_REMOVE = wx.Bitmap(
            os.path.join(inv_paths.ICON_DIR, "data_remove.png"), wx.BITMAP_TYPE_PNG
        )

        self.btn_remove = pbtn.PlateButton(
            self,
            wx.ID_ANY,
            "",
            BMP_REMOVE,
            style=pbtn.PB_STYLE_DEFAULT | pbtn.PB_STYLE_SQUARE,
        )
        self.btn_remove.SetToolTip(_("Remove Filtered Image"))

        sizer = wx.BoxSizer(wx.HORIZONTAL)
        sizer.Add(self.btn_remove, 0, wx.ALL | wx.EXPAND, 1)
        self.SetSizer(sizer)

        self.btn_remove.Bind(wx.EVT_BUTTON, self.OnRemove)

    def OnRemove(self, evt):
        from invesalius.pubsub import pub as Publisher

        Publisher.sendMessage("Remove image version")


class ImagePage(wx.Panel):
    """Notebook page that manages image versions (original + filtered).

    Mirrors the Masks tab pattern.  A new row is added each time a filter
    is applied.  Selecting a row swaps the active volume matrix so the
    viewers update immediately.  The first row ("Original") is always
    present and cannot be removed.
    """

    def __init__(self, parent):
        wx.Panel.__init__(self, parent)
        self._entries = []  # list of (label, numpy_array)
        self._init_gui()
        self._bind_events()

    # ------------------------------------------------------------------
    # GUI setup
    # ------------------------------------------------------------------

    def _init_gui(self):
        self.list_ctrl = ImagesListCtrl(self, size=wx.Size(256, 150))
        self.buttonctrl = ImageButtonControlPanel(self)
        self.list_ctrl.InsertColumn(0, "", wx.LIST_FORMAT_CENTER)
        self.list_ctrl.InsertColumn(1, _("Image"), width=175)
        self.list_ctrl.InsertColumn(2, _("Info"), width=80)
        self.list_ctrl.SetColumnWidth(0, 25)

        self._init_image_list()

        sizer = wx.BoxSizer(wx.VERTICAL)
        sizer.Add(self.list_ctrl, 1, wx.EXPAND)
        sizer.Add(self.buttonctrl, 0, wx.EXPAND | wx.TOP, 2)
        self.SetSizer(sizer)
        self.Fit()

    def _init_image_list(self):
        import os

        from invesalius import inv_paths

        self.imagelist = wx.ImageList(16, 16)
        image = wx.Image(os.path.join(inv_paths.ICON_DIR, "object_invisible.png"))
        bitmap = wx.Bitmap(image.Scale(16, 16))
        bitmap.SetWidth(16)
        bitmap.SetHeight(16)
        self.imagelist.Add(bitmap)

        image = wx.Image(os.path.join(inv_paths.ICON_DIR, "object_visible.png"))
        bitmap = wx.Bitmap(image.Scale(16, 16))
        bitmap.SetWidth(16)
        bitmap.SetHeight(16)
        self.imagelist.Add(bitmap)

        self.list_ctrl.SetImageList(self.imagelist, wx.IMAGE_LIST_SMALL)

    # ------------------------------------------------------------------
    # Events
    # ------------------------------------------------------------------

    def _bind_events(self):
        Publisher.subscribe(self._on_project_loaded, "Load slice to viewer")
        Publisher.subscribe(self._on_filter_done, "Image filter done")
        Publisher.subscribe(self._on_close, "Close project data")
        Publisher.subscribe(self._on_remove_image_version, "Remove image version")

        # New bindings for syncing with ImageFilterDialog
        Publisher.subscribe(self._on_get_image_labels, "Get image labels")
        Publisher.subscribe(self._on_set_active_image, "Set active image")
        Publisher.subscribe(self._on_update_selection, "Update image version selection")

    def _on_remove_image_version(self):
        import wx

        idx = self.list_ctrl.GetFirstSelected()
        if idx < 0:
            return

        if idx == 0:
            wx.MessageBox(
                _("Deleting the original image is not allowed."), _("Error"), wx.ICON_ERROR | wx.OK
            )
            return

        proj = Project()
        if idx < len(proj.image_versions):
            label, mat = proj.image_versions[idx]

            dlg = wx.MessageDialog(
                self,
                _("Are you sure you want to delete the image version '%s'?") % label,
                _("Delete image version"),
                wx.ICON_WARNING | wx.YES_NO | wx.NO_DEFAULT,
            )

            if dlg.ShowModal() != wx.ID_YES:
                return

            Publisher.sendMessage("Bake masks for image", label=label, matrix=mat)

            label, mat = proj.image_versions.pop(idx)
            proj.image_versions_meta.pop(label, None)

            if hasattr(mat, "filename") and mat.filename:
                import os

                filename = mat.filename
                if hasattr(mat, "_mmap"):
                    try:
                        mat._mmap.close()
                    except Exception:
                        pass

                try:
                    os.remove(filename)
                except OSError:
                    pass

            if proj.active_image_version == label:
                Publisher.sendMessage("Switch active image by label", label="original")

            self.list_ctrl.DeleteItem(idx)
            self.list_ctrl.SetItemImage(0, 1)
            self.list_ctrl.Select(0)
            self.list_ctrl.Focus(0)
            self.list_ctrl.OnSelectionChanged(None, 0)

    def _on_update_selection(self, label):
        """Update the list choice without triggering a matrix switch (already done by Slice)."""
        self.list_ctrl.SelectLabel(label)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def add_entry(self, label, matrix):
        """Add a new image version entry."""
        # Entries are now stored in Project().image_versions
        idx = self.list_ctrl.GetItemCount()
        info = _("Original") if idx == 0 else _("Filtered")
        self.list_ctrl.InsertItem(idx, "")
        self.list_ctrl.SetItemImage(idx, 0)
        self.list_ctrl.SetItem(idx, 1, _("Original") if label == "original" else label)
        self.list_ctrl.SetItem(idx, 2, info)
        # Ensure only the new item has the eye icon (radio behavior)
        for i in range(self.list_ctrl.GetItemCount()):
            self.list_ctrl.SetItemImage(i, 0)
        self.list_ctrl.SetItemImage(idx, 1)

        # Auto-select the newly added item (triggers _on_select if it was checked)
        self.list_ctrl.Select(idx)
        self.list_ctrl.Focus(idx)

    def clear(self):
        self.list_ctrl.DeleteAllItems()
        # Project().image_versions should be cleared by Project close logic

    # ------------------------------------------------------------------
    # Handlers
    # ------------------------------------------------------------------

    def _on_get_image_labels(self):
        """Provide a list of current image labels and active index to the requester."""
        proj = Project()
        labels = [lbl for lbl, _ in proj.image_versions]

        # Find currently active index (the one with the visible eye icon)
        active_idx = 0
        for i in range(self.list_ctrl.GetItemCount()):
            item = self.list_ctrl.GetItem(i)
            if item.GetImage() == 1:
                active_idx = i
                break

        Publisher.sendMessage("Update image filter combobox", labels=labels, active_idx=active_idx)

    def _on_set_active_image(self, index):
        """Programmatically switch the active image (e.g., from combo box)."""
        if 0 <= index < self.list_ctrl.GetItemCount():
            self.list_ctrl.Select(index)
            self.list_ctrl.Focus(index)

    def _on_project_loaded(self, *args, **kwargs):
        """Called when a new project is loaded — populate version list from project."""
        import invesalius.data.slice_ as slice_module

        self.clear()
        proj = Project()
        slc = slice_module.Slice()

        # Ensure Original is present if loading a fresh project. Keep it disk-backed
        # (as Slice.__apply_image_filter does): an in-memory copy doubles the RAM
        # used by the volume and would be written to disk again on every save and
        # auto-backup.
        if not proj.image_versions and slc.matrix is not None:
            orig = slc.matrix
            if not isinstance(orig, np.memmap):
                fd_o, temp_o = tempfile.mkstemp(suffix=".dat")
                os.close(fd_o)
                orig_mat = np.memmap(temp_o, shape=orig.shape, dtype=orig.dtype, mode="w+")
                orig_mat[:] = orig[:]
                orig_mat.flush()
                orig = orig_mat
            proj.image_versions.append(("original", orig))

        # Add all entries without auto-selecting (eye icons are reset in add_entry)
        for label, matrix in proj.image_versions:
            idx = self.list_ctrl.GetItemCount()
            info = _("Original") if idx == 0 else _("Filtered")
            self.list_ctrl.InsertItem(idx, "")
            self.list_ctrl.SetItemImage(idx, 0)  # start hidden
            self.list_ctrl.SetItem(idx, 1, _("Original") if label == "original" else label)
            self.list_ctrl.SetItem(idx, 2, info)

        # After all entries are loaded, activate the previously active version
        if self.list_ctrl.GetItemCount() > 0:
            active_label = proj.active_image_version
            active_idx = 0
            target_text = _("Original") if active_label == "original" else active_label
            for i in range(self.list_ctrl.GetItemCount()):
                if self.list_ctrl.GetItemText(i, 1) == target_text:
                    active_idx = i
                    break

            for i in range(self.list_ctrl.GetItemCount()):
                self.list_ctrl.SetItemImage(i, 0)
            self.list_ctrl.SetItemImage(active_idx, 1)
            self.list_ctrl.Select(active_idx)
            self.list_ctrl.Focus(active_idx)

    def _on_filter_done(self):
        """Called after a filter is applied — add the latest project version to the list."""
        proj = Project()
        if proj.image_versions:
            label, matrix = proj.image_versions[-1]
            self.add_entry(label, matrix)

    def _on_close(self):
        wx.CallAfter(self.clear)


class ImagesListCtrl(InvListCtrl):
    def __init__(self, parent, size=wx.DefaultSize):
        super().__init__(
            parent, size=size, style=wx.LC_REPORT | wx.LC_SINGLE_SEL | wx.BORDER_SUNKEN
        )
        # Bind selection event directly here — the double-underscore __bind_events_wx
        # in the parent uses name-mangling and cannot be overridden from a subclass.
        self.Bind(wx.EVT_LIST_ITEM_SELECTED, self.OnSelectionChanged)
        self.Bind(wx.EVT_LIST_ITEM_RIGHT_CLICK, self.OnRightClick)

    def OnCheckItem(self, index, flag):
        """Handle single-click on the eye icon (column 0).
        Always switch to the clicked item — never allow un-checking.
        """
        # Make this item active regardless of its previous state
        for i in range(self.GetItemCount()):
            self.SetItemImage(i, 0)
        self.SetItemImage(index, 1)
        self.Select(index)
        self.Focus(index)
        self.OnSelectionChanged(None, index)

    def SelectLabel(self, label):
        """Update active image icons for a given label without triggering a switch event."""
        target_text = _("Original") if label == "original" else label
        for i in range(self.GetItemCount()):
            if self.GetItemText(i, 1) == target_text:
                self.SetItemImage(i, 1)
            else:
                self.SetItemImage(i, 0)

    def OnSelectionChanged(self, evt, manual_index=None):
        idx = evt.GetIndex() if evt else manual_index
        if idx is None:
            return
        proj = Project()
        if 0 <= idx < len(proj.image_versions):
            # Update icons: set all to invisible (0), then active to visible (1)
            for i in range(self.GetItemCount()):
                self.SetItemImage(i, 0)
            self.SetItemImage(idx, 1)

            label, _ = proj.image_versions[idx]
            Publisher.sendMessage("Switch active image by label", label=label)

    def OnRightClick(self, evt):
        self.right_clicked_idx = evt.GetIndex()
        if self.right_clicked_idx < 0:
            return

        menu = wx.Menu()
        prop_item = menu.Append(wx.ID_ANY, _("Properties"))
        self.Bind(wx.EVT_MENU, self.OnShowProperties, prop_item)

        self.PopupMenu(menu)
        menu.Destroy()

    def OnShowProperties(self, evt):
        proj = Project()
        if not (0 <= self.right_clicked_idx < len(proj.image_versions)):
            return

        label, _mat = proj.image_versions[self.right_clicked_idx]

        # Original image has no metadata
        if label == "original":
            wx.MessageBox(
                _("This is the original unfiltered image."),
                _("Image Properties"),
                wx.OK | wx.ICON_INFORMATION,
            )
            return

        meta = getattr(proj, "image_versions_meta", {}).get(label)
        if not meta:
            wx.MessageBox(
                _("No properties found for this image."),
                _("Image Properties"),
                wx.OK | wx.ICON_INFORMATION,
            )
            return

        # Construct properties string
        filter_name = meta.get("applied_filter", _("Unknown"))
        derived = meta.get("derived", _("Unknown"))

        msg = f"{_('Filter Applied')}: {filter_name}\n"
        msg += f"{_('Derived From')}: {derived}\n"

        # Add filter-specific parameters if they exist
        if "sigma_smooth" in meta:
            msg += f"{_('Parameter (Sigma/Kernel/Value)')}: {meta['sigma_smooth']}\n"

        if "dimension" in meta:
            msg += f"{_('Dimension')}: {meta['dimension']}\n"
            if meta["dimension"] == "2D" and "orientation" in meta:
                msg += f"{_('Orientation')}: {meta['orientation']}\n"

        wx.MessageBox(msg, _("Image Properties"), wx.OK | wx.ICON_INFORMATION)

    def __bind_events_wx(self):
        """Not called due to name-mangling — binding is done in __init__ instead."""
        pass

    def OnDblClickItem(self, evt):
        self._click_check = False
        item_idx, flag = self.HitTest(evt.GetPosition())
        if item_idx > -1:
            column_clicked = self.get_column_clicked(evt.GetPosition())
            if column_clicked == 1 and item_idx > 0:
                # Deselect all previously selected items
                for i in range(self.GetItemCount()):
                    self.Select(i, False)

                # Programmatically select and focus the double-clicked item
                self.Select(item_idx)
                self.Focus(item_idx)
                self.OnSelectionChanged(None, item_idx)

                self.ShowRenameDialog(item_idx)
        evt.Skip()

    def ShowRenameDialog(self, item_idx):
        import wx

        current_name = self.GetItemText(item_idx, 1)
        dlg = wx.TextEntryDialog(self, _("Enter new name:"), _("Rename Image"), value=current_name)
        if dlg.ShowModal() == wx.ID_OK:
            new_name = dlg.GetValue()
            if new_name and new_name != current_name:
                self.SetItem(item_idx, 1, new_name)

                proj = Project()
                if item_idx < len(proj.image_versions):
                    old_label, mat = proj.image_versions[item_idx]
                    proj.image_versions[item_idx] = (new_name, mat)
                    if old_label in proj.image_versions_meta:
                        proj.image_versions_meta[new_name] = proj.image_versions_meta.pop(old_label)
                    if proj.active_image_version == old_label:
                        proj.active_image_version = new_name
                        Publisher.sendMessage("Switch active image by label", label=new_name)
        dlg.Destroy()
