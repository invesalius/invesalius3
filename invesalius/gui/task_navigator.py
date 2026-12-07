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
import itertools
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from typing import Optional

import numpy as np

try:
    # TODO: the try-except could be done inside the mTMS() method call
    from invesalius.navigation.mtms import mTMS

    mTMS()
    has_mTMS = True
except Exception:
    has_mTMS = False

import sys
import uuid

import wx
import wx.lib.agw.foldpanelbar as fpb
import wx.lib.colourselect as csel
import wx.lib.masked.numctrl
import wx.lib.platebtn as pbtn
import wx.lib.scrolledpanel as scrolled
from wx.lib.mixins.listctrl import ColumnSorterMixin

try:
    import wx.lib.agw.hyperlink as hl
except ImportError:
    import wx.lib.hyperlink as hl

import invesalius.constants as const
import invesalius.data.coordinates as dco
import invesalius.data.slice_ as slice_
import invesalius.gui.dialogs as dlg
import invesalius.gui.widgets.gradient as grad
import invesalius.project as prj
import invesalius.session as ses
from invesalius import inv_paths, utils
from invesalius.data.markers.marker import Marker, MarkerType
from invesalius.data.markers.surface_geometry import SurfaceGeometry
from invesalius.data.visualization.surface_painting_visualizer import SurfacePainting
from invesalius.gui import deep_learning_seg_dialog
from invesalius.gui.widgets.fiducial_buttons import OrderedFiducialButtons
from invesalius.i18n import tr as _
from invesalius.navigation.navigation import NavigationHub
from invesalius.navigation.robot import RobotObjective
from invesalius.pubsub import pub as Publisher

BTN_NEW = wx.NewIdRef()
BTN_IMPORT_LOCAL = wx.NewIdRef()


def GetBitMapForBackground():
    image_file = os.path.join("head.png")
    bmp = wx.Bitmap(str(inv_paths.ICON_DIR.joinpath(image_file)), wx.BITMAP_TYPE_PNG)
    return bmp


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
        default_colour = self.GetBackgroundColour()
        background_colour = wx.Colour(255, 255, 255)
        self.SetBackgroundColour(background_colour)

        # Fold panel which contains navigation configurations
        fold_panel = FoldPanel(self)
        fold_panel.SetBackgroundColour(default_colour)

        # Add line sizer into main sizer
        main_sizer = wx.BoxSizer(wx.VERTICAL)
        main_sizer.Add(fold_panel, 1, wx.GROW | wx.EXPAND | wx.LEFT | wx.RIGHT, 5)
        main_sizer.AddSpacer(5)
        main_sizer.Fit(self)

        self.SetSizerAndFit(main_sizer)
        self.Update()
        self.SetAutoLayout(1)

        self.sizer = main_sizer


class FoldPanel(wx.Panel):
    def __init__(self, parent):
        wx.Panel.__init__(self, parent)

        inner_panel = InnerFoldPanel(self)

        sizer = wx.BoxSizer(wx.VERTICAL)
        sizer.Add(inner_panel, 0, wx.EXPAND | wx.GROW)
        sizer.Fit(self)

        self.SetSizerAndFit(sizer)
        self.Update()
        self.SetAutoLayout(1)


class InnerFoldPanel(wx.Panel):
    def __init__(self, parent):
        wx.Panel.__init__(self, parent)
        try:
            default_colour = wx.SystemSettings.GetColour(wx.SYS_COLOUR_MENUBAR)
        except AttributeError:
            default_colour = wx.SystemSettings_GetColour(wx.SYS_COLOUR_MENUBAR)
        self.SetBackgroundColour(default_colour)

        self.__bind_events()
        # Fold panel and its style settings
        # FIXME: If we dont insert a value in size or if we set wx.DefaultSize,
        # the fold_panel doesnt show. This means that, for some reason, Sizer
        # is not working properly in this panel. It might be on some child or
        # parent panel. Perhaps we need to insert the item into the sizer also...
        # Study this.

        fold_panel = fpb.FoldPanelBar(
            self, -1, wx.DefaultPosition, (10, 800), 0, fpb.FPB_SINGLE_FOLD
        )
        gbs = wx.GridBagSizer(5, 5)
        gbs.AddGrowableCol(0, 1)
        self.gbs = gbs

        # Initialize Navigation, Tracker, Robot, Image, and PedalConnection objects here to make them
        # available to several panels.
        nav_hub = NavigationHub(window=self)

        self.nav_hub = nav_hub
        self.tracker = nav_hub.tracker
        self.image = nav_hub.image
        self.navigation = nav_hub.navigation
        self.mep_visualizer = nav_hub.mep_visualizer

        # Fold panel style
        style = fpb.CaptionBarStyle()
        style.SetCaptionStyle(fpb.CAPTIONBAR_GRADIENT_V)
        style.SetFirstColour(default_colour)
        style.SetSecondColour(default_colour)

        item = fold_panel.AddFoldPanel(_("Coregistration"), collapsed=True)
        ntw = CoregistrationPanel(parent=item, nav_hub=nav_hub)
        self.fold_panel = fold_panel
        self.__calc_best_size(ntw)
        fold_panel.ApplyCaptionStyle(item, style)
        fold_panel.AddFoldPanelWindow(item, ntw, spacing=0, leftSpacing=0, rightSpacing=0)
        fold_panel.Expand(fold_panel.GetFoldPanel(0))

        self.nav_panel = nav_panel = fold_panel.AddFoldPanel(_("Navigation"), collapsed=True)
        self.__id_nav = nav_panel.GetId()
        ntw = NavigationPanel(parent=nav_panel, nav_hub=nav_hub)
        self.__calc_best_size(ntw)

        fold_panel.ApplyCaptionStyle(nav_panel, style)
        fold_panel.AddFoldPanelWindow(nav_panel, ntw, spacing=0, leftSpacing=0, rightSpacing=0)
        self.fold_panel.Bind(fpb.EVT_CAPTIONBAR, self.OnFoldPressCaption)

        sizer = wx.BoxSizer(wx.VERTICAL)
        sizer.Add(gbs, 1, wx.GROW | wx.EXPAND)
        self.SetSizer(sizer)
        sizer.Fit(self)

        gbs.Add(fold_panel, (0, 0), flag=wx.EXPAND)
        gbs.Layout()
        sizer.Fit(self)
        self.Fit()

        self.__bind_events()
        self.Update()
        self.SetAutoLayout(1)

    def __bind_events(self):
        # Publisher.subscribe(self.OnShowDbs, "Show dbs folder")
        # Publisher.subscribe(self.OnHideDbs, "Hide dbs folder")
        Publisher.subscribe(self.OpenNavigation, "Open navigation menu")
        Publisher.subscribe(self.OnEnableState, "Enable state project")
        Publisher.subscribe(self.CollapseNavigation, "Coil selection done")

    def __calc_best_size(self, panel):
        parent = panel.GetParent()
        panel.Reparent(self)

        gbs = self.gbs
        fold_panel = self.fold_panel

        # Calculating the size
        gbs.AddGrowableRow(1, 1)
        # gbs.AddGrowableRow(0, 1)
        gbs.Add(fold_panel, (0, 0), flag=wx.EXPAND)
        gbs.Add(panel, (1, 0), flag=wx.EXPAND)
        gbs.Layout()
        self.Fit()
        size = panel.GetSize()

        gbs.Remove(1)
        gbs.Remove(0)
        gbs.RemoveGrowableRow(1)

        panel.Reparent(parent)
        panel.SetInitialSize(size)
        self.SetInitialSize(self.GetSize())

    def OnEnableState(self, state):
        if not state:
            self.fold_panel.Expand(self.fold_panel.GetFoldPanel(0))

    def OnShowDbs(self):
        self.dbs_item.Show()

    def OnHideDbs(self):
        self.dbs_item.Hide()

    def OnCheckStatus(self, nav_status, vis_status):
        if nav_status:
            self.checkbox_serial_port.Enable(False)
        else:
            self.checkbox_serial_port.Enable(True)

    def OnEnableSerialPort(self, evt, ctrl):
        if ctrl.GetValue():
            from wx import ID_OK

            dlg_port = dlg.SetCOMPort(select_baud_rate=False)

            if dlg_port.ShowModal() != ID_OK:
                ctrl.SetValue(False)
                return

            com_port = dlg_port.GetCOMPort()
            if not com_port:
                ctrl.SetValue(False)
                return

            baud_rate = 115200

            Publisher.sendMessage(
                "Update serial port",
                serial_port_in_use=True,
                com_port=com_port,
                baud_rate=baud_rate,
            )
        else:
            Publisher.sendMessage("Update serial port", serial_port_in_use=False)

    # 'Show coil' button
    # Called when the 'Show coil' button is pressed elsewhere in code.
    def PressShowCoilButton(self, pressed=False):
        self.show_coil_button.SetValue(pressed)
        self.OnShowCoil()

    def EnableShowCoilButton(self, enabled=False):
        self.show_coil_button.Enable(enabled)

    def OnShowCoil(self, evt=None):
        pressed = self.show_coil_button.GetValue()
        Publisher.sendMessage("Show coil in viewer volume", state=pressed, coil_name=None)

    def CollapseNavigation(self, done):
        if not done:  # No valid coil selection, so hide the navigation panel.
            self.fold_panel.Collapse(self.nav_panel)

    def OnFoldPressCaption(self, evt):
        id = evt.GetTag().GetId()
        expanded = evt.GetFoldStatus()

        if not expanded:
            self.fold_panel.Expand(evt.GetTag())
        else:
            self.fold_panel.Collapse(evt.GetTag())

    def ResizeFPB(self):
        sizeNeeded = self.fold_panel.GetPanelsLength(0, 0)[2]
        self.fold_panel.SetMinSize((self.fold_panel.GetSize()[0], sizeNeeded))
        self.fold_panel.SetSize((self.fold_panel.GetSize()[0], sizeNeeded))

    def CheckRegistration(self):
        return (
            self.tracker.AreTrackerFiducialsSet()
            and self.image.AreImageFiducialsSet()
            and self.navigation.CoilSelectionDone()
        )

    def OpenNavigation(self):
        self.fold_panel.Expand(self.fold_panel.GetFoldPanel(1))


class CoregistrationPanel(wx.Panel):
    def __init__(self, parent, nav_hub):
        wx.Panel.__init__(self, parent)
        # Changed from default color for OSX
        background_colour = (255, 255, 255)
        self.SetBackgroundColour(background_colour)

        book = wx.Notebook(self, -1, style=wx.BK_DEFAULT)
        book.Bind(wx.EVT_BOOKCTRL_PAGE_CHANGING, self.OnPageChanging)
        book.Bind(wx.EVT_BOOKCTRL_PAGE_CHANGED, self.OnPageChanged)
        if sys.platform != "win32":
            book.SetWindowVariant(wx.WINDOW_VARIANT_SMALL)

        self.nav_hub = nav_hub
        self.tracker = nav_hub.tracker
        self.image = nav_hub.image

        book.AddPage(ImportsPage(book, nav_hub), _("Imports"))
        book.AddPage(HeadPage(book, nav_hub), _("Head"))
        book.AddPage(ImagePage(book, nav_hub), _("Image"))
        book.AddPage(TrackerPage(book, nav_hub), _("Patient"))
        book.AddPage(RefinePage(book, nav_hub), _("Refine"))
        book.AddPage(StylusPage(book, nav_hub), _("Stylus"))
        book.AddPage(StimulatorPage(book, nav_hub), _("TMS Coil"))

        session = ses.Session()
        project_status = session.GetConfig("project_status")

        # Show the head page by default if there is a project loaded
        if project_status == const.PROJECT_STATUS_OPENED:
            book.SetSelection(const.HEAD_PAGE)
        else:
            book.SetSelection(const.IMPORTS_PAGE)

        sizer = wx.BoxSizer(wx.VERTICAL)
        sizer.Add(book, 0, wx.EXPAND)
        self.SetSizer(sizer)

        book.Refresh()
        self.book = book
        self.__bind_events()

    def __bind_events(self):
        Publisher.subscribe(self._FoldImports, "Move to imports page")
        Publisher.subscribe(self._FoldHead, "Move to head model page")
        Publisher.subscribe(self._FoldTracker, "Move to tracker page")
        Publisher.subscribe(self._FoldRefine, "Move to refine page")
        Publisher.subscribe(self._FoldStylus, "Move to stylus page")
        Publisher.subscribe(self._FoldStimulator, "Move to stimulator page")
        Publisher.subscribe(self._FoldImage, "Move to image page")
        Publisher.subscribe(self.OnCloseProject, "Close project data")

    def OnCloseProject(self):
        self.book.SetSelection(const.IMPORTS_PAGE)

    def OnPageChanging(self, evt):
        # page = evt.GetOldSelection()
        pass

    def OnPageChanged(self, evt):
        old_page = evt.GetOldSelection()
        new_page = evt.GetSelection()

        session = ses.Session()
        project_status = session.GetConfig("project_status")
        if (
            old_page == const.IMPORTS_PAGE
            and project_status == const.PROJECT_STATUS_CLOSED
            and new_page != const.IMPORTS_PAGE
        ):
            # Do not allow user to move to other (forward) tabs.
            self.book.SetSelection(const.IMPORTS_PAGE)
            from invesalius.error_handling import show_warning

            show_warning(_("InVesalius 3"), _("Please import image first."))
            return

        # old page validations
        if old_page <= const.IMAGE_PAGE and new_page > const.IMAGE_PAGE:
            # Do not allow user to move to other (forward) tabs if image fiducials not done.
            if not self.image.AreImageFiducialsSet():
                self.book.SetSelection(const.IMAGE_PAGE)
                from invesalius.error_handling import show_warning

                show_warning(_("InVesalius 3"), _("Please do the image registration first."))
        if old_page != const.REFINE_PAGE:
            # Load data into refine tab
            Publisher.sendMessage("Update UI for refine tab")

        # new page validations
        if (old_page == const.TRACKER_PAGE) and (new_page > const.TRACKER_PAGE):
            # Do not allow user to move to other (forward) tabs if tracker fiducials not done.
            if self.image.AreImageFiducialsSet() and not self.tracker.AreTrackerFiducialsSet():
                self.book.SetSelection(const.TRACKER_PAGE)
                from invesalius.error_handling import show_warning

                show_warning(_("InVesalius 3"), _("Please do the tracker registration first."))

    # Unfold specific notebook pages
    def _FoldImports(self):
        self.book.SetSelection(const.IMPORTS_PAGE)

    def _FoldHead(self):
        self.book.SetSelection(const.HEAD_PAGE)

    def _FoldImage(self):
        self.book.SetSelection(const.IMAGE_PAGE)

    def _FoldTracker(self):
        Publisher.sendMessage("Disable style", style=const.SLICE_STATE_CROSS)
        self.book.SetSelection(const.TRACKER_PAGE)

    def _FoldRefine(self):
        self.book.SetSelection(const.REFINE_PAGE)

    def _FoldStylus(self):
        self.book.SetSelection(const.STYLUS_PAGE)

    def _FoldStimulator(self):
        self.book.SetSelection(const.STIMULATOR_PAGE)


class ImportsPage(wx.Panel):
    def __init__(self, parent, nav_hub):
        wx.Panel.__init__(self, parent)

        background_colour = wx.Colour(255, 255, 255)
        self.SetBackgroundColour(background_colour)

        self.navigation = nav_hub
        self.BTN_IMPORT_LOCAL_NAV = wx.NewIdRef()
        self.BTN_OPEN_PROJECT_NAV = wx.NewIdRef()
        self.BTN_IMPORT_NIFTI_NAV = wx.NewIdRef()
        self.BTN_NEXT = wx.NewIdRef()

        self.top_sizer = wx.BoxSizer(wx.VERTICAL)
        self.bottom_sizer = wx.BoxSizer(wx.VERTICAL)
        self.main_sizer = wx.BoxSizer(wx.VERTICAL)

        # Counter for projects loaded in current GUI
        self.proj_count = 0

        # Fixed hyperlink items
        tooltip = _("Select DICOM files to be reconstructed")
        link_import_local = hl.HyperLinkCtrl(self, -1, _("Import DICOM images..."))
        link_import_local.SetUnderlines(False, False, False)
        link_import_local.SetBold(True)
        link_import_local.SetColours("BLACK", "BLACK", "BLACK")
        link_import_local.SetBackgroundColour(background_colour)
        link_import_local.SetToolTip(tooltip)
        link_import_local.AutoBrowse(False)
        link_import_local.UpdateLink()
        link_import_local.Bind(hl.EVT_HYPERLINK_LEFT, self.OnLinkImport)

        tooltip = _("Select NIFTI files to be reconstructed")
        link_import_nifti = hl.HyperLinkCtrl(self, -1, _("Import NIFTI images..."))
        link_import_nifti.SetUnderlines(False, False, False)
        link_import_nifti.SetBold(True)
        link_import_nifti.SetColours("BLACK", "BLACK", "BLACK")
        link_import_nifti.SetBackgroundColour(background_colour)
        link_import_nifti.SetToolTip(tooltip)
        link_import_nifti.AutoBrowse(False)
        link_import_nifti.UpdateLink()
        link_import_nifti.Bind(hl.EVT_HYPERLINK_LEFT, self.OnLinkImportNifti)

        tooltip = _("Open an existing InVesalius project...")
        link_open_proj = hl.HyperLinkCtrl(self, -1, _("Open an existing project..."))
        link_open_proj.SetUnderlines(False, False, False)
        link_open_proj.SetBold(True)
        link_open_proj.SetColours("BLACK", "BLACK", "BLACK")
        link_open_proj.SetBackgroundColour(background_colour)
        link_open_proj.SetToolTip(tooltip)
        link_open_proj.AutoBrowse(False)
        link_open_proj.UpdateLink()
        link_open_proj.Bind(hl.EVT_HYPERLINK_LEFT, self.OnLinkOpenProject)

        # Images for buttons
        BMP_IMPORT = wx.Bitmap(
            str(inv_paths.ICON_DIR.joinpath("file_import_original.png")), wx.BITMAP_TYPE_PNG
        )
        BMP_OPEN_PROJECT = wx.Bitmap(
            str(inv_paths.ICON_DIR.joinpath("file_open_original.png")), wx.BITMAP_TYPE_PNG
        )

        # Buttons related to hyperlinks
        button_style = pbtn.PB_STYLE_SQUARE | pbtn.PB_STYLE_DEFAULT

        button_import_local = pbtn.PlateButton(
            self, self.BTN_IMPORT_LOCAL_NAV, "", BMP_IMPORT, style=button_style
        )
        button_import_local.SetBackgroundColour(self.GetBackgroundColour())
        button_import_nifti = pbtn.PlateButton(
            self, self.BTN_IMPORT_NIFTI_NAV, "", BMP_IMPORT, style=button_style
        )
        button_import_nifti.SetBackgroundColour(self.GetBackgroundColour())
        button_open_proj = pbtn.PlateButton(
            self, self.BTN_OPEN_PROJECT_NAV, "", BMP_OPEN_PROJECT, style=button_style
        )
        button_open_proj.SetBackgroundColour(self.GetBackgroundColour())

        # Next button
        next_button = wx.Button(self, id=self.BTN_NEXT, label="Next")
        self.bottom_sizer.Add(next_button, 0, wx.ALIGN_RIGHT | wx.RIGHT | wx.BOTTOM, 10)

        # When using PlaneButtons, it is necessary to bind events from parent window
        self.Bind(wx.EVT_BUTTON, self.OnButton)

        # Tags and grid sizer for fixed items
        flag_link = wx.EXPAND | wx.GROW | wx.LEFT | wx.TOP
        flag_button = wx.EXPAND | wx.GROW

        fixed_sizer = wx.FlexGridSizer(rows=3, cols=2, hgap=2, vgap=0)
        fixed_sizer.AddGrowableCol(0, 1)
        fixed_sizer.AddMany(
            [
                (link_import_local, 1, flag_link, 3),
                (button_import_local, 0, flag_button),
                (link_import_nifti, 3, flag_link, 3),
                (button_import_nifti, 0, flag_button),
                (link_open_proj, 5, flag_link, 3),
                (button_open_proj, 0, flag_button),
            ]
        )

        # Add top and bottom sizers to the main sizer
        self.top_sizer.Add(fixed_sizer, 0, wx.GROW | wx.EXPAND)
        self.main_sizer.Add(self.top_sizer, 0, wx.GROW | wx.EXPAND)
        self.main_sizer.AddStretchSpacer()
        self.main_sizer.Add(self.bottom_sizer, 0, wx.GROW | wx.EXPAND)

        # Update main sizer and panel layout
        self.SetSizer(self.main_sizer)
        self.Update()
        self.SetAutoLayout(1)
        self.sizer = self.main_sizer

        # Load a list of recent projects
        self.LoadRecentProjects()

    def OnLinkOpenProject(self, event):
        self.OpenProject()
        event.Skip()

    def OpenProject(self, path=None):
        if path:
            Publisher.sendMessage("Open recent project", filepath=path)
        else:
            Publisher.sendMessage("Show open project dialog")
        self.OnMoveToHeadModelPage()

    def OnLinkImport(self, event):
        self.ImportDicom()
        event.Skip()

    def ImportDicom(self):
        Publisher.sendMessage("Show import directory dialog")
        self.OnMoveToHeadModelPage()

    def OnLinkImportNifti(self, event):
        self.ImportNifti()
        event.Skip()

    def ImportNifti(self):
        Publisher.sendMessage("Show import other files dialog", id_type=const.ID_NIFTI_IMPORT)
        self.OnMoveToHeadModelPage()

    def OnMoveToHeadModelPage(self):
        session = ses.Session()
        project_status = session.GetConfig("project_status")
        if project_status != const.PROJECT_STATUS_CLOSED:
            Publisher.sendMessage("Move to head model page")

    def OnButton(self, evt):
        id = evt.GetId()

        if id == self.BTN_NEXT:
            Publisher.sendMessage("Move to head model page")
        elif id == self.BTN_IMPORT_LOCAL_NAV:
            self.ImportDicom()
        elif id == self.BTN_IMPORT_NIFTI_NAV:
            self.ImportNifti()
        elif id == self.BTN_OPEN_PROJECT_NAV:
            self.OpenProject()

    # Add a list of recent projects to the Imports page of the navigation panel
    def LoadRecentProjects(self):
        import invesalius.session as ses

        session = ses.Session()
        recent_projects = session.GetConfig("recent_projects")

        for path, filename in recent_projects:
            self.LoadProject(filename, path)

    def LoadProject(self, proj_name="Unnamed", proj_dir=""):
        """
        Create a hyperlink for the project, and add it to the list of recent projects
        on the Imports page of the navigation panel. The list is capped at 3 projects.
        """
        proj_path = os.path.join(proj_dir, proj_name)

        if self.proj_count < 3:
            self.proj_count += 1

            # Create labels
            label = "     " + str(self.proj_count) + ". " + proj_name

            # Create corresponding hyperlink
            proj_link = hl.HyperLinkCtrl(self, -1, label)
            proj_link.SetUnderlines(False, False, False)
            proj_link.SetColours("BLACK", "BLACK", "BLACK")
            proj_link.SetBackgroundColour(self.GetBackgroundColour())
            proj_link.AutoBrowse(False)
            proj_link.UpdateLink()
            proj_link.Bind(hl.EVT_HYPERLINK_LEFT, lambda e: self.OpenProject(proj_path))

            # Add the link to the sizer and to the hyperlinks list
            self.top_sizer.Add(proj_link, 1, wx.GROW | wx.EXPAND | wx.ALL, 2)
            self.Update()


class HeadPage(wx.Panel):
    def __init__(self, parent, nav_hub):
        wx.Panel.__init__(self, parent)
        self.peeling = SurfacePainting().peeling

        # Create sizers
        top_sizer = wx.BoxSizer(wx.VERTICAL)
        bottom_sizer = wx.BoxSizer(wx.HORIZONTAL)
        main_sizer = wx.BoxSizer(wx.VERTICAL)

        # Add label above combo box
        label_combo = wx.StaticText(self, label="Mask selection")
        main_sizer.Add(label_combo, 0, wx.ALIGN_CENTER | wx.TOP, 10)

        # Create mask selection combo box
        self.combo_mask = wx.ComboBox(self, choices=[], style=wx.CB_READONLY)
        top_sizer.Add(self.combo_mask, 1, wx.EXPAND | wx.LEFT | wx.RIGHT, 20)

        # Add label above mask threshold bar
        label_thresh = wx.StaticText(self, label="Threshold")
        top_sizer.Add(label_thresh, 0, wx.ALIGN_CENTER | wx.TOP, 10)

        # Create mask threshold gradient bar
        gradient = grad.GradientCtrl(self, -1, -5000, 5000, 0, 5000, (0, 255, 0, 100))
        self.gradient = gradient
        top_sizer.Add(self.gradient, 1, wx.EXPAND | wx.LEFT | wx.RIGHT, 5)

        # Checkbox for selecting the largest surface
        self.select_largest_surface_checkbox = wx.CheckBox(self, label="Select largest surface")
        top_sizer.AddStretchSpacer(1)
        top_sizer.Add(self.select_largest_surface_checkbox, 0, wx.ALIGN_LEFT | wx.LEFT, 10)
        top_sizer.AddSpacer(5)
        self.select_largest_surface_checkbox.SetValue(True)

        # Checkbox for removing non-visible faces
        self.remove_non_visible_checkbox = wx.CheckBox(self, label="Remove non-visible faces")
        top_sizer.Add(self.remove_non_visible_checkbox, 0, wx.ALIGN_LEFT | wx.LEFT, 10)
        top_sizer.AddSpacer(5)
        self.remove_non_visible_checkbox.SetValue(True)

        # Checkbox for smooth scalp surface
        self.smooth_surface_checkbox = wx.CheckBox(self, label="Smooth scalp surface")
        top_sizer.Add(self.smooth_surface_checkbox, 0, wx.ALIGN_LEFT | wx.LEFT, 10)
        top_sizer.AddSpacer(5)
        self.smooth_surface_checkbox.SetValue(True)

        # Checkbox for brain segmentation
        self.brain_segmentation_checkbox = wx.CheckBox(
            self, label="Brain segmentation (~ a few minutes)"
        )
        top_sizer.Add(self.brain_segmentation_checkbox, 0, wx.ALIGN_LEFT | wx.LEFT, 10)
        self.brain_segmentation_checkbox.Bind(wx.EVT_CHECKBOX, self.OnBrainSegmentationChoice)
        top_sizer.AddSpacer(5)

        self.peel_checkbox = wx.CheckBox(self, label=_("Enable brain peeling"))
        self.peel_checkbox.Bind(wx.EVT_CHECKBOX, self.OnEnablePeeling)

        depth_size = (self.FromDIP(40), self.peel_checkbox.GetBestSize().height)
        self.peel_depth = wx.SpinCtrl(
            self,
            min=0,
            max=self.peeling.max_depth,
            initial=self.peeling.depth,
            size=depth_size,
            style=wx.SP_ARROW_KEYS | wx.BORDER_NONE,
        )
        self.peel_depth.SetMinSize(depth_size)
        self.peel_depth.SetToolTip(_("Peeling depth (mm)"))
        self.peel_depth.Bind(wx.EVT_SPINCTRL, self.OnPeelDepth)
        self.peel_depth.Bind(wx.EVT_TEXT, self.OnPeelDepth)
        peel_parameters = wx.BoxSizer(wx.HORIZONTAL)
        peel_parameters.Add(self.peel_checkbox, 1, wx.ALIGN_CENTER_VERTICAL)
        peel_parameters.Add(self.peel_depth, 0, wx.ALIGN_CENTER_VERTICAL | wx.LEFT, 10)
        peel_parameters.Add(
            wx.StaticText(self, label="mm"), 0, wx.ALIGN_CENTER_VERTICAL | wx.LEFT, 5
        )
        top_sizer.Add(peel_parameters, 0, wx.EXPAND | wx.LEFT | wx.RIGHT, 10)

        # Add create surface button
        create_head_button = wx.Button(self, label="Create head surface")
        create_head_button.Bind(wx.EVT_BUTTON, partial(self.OnCreateHeadSurface))
        top_sizer.AddStretchSpacer()
        top_sizer.Add(create_head_button, 0, wx.ALIGN_CENTER)

        # Add next and back buttons
        back_button = wx.Button(self, label="Back")
        back_button.Bind(wx.EVT_BUTTON, partial(self.OnBack))
        bottom_sizer.Add(back_button, 0, wx.LEFT, 10)
        bottom_sizer.AddStretchSpacer()
        next_button = wx.Button(self, label="Next")
        next_button.Bind(wx.EVT_BUTTON, partial(self.OnNext))
        bottom_sizer.Add(next_button, 0, wx.RIGHT, 10)

        # Main sizer config
        main_sizer.Add(top_sizer, 0, wx.EXPAND | wx.TOP | wx.BOTTOM, 10)
        main_sizer.AddStretchSpacer()
        main_sizer.Add(bottom_sizer, 0, wx.EXPAND | wx.BOTTOM, 10)

        self.SetSizerAndFit(main_sizer)
        self.Layout()
        self.__bind_events()
        self.__bind_events_wx()
        self.Bind(wx.EVT_WINDOW_DESTROY, self.OnDestroy)
        self.OnPeelChanged()

    def OnNext(self, evt):
        Publisher.sendMessage("Move to image page")

    def OnBack(self, evt):
        Publisher.sendMessage("Move to imports page")

    def __bind_events(self):
        Publisher.subscribe(self.OnSuccessfulBrainSegmentation, "Brain segmentation completed")
        Publisher.subscribe(self.OnBrainSegmentationStopped, "Brain segmentation stopped")
        Publisher.subscribe(self.OnPeelChanged, "Surface peel changed")
        Publisher.subscribe(self.SetThresholdBounds, "Update threshold limits")
        Publisher.subscribe(self.SetThresholdValues, "Set threshold values in gradient")
        Publisher.subscribe(self.SetThresholdValues2, "Set threshold values")
        Publisher.subscribe(self.SelectMaskName, "Select mask name in combo")
        Publisher.subscribe(self.SetItemsColour, "Set GUI items colour")
        Publisher.subscribe(self.OnRemoveMasks, "Remove masks")
        Publisher.subscribe(self.AddMask, "Add mask")
        Publisher.subscribe(self.OnCloseProject, "Close project data")

    def OnDestroy(self, event):
        if event.GetEventObject() is self:
            Publisher.unsubscribe_owner(self)
        event.Skip()

    def OnBrainSegmentationChoice(self, event):
        if self.peel_checkbox.IsChecked():
            self.OnEnablePeeling(event)

    def OnEnablePeeling(self, event):
        enabled = self.peel_checkbox.IsChecked()
        if not enabled:
            self.peeling.remove()
            return
        if self.peeling.brain is not None:
            self.peeling.set_enabled(True)
            return
        if self.brain_segmentation_checkbox.IsChecked():
            return
        selection = dlg.PeelsCreationDlg(wx.GetApp().GetTopWindow())
        selection.CentreOnParent()
        try:
            if selection.ShowModal() != wx.ID_OK:
                self.OnPeelChanged()
                return
            source = selection.get_source()
        finally:
            selection.Destroy()
        self.CreatePeel(source)

    def CreatePeel(self, source):
        try:
            progress = wx.ProgressDialog(
                _("InVesalius 3"),
                _("Creating peeled surface..."),
                parent=wx.GetApp().GetTopWindow(),
                style=wx.PD_APP_MODAL | wx.PD_ELAPSED_TIME,
            )
            progress.CentreOnParent()
            try:
                with ThreadPoolExecutor(max_workers=1) as executor:
                    future = executor.submit(self.peeling.build, source)
                    while not future.done():
                        progress.Pulse()
                        time.sleep(0.05)
                    brain = future.result()
                progress.Pulse(_("Preparing peeled surface..."))
                self.peeling.configure(brain, source)
                progress.Pulse(_("Updating 3D view..."))
                Publisher.sendMessage("Render volume viewer")
            finally:
                progress.Destroy()
        except Exception as error:
            self.OnPeelChanged()
            wx.MessageBox(str(error), _("Create peel error"), wx.OK | wx.ICON_ERROR, self)

    def OnPeelChanged(self):
        self.peel_checkbox.SetValue(self.peeling.enabled)
        self.peel_depth.SetRange(0, self.peeling.max_depth)
        self.peel_depth.SetValue(self.peeling.depth)
        self.peel_depth.Enable(self.peeling.enabled)

    def OnPeelDepth(self, event):
        self.peeling.set_depth(self.peel_depth.GetValue())

    def OnBrainSegmentationStopped(self):
        self.OnPeelChanged()

    def OnCloseProject(self):
        self.OnRemoveMasks(list(reversed(range(self.combo_mask.GetCount()))))

    def __bind_events_wx(self):
        self.combo_mask.Bind(wx.EVT_COMBOBOX, self.OnComboName)
        self.Bind(grad.EVT_THRESHOLD_CHANGED, self.OnSlideChanged, self.gradient)
        self.Bind(grad.EVT_THRESHOLD_CHANGING, self.OnSlideChanging, self.gradient)

    def OnComboName(self, evt):
        mask_index = evt.GetSelection()
        Publisher.sendMessage("Change mask selected", index=mask_index)
        Publisher.sendMessage("Show mask", index=mask_index, value=True)

    def AddMask(self, mask):
        self.combo_mask.Append(mask.name)

    def SelectMaskName(self, index):
        if index >= 0:
            self.combo_mask.SetSelection(index)
        else:
            self.combo_mask.SetValue("")

    def OnRemoveMasks(self, mask_indexes):
        self.combo_mask.Freeze()
        try:
            count = self.combo_mask.GetCount()
            idxs = sorted(set(mask_indexes), reverse=True)

            if len(idxs) >= count:
                self.combo_mask.Clear()
                return

            for i in idxs:
                if 0 <= i < self.combo_mask.GetCount():
                    self.combo_mask.Delete(i)
        finally:
            self.combo_mask.Thaw()

    def SetThresholdBounds(self, threshold_range):
        thresh_min = threshold_range[0]
        thresh_max = threshold_range[1]
        self.gradient.SetMinRange(thresh_min)
        self.gradient.SetMaxRange(thresh_max)

    def SetThresholdValues(self, threshold_range):
        thresh_min, thresh_max = threshold_range
        self.gradient.SetMinValue(thresh_min)
        self.gradient.SetMaxValue(thresh_max)

    def SetThresholdValues2(self, threshold_range):
        thresh_min, thresh_max = threshold_range
        self.gradient.SetMinValue(thresh_min)
        self.gradient.SetMaxValue(thresh_max)

    def OnSlideChanged(self, evt):
        thresh_min = self.gradient.GetMinValue()
        thresh_max = self.gradient.GetMaxValue()
        Publisher.sendMessage("Set threshold values", threshold_range=(thresh_min, thresh_max))
        session = ses.Session()
        session.ChangeProject()

    def OnSlideChanging(self, evt):
        thresh_min = self.gradient.GetMinValue()
        thresh_max = self.gradient.GetMaxValue()
        Publisher.sendMessage("Changing threshold values", threshold_range=(thresh_min, thresh_max))
        session = ses.Session()
        session.ChangeProject()

    def SetItemsColour(self, colour):
        self.gradient.SetColour(colour)

    # Creates the head surface from a mask, and depending on the checkboxes
    # selects the largest surface, removes non-visible faces, and does brain segmentation
    def OnCreateHeadSurface(self, evt):
        if not self.CreateSurface(evt):
            return

        if self.select_largest_surface_checkbox.IsChecked():
            self.SelectLargestSurface()

        if self.remove_non_visible_checkbox.IsChecked():
            self.RemoveNonVisibleFaces()

        if self.smooth_surface_checkbox.IsChecked():
            self.SmoothSurface()

        self.VisualizeScalpSurface()

        try:
            if SurfaceGeometry().GetSmoothedScalpSurface() is None:
                raise RuntimeError(_("The scalp surface does not contain usable geometry."))
        except RuntimeError as error:
            wx.MessageBox(str(error), _("InVesalius 3"), wx.OK | wx.ICON_WARNING)
            return

        if self.brain_segmentation_checkbox.IsChecked():
            self.SegmentBrain()

        Publisher.sendMessage("Move to image page")

    def CreateBrainSurface(self, mask):
        options = {"angle": 0.7, "max distance": 3.0, "min weight": 0.5, "steps": 10}
        algorithm = "ca_smoothing"
        proj = prj.Project()
        mask_index = next(
            (index for index, candidate in proj.mask_dict.items() if candidate is mask), None
        )
        brain_colour = [235, 245, 255]

        if mask_index is not None:
            method = {"algorithm": algorithm, "options": options}
            srf_options = {
                "index": mask_index,
                "name": "Brain",
                "anatomical_role": "brain",
                "quality": _("Optimal *"),
                "fill": False,
                "keep_largest": True,
                "overwrite": False,
            }
            Publisher.sendMessage(
                "Create surface from index",
                surface_parameters={"method": method, "options": srf_options},
            )
            Publisher.sendMessage("Fold surface task")

            surface_idx = len(proj.surface_dict) - 1
            brain_vtk_colour = [c / 255.0 for c in brain_colour]

            Publisher.sendMessage(
                "Set surface colour", surface_index=surface_idx, colour=brain_vtk_colour
            )

            # Select the edited surface to update the color in the surface properties GUI
            Publisher.sendMessage("Change surface selected", surface_index=surface_idx)

            # Visualize the scalp and brain surfaces
            last_two = list(range(len(proj.surface_dict) - 2, len(proj.surface_dict)))
            Publisher.sendMessage("Show multiple surfaces", index_list=last_two, visibility=True)

        else:
            dlg.InexistentMask()

    def CreateSurface(self, evt):
        algorithm = "Default"
        options = {}
        to_generate = True
        if self.combo_mask.GetSelection() != -1:
            sl = slice_.Slice()
            if sl.current_mask.was_edited:
                surface_dlg = dlg.SurfaceDialog()
                if surface_dlg.ShowModal() == wx.ID_OK:
                    algorithm = surface_dlg.GetAlgorithmSelected()
                    options = surface_dlg.GetOptions()
                else:
                    to_generate = False
                surface_dlg.Destroy()
            if to_generate:
                proj = prj.Project()
                for idx in proj.mask_dict:
                    if proj.mask_dict[idx] is sl.current_mask:
                        mask_index = idx
                        break
                else:
                    return False
                method = {"algorithm": algorithm, "options": options}
                srf_options = {
                    "index": mask_index,
                    "name": "Scalp",
                    "quality": _("Optimal *"),
                    "fill": True,
                    "keep_largest": False,
                    "overwrite": False,
                }
                Publisher.sendMessage(
                    "Create surface from index",
                    surface_parameters={"method": method, "options": srf_options},
                )
                Publisher.sendMessage("Fold surface task")
            return True
        else:
            dlg.InexistentMask()
            return False

    def SelectLargestSurface(self):
        Publisher.sendMessage("Create surface from largest region", overwrite=True, name="Scalp")

    def RemoveNonVisibleFaces(self):
        Publisher.sendMessage("Remove non-visible faces")

    def SmoothSurface(self):
        Publisher.sendMessage("Create smooth surface", overwrite=True, name="Scalp")

    def VisualizeScalpSurface(self):
        proj = prj.Project()
        surface_idx = len(proj.surface_dict) - 1
        scalp_colour = [255, 235, 255]
        transparency = 0.25
        scalp_vtk_colour = [c / 255.0 for c in scalp_colour]

        Publisher.sendMessage(
            "Set surface colour", surface_index=surface_idx, colour=scalp_vtk_colour
        )
        Publisher.sendMessage(
            "Set surface transparency", surface_index=surface_idx, transparency=transparency
        )

        # Select the edited surface to update the color in the surface properties GUI
        Publisher.sendMessage("Change surface selected", surface_index=surface_idx)

        # Hide other surfaces
        Publisher.sendMessage("Show single surface", index=surface_idx, visibility=True)

    def OnSuccessfulBrainSegmentation(self, mask):
        prepare_peel = self.peel_checkbox.IsChecked()
        brain = prj.Project().GetBrainSurface()
        if not prepare_peel or brain is None or brain.peel_only:
            self.CreateBrainSurface(mask)
        if prepare_peel:
            self.CreatePeel(mask)

    def SegmentBrain(self):
        if deep_learning_seg_dialog.HAS_TORCH:
            segmentation_dlg = deep_learning_seg_dialog.BrainSegmenterDialog(
                self, auto_segment=True
            )
            segmentation_dlg.CenterOnScreen()
            segmentation_dlg.Show()
        else:
            segmentation_dlg = wx.MessageDialog(
                self,
                _(
                    "It's not possible to run brain segmenter because your system doesn't have the following modules installed:"
                )
                + " Torch",
                "InVesalius 3 - Brain segmenter",
                wx.ICON_INFORMATION | wx.OK,
            )
            segmentation_dlg.ShowModal()
            segmentation_dlg.Destroy()
            self.OnBrainSegmentationStopped()


class ImagePage(wx.Panel):
    def __init__(self, parent, nav_hub):
        wx.Panel.__init__(self, parent)

        self.image = nav_hub.image
        self.btns_set_fiducial = [None, None, None]
        self.numctrls_fiducial = [[], [], []]
        self.current_coord = 0, 0, 0, None, None, None

        self.bg_bmp = GetBitMapForBackground()
        # Toggle buttons for image fiducials
        background = wx.StaticBitmap(self, -1, self.bg_bmp, (0, 0))
        for n, fiducial in enumerate(const.IMAGE_FIDUCIALS):
            button_id = fiducial["button_id"]
            label = fiducial["label"]
            tip = fiducial["tip"]

            ctrl = wx.ToggleButton(self, button_id, label=label, style=wx.BU_EXACTFIT)
            ctrl.SetToolTip(tip)
            ctrl.Bind(wx.EVT_TOGGLEBUTTON, partial(self.OnImageFiducials, n))
            ctrl.Disable()

            self.btns_set_fiducial[n] = ctrl

        for m in range(len(self.btns_set_fiducial)):
            for n in range(3):
                self.numctrls_fiducial[m].append(
                    wx.lib.masked.numctrl.NumCtrl(parent=self, integerWidth=4, fractionWidth=1)
                )
                self.numctrls_fiducial[m][n].Hide()

        start_button = wx.ToggleButton(self, label="Start Registration")
        start_button.Bind(wx.EVT_TOGGLEBUTTON, partial(self.OnStartRegistration, ctrl=start_button))
        self.start_button = start_button

        reset_button = wx.Button(self, label="Reset", style=wx.BU_EXACTFIT)
        reset_button.Bind(wx.EVT_BUTTON, partial(self.OnReset, ctrl=reset_button))
        self.reset_button = reset_button

        next_button = wx.Button(self, label="Next")
        next_button.Bind(wx.EVT_BUTTON, partial(self.OnNext))
        next_button.Disable()
        self.next_button = next_button

        back_button = wx.Button(self, label="Back")
        back_button.Bind(wx.EVT_BUTTON, partial(self.OnBack))
        self.back_button = back_button

        top_sizer = wx.BoxSizer(wx.HORIZONTAL)
        top_sizer.AddMany([(start_button), (reset_button)])

        bottom_sizer = wx.BoxSizer(wx.HORIZONTAL)
        bottom_sizer.Add(back_button, 0, wx.LEFT, 10)
        bottom_sizer.AddStretchSpacer()
        bottom_sizer.Add(next_button, 0, wx.RIGHT, 10)

        sizer = wx.GridBagSizer(5, 5)
        sizer.Add(
            self.btns_set_fiducial[0],  # Left Ear
            wx.GBPosition(1, 0),
            span=wx.GBSpan(1, 2),
            flag=wx.ALIGN_CENTER_VERTICAL,
        )
        sizer.Add(
            self.btns_set_fiducial[2],  # Nasion
            wx.GBPosition(0, 2),
            span=wx.GBSpan(1, 2),
            flag=wx.ALIGN_CENTER_HORIZONTAL,
        )
        sizer.Add(
            self.btns_set_fiducial[1],  # Right Ear
            wx.GBPosition(1, 3),
            span=wx.GBSpan(1, 2),
            flag=wx.ALIGN_CENTER_VERTICAL,
        )
        sizer.Add(background, wx.GBPosition(1, 2))

        stretch_spacer = (0, 0, 1)
        main_sizer = wx.BoxSizer(wx.VERTICAL)
        main_sizer.AddMany(
            [
                (top_sizer, 0, wx.ALIGN_CENTER_HORIZONTAL | wx.ALL, 10),
                (sizer, 0, wx.ALIGN_CENTER_HORIZONTAL | wx.LEFT | wx.RIGHT, 5),
                stretch_spacer,
                (bottom_sizer, 0, wx.EXPAND | wx.BOTTOM, 10),
            ]
        )
        self.sizer = main_sizer
        self.SetSizerAndFit(main_sizer)
        self.__bind_events()

    def __bind_events(self):
        Publisher.subscribe(self.LoadImageFiducials, "Load image fiducials")
        Publisher.subscribe(self.SetImageFiducial, "Set image fiducial")
        Publisher.subscribe(self.UpdateImageCoordinates, "Set cross focal point")
        Publisher.subscribe(self.OnResetImageFiducials, "Reset image fiducials")
        Publisher.subscribe(self._OnStateProject, "Enable state project")
        Publisher.subscribe(self.StopRegistration, "Stop image registration")

    def _OnStateProject(self, state):
        self.UpdateData()

    def UpdateData(self):
        """
        Update UI elements based on fiducial data in self.image
        """
        for m, btn in enumerate(self.btns_set_fiducial):
            btn.SetValue(self.image.IsImageFiducialSet(m))

            for n in range(3):
                value = self.image.GetImageFiducialForUI(m, n)
                self.numctrls_fiducial[m][n].SetValue(value)

        self.UpdateNextButton()

    def LoadImageFiducials(self, label, position):
        fiducial = self.GetFiducialByAttribute(const.IMAGE_FIDUCIALS, "fiducial_name", label[:2])

        fiducial_index = fiducial["fiducial_index"]
        fiducial_name = fiducial["fiducial_name"]

        Publisher.sendMessage("Set image fiducial", fiducial_name=fiducial_name, position=position)

        self.btns_set_fiducial[fiducial_index].SetValue(True)
        for m in [0, 1, 2]:
            self.numctrls_fiducial[fiducial_index][m].SetValue(position[m])

        self.UpdateNextButton()

    def GetFiducialByAttribute(self, fiducials, attribute_name, attribute_value):
        found = [fiducial for fiducial in fiducials if fiducial[attribute_name] == attribute_value]

        assert len(found) != 0, f"No fiducial found for which {attribute_name} = {attribute_value}"
        return found[0]

    def SetImageFiducial(self, fiducial_name, position):
        fiducial = self.GetFiducialByAttribute(
            const.IMAGE_FIDUCIALS, "fiducial_name", fiducial_name
        )
        fiducial_index = fiducial["fiducial_index"]

        self.image.SetImageFiducial(fiducial_index, position)

        if self.image.AreImageFiducialsSet():
            self.StopRegistration()
        self.UpdateNextButton()

    def UpdateImageCoordinates(self, position):
        self.current_coord = position

        for m in [0, 1, 2]:
            if not self.btns_set_fiducial[m].GetValue():
                for n in [0, 1, 2]:
                    self.numctrls_fiducial[m][n].SetValue(float(position[n]))

    def OnImageFiducials(self, n, evt):
        fiducial_name = const.IMAGE_FIDUCIALS[n]["fiducial_name"]

        if self.btns_set_fiducial[n].GetValue():
            position = (
                self.numctrls_fiducial[n][0].GetValue(),
                self.numctrls_fiducial[n][1].GetValue(),
                self.numctrls_fiducial[n][2].GetValue(),
            )
        else:
            for m in [0, 1, 2]:
                self.numctrls_fiducial[n][m].SetValue(float(self.current_coord[m]))
            position = np.nan

        Publisher.sendMessage("Set image fiducial", fiducial_name=fiducial_name, position=position)

    def OnNext(self, evt):
        Publisher.sendMessage("Move to tracker page")

    def UpdateNextButton(self):
        self.next_button.Enable(self.image.AreImageFiducialsSet())

    def OnReset(self, evt, ctrl):
        self.image.ResetImageFiducials()
        self.OnResetImageFiducials()

    def OnBack(self, evt):
        Publisher.sendMessage("Move to head model page")

    def OnResetImageFiducials(self):
        self.next_button.Disable()
        for ctrl in self.btns_set_fiducial:
            ctrl.SetValue(False)
        self.start_button.SetValue(False)
        self.OnStartRegistration(self.start_button, self.start_button)

    def StartRegistration(self):
        Publisher.sendMessage("Enable style", style=const.STATE_REGISTRATION)
        for button in self.btns_set_fiducial:
            button.Enable()
        self.start_button.SetLabel("Stop Registration")
        self.start_button.SetValue(True)

    def StopRegistration(self):
        self.start_button.SetLabel("Start Registration")
        self.start_button.SetValue(False)
        for button in self.btns_set_fiducial:
            button.Disable()
        Publisher.sendMessage("Disable style", style=const.STATE_REGISTRATION)

    def OnStartRegistration(self, evt, ctrl):
        value = ctrl.GetValue()
        if value:
            self.StartRegistration()
        else:
            self.StopRegistration()


class TrackerPage(wx.Panel):
    def __init__(self, parent, nav_hub):
        wx.Panel.__init__(self, parent)

        self.icp = nav_hub.icp
        self.tracker = nav_hub.tracker
        self.navigation = nav_hub.navigation
        self.pedal_connector = nav_hub.pedal_connector

        self.START_REGISTRATION_LABEL = _("Start Patient Registration")
        self.STOP_REGISTRATION_LABEL = _("Stop Patient Registration")
        self.registration_on = False

        self.bg_bmp = GetBitMapForBackground()

        # Toggle buttons for image fiducials
        self.fiducial_buttons = OrderedFiducialButtons(
            self,
            const.TRACKER_FIDUCIALS,
            self.tracker.IsTrackerFiducialSet,
            order=const.FIDUCIAL_REGISTRATION_ORDER,
        )
        background = wx.StaticBitmap(self, -1, self.bg_bmp, (0, 0))

        for index, btn in enumerate(self.fiducial_buttons):
            btn.Bind(wx.EVT_BUTTON, partial(self.OnFiducialButton, index))
            btn.Disable()

        self.fiducial_buttons.Update()

        register_button = wx.Button(self, label="Record Fiducial")
        register_button.Bind(wx.EVT_BUTTON, partial(self.OnRegister))
        register_button.Disable()
        self.register_button = register_button

        start_button = wx.ToggleButton(self, label="Start Patient Registration")
        start_button.Bind(wx.EVT_TOGGLEBUTTON, partial(self.OnStartRegistration, ctrl=start_button))
        self.start_button = start_button

        reset_button = wx.Button(self, label="Reset", style=wx.BU_EXACTFIT)
        reset_button.Bind(wx.EVT_BUTTON, partial(self.OnReset))
        self.reset_button = reset_button

        back_button = wx.Button(self, label="Back")
        back_button.Bind(wx.EVT_BUTTON, partial(self.OnBack))
        self.back_button = back_button

        preferences_button = wx.Button(self, label="Change tracker")
        preferences_button.Bind(wx.EVT_BUTTON, partial(self.OnPreferences))
        self.preferences_button = preferences_button

        next_button = wx.Button(self, label="Next")
        next_button.Bind(wx.EVT_BUTTON, partial(self.OnNext))
        if not self.tracker.AreTrackerFiducialsSet():
            next_button.Disable()
        self.next_button = next_button

        tracker_status = self.tracker.IsTrackerInitialized()
        current_label = wx.StaticText(self, -1, _("Current tracker: "))
        current_label.SetFont(wx.Font(9, wx.DEFAULT, wx.NORMAL, wx.BOLD))
        main_label = wx.StaticText(self, -1, _("No tracker selected"))

        if tracker_status:
            main_label.SetLabel(self.tracker.get_trackers()[self.tracker.GetTrackerId() - 1])

        self.main_label = main_label

        stretch_spacer = (0, 0, 1)

        top_sizer = wx.BoxSizer(wx.HORIZONTAL)
        top_sizer.AddMany([(start_button), (reset_button)])

        middle_sizer = wx.BoxSizer(wx.HORIZONTAL)
        middle_sizer.AddMany([(current_label), (main_label)])

        bottom_sizer = wx.BoxSizer(wx.HORIZONTAL)
        bottom_sizer.AddMany(
            [
                (back_button, 0, wx.LEFT, 10),
                stretch_spacer,
                (preferences_button, 0, wx.EXPAND),
                stretch_spacer,
                (next_button, 0, wx.RIGHT, 10),
            ]
        )

        sizer = wx.GridBagSizer(5, 5)
        sizer.Add(
            self.fiducial_buttons[0],  # Left Ear
            wx.GBPosition(1, 0),
            span=wx.GBSpan(1, 2),
            flag=wx.ALIGN_CENTER_VERTICAL,
        )
        sizer.Add(
            self.fiducial_buttons[2],  # Nasion
            wx.GBPosition(0, 2),
            span=wx.GBSpan(1, 2),
            flag=wx.ALIGN_CENTER_HORIZONTAL,
        )
        sizer.Add(
            self.fiducial_buttons[1],  # Right Ear
            wx.GBPosition(1, 3),
            span=wx.GBSpan(1, 2),
            flag=wx.ALIGN_CENTER_VERTICAL,
        )

        sizer.Add(background, wx.GBPosition(1, 2))

        sizer.Add(
            register_button,
            wx.GBPosition(2, 2),
            span=wx.GBSpan(1, 2),
            flag=wx.ALIGN_CENTER_VERTICAL | wx.EXPAND,
        )

        main_sizer = wx.BoxSizer(wx.VERTICAL)
        main_sizer.AddMany(
            [
                (top_sizer, 0, wx.ALIGN_CENTER_HORIZONTAL | wx.ALL, 10),
                (sizer, 0, wx.ALIGN_CENTER_HORIZONTAL | wx.LEFT | wx.RIGHT, 5),
                stretch_spacer,
                (middle_sizer, 0, wx.ALIGN_CENTER_HORIZONTAL | wx.TOP, 20),
                (5, 5),
                (bottom_sizer, 0, wx.EXPAND | wx.BOTTOM, 10),
            ]
        )

        self.sizer = main_sizer
        self.SetSizerAndFit(main_sizer)
        self.Layout()
        self.__bind_events()

    def __bind_events(self):
        Publisher.subscribe(self.SetTrackerFiducial, "Set tracker fiducial")
        Publisher.subscribe(self.OnTrackerChanged, "Tracker changed")
        Publisher.subscribe(self.OnResetTrackerFiducials, "Reset tracker fiducials")

    def UpdateElements(self):
        if self.tracker.AreTrackerFiducialsSet():
            self.next_button.Enable()
        else:
            self.next_button.Disable()
        self.fiducial_buttons.Update()

    def StartRegistration(self):
        if not self.tracker.IsTrackerInitialized():
            self.start_button.SetValue(False)
            # Open the tracker page in preferences
            Publisher.sendMessage("Open preferences menu", page=2)
            self.StartRegistration()
            return

        self.registration_on = True
        for button in self.fiducial_buttons:
            button.Enable()
        self.fiducial_buttons.FocusNext()
        self.register_button.Enable()
        self.start_button.SetLabel(self.STOP_REGISTRATION_LABEL)

        def set_fiducial_callback(state):
            index = self.fiducial_buttons.focused_index
            if state and index is not None:
                self.SetTrackerFiducial(index)

        self.pedal_connector.add_callback(
            "fiducial", set_fiducial_callback, remove_when_released=False
        )

    def StopRegistration(self):
        self.registration_on = False
        for button in self.fiducial_buttons:
            button.Disable()

        self.fiducial_buttons.ClearFocus()
        self.register_button.Disable()
        self.start_button.SetValue(False)
        self.start_button.SetLabel(self.START_REGISTRATION_LABEL)

        self.pedal_connector.remove_callback("fiducial")

    def GetFiducialByAttribute(self, fiducials, attribute_name, attribute_value):
        found = [fiducial for fiducial in fiducials if fiducial[attribute_name] == attribute_value]

        assert len(found) != 0, f"No fiducial found for which {attribute_name} = {attribute_value}"
        return found[0]

    def OnSetTrackerFiducial(self, fiducial_name):
        fiducial = self.GetFiducialByAttribute(
            const.TRACKER_FIDUCIALS,
            "fiducial_name",
            fiducial_name,
        )
        fiducial_index = fiducial["fiducial_index"]
        self.SetTrackerFiducial(fiducial_index)

    def SetTrackerFiducial(self, fiducial_index):
        # XXX: The reference mode is fetched from navigation object, however it seems like not quite
        #      navigation-related attribute here, as the reference mode used during the fiducial registration
        #      is more concerned with the calibration than the navigation.
        #
        ref_mode_id = self.navigation.GetReferenceMode()

        # Disable buttons and show a wait cursor while collecting tracker samples.
        # GetTrackerCoordinates blocks the main thread for ~100-300ms (10 samples × sleep).
        # Without this, additional clicks are enqueued and processed after unblocking,
        # causing duplicate registrations or apparent freezes.
        for btn in self.fiducial_buttons:
            btn.Disable()
        self.register_button.Disable()

        wx.BeginBusyCursor()
        try:
            success = self.tracker.SetTrackerFiducial(ref_mode_id, fiducial_index)
        finally:
            wx.EndBusyCursor()
            # Re-enable buttons only if registration is still ongoing.
            if self.registration_on:
                for btn in self.fiducial_buttons:
                    btn.Enable()
                self.register_button.Enable()

        # Setting the fiducial is not successful if head or probe markers are not visible.
        # In that case, return early and do not move to the next fiducial.
        if not success:
            return

        self.ResetICP()
        self.fiducial_buttons.Set(fiducial_index)

        if self.tracker.AreTrackerFiducialsSet():
            # All tracker fiducials are set; publish a message to pass the fiducials to, e.g., robot.
            Publisher.sendMessage("Tracker fiducials set")

            self.next_button.Enable()
            self.StopRegistration()

        self.Refresh()

    def OnFiducialButton(self, index, evt):
        button = self.fiducial_buttons[index]

        if button is self.fiducial_buttons.focused:
            self.SetTrackerFiducial(index)
        elif not self.tracker.IsTrackerFiducialSet(index):
            self.fiducial_buttons.Focus(index)

    def OnRegister(self, evt):
        index = self.fiducial_buttons.focused_index
        if index is not None:
            self.SetTrackerFiducial(index)

    def ResetICP(self):
        self.icp.ResetICP()
        # self.checkbox_icp.Enable(False)
        # self.checkbox_icp.SetValue(False)

    def OnReset(self, evt):
        self.tracker.ResetTrackerFiducials()
        self.Refresh()

    def OnResetTrackerFiducials(self):
        self.UpdateElements()

        if self.registration_on:
            self.fiducial_buttons.FocusNext()

    def OnNext(self, evt):
        Publisher.sendMessage("Move to refine page")

    def OnBack(self, evt):
        Publisher.sendMessage("Move to image page")

    def OnPreferences(self, evt):
        Publisher.sendMessage("Open preferences menu", page=2)

    def OnStartRegistration(self, evt, ctrl):
        started = ctrl.GetValue()
        if started:
            self.tracker.ResetTrackerFiducials()
            self.StartRegistration()
        else:
            self.StopRegistration()

    def OnTrackerChanged(self):
        if self.tracker.GetTrackerId() != const.DEFAULT_TRACKER:
            self.main_label.SetLabel(self.tracker.get_trackers()[self.tracker.GetTrackerId() - 1])
        else:
            self.main_label.SetLabel(_("No tracker selected"))


class RefinePage(wx.Panel):
    def __init__(self, parent, nav_hub):
        wx.Panel.__init__(self, parent)
        self.icp = nav_hub.icp
        self.tracker = nav_hub.tracker
        self.image = nav_hub.image
        self.navigation = nav_hub.navigation

        self.numctrls_fiducial = [[], [], [], [], [], []]
        const_labels = [label for label in const.FIDUCIAL_LABELS]
        labels = const_labels + const_labels  # duplicate labels for image and tracker
        self.labels = [wx.StaticText(self, -1, _(label)) for label in labels]

        for m in range(6):
            for n in range(3):
                if m <= 2:
                    value = self.image.GetImageFiducialForUI(m, n)
                else:
                    value = self.tracker.GetTrackerFiducialForUI(m - 3, n)

                self.numctrls_fiducial[m].append(
                    wx.lib.masked.numctrl.NumCtrl(
                        parent=self, integerWidth=4, fractionWidth=1, value=value
                    )
                )

        txt_label_image = wx.StaticText(self, -1, _("Image Fiducials:"))
        txt_label_image.SetFont(wx.Font(9, wx.DEFAULT, wx.NORMAL, wx.BOLD))
        coord_sizer = wx.GridBagSizer(hgap=5, vgap=0)

        for m in range(3):
            coord_sizer.Add(self.labels[m], pos=wx.GBPosition(m, 0))
            for n in range(3):
                coord_sizer.Add(self.numctrls_fiducial[m][n], pos=wx.GBPosition(m, n + 1))
                if m in range(6):
                    self.numctrls_fiducial[m][n].SetEditable(False)

        txt_label_track = wx.StaticText(self, -1, _("Tracker Fiducials:"))
        txt_label_track.SetFont(wx.Font(9, wx.DEFAULT, wx.NORMAL, wx.BOLD))
        coord_sizer_track = wx.GridBagSizer(hgap=5, vgap=0)

        for m in range(3, 6):
            coord_sizer_track.Add(self.labels[m], pos=wx.GBPosition(m - 3, 0))
            for n in range(3):
                coord_sizer_track.Add(self.numctrls_fiducial[m][n], pos=wx.GBPosition(m - 3, n + 1))
                if m in range(1, 6):
                    self.numctrls_fiducial[m][n].SetEditable(False)

        txt_fre = wx.StaticText(self, -1, _("FRE:"))
        tooltip = _("Fiducial registration error")
        txt_fre.SetToolTip(tooltip)

        value = self.icp.GetFreForUI()
        txtctrl_fre = wx.TextCtrl(self, value=value, size=wx.Size(60, -1), style=wx.TE_CENTRE)
        txtctrl_fre.SetFont(wx.Font(9, wx.DEFAULT, wx.NORMAL, wx.BOLD))
        txtctrl_fre.SetBackgroundColour("WHITE")
        txtctrl_fre.SetEditable(0)
        txtctrl_fre.SetToolTip(tooltip)
        self.txtctrl_fre = txtctrl_fre

        self.OnUpdateUI()

        fre_sizer = wx.FlexGridSizer(rows=1, cols=2, hgap=5, vgap=5)
        fre_sizer.AddMany(
            [
                (txt_fre, 0, wx.ALIGN_CENTER_HORIZONTAL | wx.ALIGN_CENTER_VERTICAL),
                (txtctrl_fre, 0, wx.ALIGN_CENTER_HORIZONTAL | wx.ALIGN_CENTER_VERTICAL),
            ]
        )

        back_button = wx.Button(self, label="Back")
        back_button.Bind(wx.EVT_BUTTON, partial(self.OnBack))
        self.back_button = back_button

        refine_button = wx.Button(self, label="Refine")
        refine_button.Bind(wx.EVT_BUTTON, partial(self.OnRefine))
        self.refine_button = refine_button

        next_button = wx.Button(self, label="Next")
        next_button.Bind(wx.EVT_BUTTON, partial(self.OnNext))
        self.next_button = next_button

        stretch_spacer = (0, 0, 1)

        button_sizer = wx.BoxSizer(wx.HORIZONTAL)
        button_sizer.AddMany(
            [
                (back_button, 0, wx.LEFT, 10),
                stretch_spacer,
                (refine_button, 0, wx.EXPAND),
                stretch_spacer,
                (next_button, 0, wx.RIGHT, 10),
            ]
        )

        main_sizer = wx.BoxSizer(wx.VERTICAL)
        main_sizer.AddMany(
            [
                (txt_label_image, 0, wx.EXPAND | wx.ALL, 10),
                (coord_sizer, 0, wx.ALIGN_CENTER_HORIZONTAL),
                (txt_label_track, 0, wx.EXPAND | wx.ALL, 10),
                (coord_sizer_track, 0, wx.ALIGN_CENTER_HORIZONTAL),
                (10, 10, 0),
                (fre_sizer, 0, wx.ALIGN_CENTER_HORIZONTAL),
                stretch_spacer,
                (button_sizer, 0, wx.EXPAND | wx.BOTTOM, 10),
            ]
        )
        self.sizer = main_sizer
        self.SetSizerAndFit(main_sizer)
        self.__bind_events()

    def __bind_events(self):
        Publisher.subscribe(self.OnUpdateUI, "Update UI for refine tab")
        Publisher.subscribe(self.OnResetTrackerFiducials, "Reset tracker fiducials")

    def OnUpdateUI(self):
        for m in range(6):
            for n in range(3):
                if m <= 2:
                    value = self.image.GetImageFiducialForUI(m, n)
                else:
                    value = self.tracker.GetTrackerFiducialForUI(m - 3, n)
                self.numctrls_fiducial[m][n].SetValue(value)

        if self.tracker.AreTrackerFiducialsSet() and self.image.AreImageFiducialsSet():
            self.navigation.EstimateTrackerToInVTransformationMatrix(self.tracker, self.image)
            self.navigation.UpdateFiducialRegistrationError(self.tracker, self.image)
            fre, fre_ok = self.navigation.GetFiducialRegistrationError(self.icp)

            self.txtctrl_fre.SetValue(str(round(fre, 2)))
            if fre_ok:
                self.txtctrl_fre.SetBackgroundColour(const.GREEN_COLOR_RGB)
            else:
                self.txtctrl_fre.SetBackgroundColour(const.RED_COLOR_RGB)

    def OnResetTrackerFiducials(self):
        for m in range(3):
            for n in range(3):
                value = self.tracker.GetTrackerFiducialForUI(m, n)
                self.numctrls_fiducial[m + 3][n].SetValue(value)

    def OnBack(self, evt):
        Publisher.sendMessage("Move to tracker page")

    def OnNext(self, evt):
        Publisher.sendMessage("Move to stylus page")

    def OnRefine(self, evt):
        self.icp.RegisterICP(self.navigation, self.tracker)
        if self.icp.use_icp:
            self.OnUpdateUI()


class StylusPage(wx.Panel):
    def __init__(self, parent, nav_hub):
        wx.Panel.__init__(self, parent)
        self.navigation = nav_hub.navigation
        self.tracker = nav_hub.tracker

        border = wx.FlexGridSizer(1, 3, 5)
        self.border = border

        self.done = False

        lbl = wx.StaticText(self, -1, _("Calibrate stylus with head"))
        lbl.SetFont(wx.Font(9, wx.DEFAULT, wx.NORMAL, wx.BOLD))
        self.lbl = lbl
        self.help_img = wx.Image(os.path.join(inv_paths.ICON_DIR, "align.png"), wx.BITMAP_TYPE_ANY)

        # first show help in grayscale. when record successful: make it green to show success
        self.help = wx.StaticBitmap(
            self,
            -1,
            self.help_img.ConvertToGreyscale(),
            (10, 5),
            (self.help_img.GetWidth(), self.help_img.GetHeight()),
        )

        lbl_rec = wx.StaticText(self, -1, _("Point stylus up relative to head, like so:"))
        btn_rec = wx.Button(self, -1, _("Record"))
        btn_rec.SetToolTip("Record stylus orientation relative to head")
        btn_rec.Bind(wx.EVT_BUTTON, self.onRecord)

        self.btn_rec = btn_rec

        self.border.AddMany(
            [
                (lbl, 1, wx.EXPAND | wx.ALL | wx.ALIGN_CENTER_VERTICAL, 2),
                (lbl_rec, 1, wx.EXPAND | wx.ALL | wx.ALIGN_CENTER_VERTICAL, 2),
                (self.help, 0, wx.EXPAND | wx.ALL | wx.ALIGN_CENTER_VERTICAL, 1),
                (btn_rec, 0, wx.EXPAND | wx.ALL | wx.ALIGN_LEFT, 1),
            ]
        )

        back_button = wx.Button(self, label="Back")
        back_button.Bind(wx.EVT_BUTTON, partial(self.OnBack))
        next_button = wx.Button(self, label="Next")
        next_button.Bind(wx.EVT_BUTTON, partial(self.OnNext))

        stretch_spacer = (0, 0, 1)

        bottom_sizer = wx.BoxSizer(wx.HORIZONTAL)
        bottom_sizer.AddMany(
            [
                (back_button, 0, wx.LEFT, 10),
                stretch_spacer,
                (next_button, 0, wx.RIGHT, 10),
            ]
        )
        main_sizer = wx.BoxSizer(wx.VERTICAL)
        main_sizer.AddMany(
            [
                (border, 0, wx.ALIGN_CENTER_HORIZONTAL | wx.ALL, 1),
                stretch_spacer,
                (bottom_sizer, 0, wx.EXPAND | wx.BOTTOM, 10),
            ]
        )

        self.SetSizerAndFit(main_sizer)
        self.Layout()
        self.__bind_events()

    def __bind_events(self):
        pass

    def onRecord(self, evt):
        marker_visibilities, __, coord_raw = self.tracker.GetTrackerCoordinates(
            ref_mode_id=0, n_samples=1
        )

        if marker_visibilities[0] and marker_visibilities[1]:  # if probe and head are visible
            if self.navigation.OnRecordStylusOrientation(coord_raw) and not self.done:
                # if successfully created r_stylus in navigation for the first time: make the illustration green to show success
                self.done = True
                self.help.Destroy()  # show a colored (green) bitmap as opposed to grayscale
                self.help = wx.StaticBitmap(
                    self,
                    -1,
                    self.help_img.ConvertToBitmap(),
                    (10, 5),
                    (self.help_img.GetWidth(), self.help_img.GetHeight()),
                )
                self.border.Insert(
                    2, self.help, 0, wx.EXPAND | wx.ALL | wx.ALIGN_CENTER_VERTICAL, 1
                )
                self.Layout()
        else:
            wx.MessageBox(_("Probe or head not visible to tracker!"), _("InVesalius 3"))

    def OnBack(self, evt):
        Publisher.sendMessage("Move to refine page")

    def OnNext(self, evt):
        Publisher.sendMessage("Move to stimulator page")


class StimulatorPage(wx.Panel):
    def __init__(self, parent, nav_hub):
        wx.Panel.__init__(self, parent)
        self.navigation = nav_hub.navigation

        border = wx.FlexGridSizer(1, 2, 1)
        self.coil_registrations = []

        n_coils_selected = len(self.navigation.coil_registrations)
        lbl = wx.StaticText(
            self,
            -1,
            _(
                f"Ready for navigation with {n_coils_selected} coil{'' if n_coils_selected == 1 else 's'}!"
            ),
        )
        # lbl.SetFont(wx.Font(9, wx.DEFAULT, wx.NORMAL, wx.BOLD))
        self.lbl = lbl
        stretch_spacer = (0, 0, 1)

        btn_edit = wx.Button(self, -1, _("Edit coil registration in Preferences"))
        btn_edit.SetToolTip("Open preferences menu")
        btn_edit.Bind(wx.EVT_BUTTON, self.OnEditPreferences)

        self.cb_probe_only = wx.CheckBox(self, -1, _("EEG / probe only (no coil)"))
        self.cb_probe_only.SetToolTip(_("Allow EEG navigation using only the probe"))
        self.cb_probe_only.SetValue(self.navigation.probe_only)
        self.cb_probe_only.Bind(wx.EVT_CHECKBOX, self.OnProbeOnly)

        back_button = wx.Button(self, label="Back")
        back_button.Bind(wx.EVT_BUTTON, self.OnBack)

        next_button = wx.Button(self, label="Navigation")
        next_button.Bind(wx.EVT_BUTTON, partial(self.OnNext))
        if not self.navigation.CoilSelectionDone():
            self.lbl.SetLabel("Please select a coil registration")
            next_button.Enable(False)
        self.next_button = next_button

        border.AddMany(
            [
                (lbl, 1, wx.EXPAND),
                (btn_edit, 1, wx.EXPAND),
            ]
        )
        bottom_sizer = wx.BoxSizer(wx.HORIZONTAL)
        bottom_sizer.AddMany(
            [
                (back_button, 0, wx.LEFT, 10),
                stretch_spacer,
                (next_button, 0, wx.RIGHT, 10),
            ]
        )

        main_sizer = wx.BoxSizer(wx.VERTICAL)
        main_sizer.AddMany(
            [
                (border, 0, wx.ALIGN_CENTER | wx.TOP, 10),
                stretch_spacer,
                (self.cb_probe_only, 0, wx.ALIGN_CENTER | wx.BOTTOM, 10),
                (bottom_sizer, 0, wx.EXPAND | wx.BOTTOM, 10),
            ]
        )

        self.SetSizerAndFit(main_sizer)
        self.Layout()
        self.__bind_events()

    def __bind_events(self):
        Publisher.subscribe(self.CoilSelectionDone, "Coil selection done")
        Publisher.subscribe(self.OnCloseProject, "Close project data")
        Publisher.subscribe(self.OnCloseProject, "Remove object data")

    def OnCloseProject(self):
        Publisher.sendMessage("Enable start navigation button", enabled=False)

    def CoilSelectionDone(self, done):
        if self.navigation.probe_only:
            self.lbl.SetLabel(_("Ready for navigation (probe-only mode)"))
            self.next_button.Enable(True)
            self.lbl.Show()
            return

        if done:
            n_coils_selected = len(self.navigation.coil_registrations)
            self.lbl.SetLabel(
                f"Ready for navigation with {n_coils_selected} coil{'' if n_coils_selected == 1 else 's'}!"
            )
        else:
            self.lbl.SetLabel("Please select which coil(s) to track")

        self.next_button.Enable(done)
        self.lbl.Show()

    def OnProbeOnly(self, evt):
        enabled = self.cb_probe_only.GetValue()
        self.navigation.SetProbeOnly(enabled)
        self.CoilSelectionDone(self.navigation.CoilSelectionDone())
        Publisher.sendMessage("Probe-only navigation mode changed", enabled=enabled)

    def OnEditPreferences(self, evt):
        Publisher.sendMessage("Open preferences menu", page=3)

    def OnBack(self, evt):
        Publisher.sendMessage("Move to stylus page")

    def OnNext(self, evt):
        Publisher.sendMessage("Open navigation menu")


class NavigationPanel(wx.Panel):
    def __init__(self, parent, nav_hub):
        wx.Panel.__init__(self, parent)

        self.nav_hub = nav_hub
        self.navigation = nav_hub.navigation
        self.tracker = nav_hub.tracker
        self.icp = nav_hub.icp
        self.image = nav_hub.image
        self.pedal_connector = nav_hub.pedal_connector
        self.neuronavigation_api = nav_hub.neuronavigation_api
        self.mep_visualizer = nav_hub.mep_visualizer

        self.__bind_events()

        self.control_panel = ControlPanel(self, nav_hub)
        self.marker_panel = MarkersPanel(self, nav_hub)

        top_sizer = wx.BoxSizer(wx.HORIZONTAL)
        top_sizer.Add(self.marker_panel, 1, wx.GROW | wx.EXPAND)

        main_sizer = wx.BoxSizer(wx.VERTICAL)
        main_sizer.AddMany(
            [
                (top_sizer, 1, wx.EXPAND | wx.GROW),
                (self.control_panel, 0, wx.EXPAND | wx.TOP, 5),
            ]
        )
        self.sizer = main_sizer
        self.SetSizerAndFit(main_sizer)
        self.Layout()
        self.Update()

    def __bind_events(self):
        Publisher.subscribe(self.OnCloseProject, "Close project data")
        Publisher.subscribe(self.OnUpdateNavigationPanel, "Update navigation panel")

    def OnUpdateNavigationPanel(self):
        self.sizer.Fit(self)
        if self.GetParent().IsExpanded():
            self.GetParent().Fit()

    def OnCloseProject(self):
        self.tracker.ResetTrackerFiducials()
        self.image.ResetImageFiducials()

        Publisher.sendMessage("Disconnect tracker")
        Publisher.sendMessage("Delete all markers")
        Publisher.sendMessage("Update marker offset state", create=False)
        Publisher.sendMessage("Remove tracts")
        Publisher.sendMessage("Disable style", style=const.SLICE_STATE_CROSS)
        # TODO: Reset camera initial focus
        Publisher.sendMessage("Reset cam clipping range")
        self.navigation.StopNavigation()
        self.navigation.__init__(
            pedal_connector=self.pedal_connector, neuronavigation_api=self.neuronavigation_api
        )
        self.tracker.__init__()
        self.icp.__init__()


class RobotButtonsPanel(wx.Panel):
    """Panel containing robot control buttons (Track Target, Move Away, Free Drive, Reset Errors).

    This panel manages its own state by subscribing to relevant Publisher messages,
    making it self-contained and reusable.
    """

    def __init__(self, parent, robot, navigation, show_label=False):
        wx.Panel.__init__(self, parent)

        self.robot = robot
        self.navigation = navigation

        # State variables (maintained via Publisher subscriptions)
        self.nav_status = False
        self.target_selected = self.robot.target is not None
        self.target_mode = self.robot.target is not None

        # Constants
        ICON_SIZE = (48, 48)
        GREY_COLOR = (217, 217, 217)
        self.GREY_COLOR = GREY_COLOR
        self.RED_COLOR = const.RED_COLOR_RGB
        self.GREEN_COLOR = const.GREEN_COLOR_RGB

        # Toggle button for tracking target with robot during navigation
        tooltip = _("Track target with robot")
        BMP_TRACK_TARGET = wx.Bitmap(
            str(inv_paths.ICON_DIR.joinpath("robot_track_target.png")), wx.BITMAP_TYPE_PNG
        )
        robot_track_target_button = wx.ToggleButton(
            self, -1, "", style=pbtn.PB_STYLE_SQUARE, size=ICON_SIZE
        )
        robot_track_target_button.SetBackgroundColour(GREY_COLOR)
        robot_track_target_button.SetBitmap(BMP_TRACK_TARGET)
        robot_track_target_button.SetToolTip(tooltip)
        robot_track_target_button.SetValue(False)
        robot_track_target_button.Enable(False)
        robot_track_target_button.Bind(
            wx.EVT_TOGGLEBUTTON,
            partial(self.OnRobotTrackTargetButton, ctrl=robot_track_target_button),
        )
        self.robot_track_target_button = robot_track_target_button

        # Toggle button for moving robot away from head
        tooltip = _("Move robot away from head")
        BMP_ENABLE_MOVE_AWAY = wx.Bitmap(
            str(inv_paths.ICON_DIR.joinpath("robot_move_away.png")), wx.BITMAP_TYPE_PNG
        )
        robot_move_away_button = wx.ToggleButton(
            self, -1, "", style=pbtn.PB_STYLE_SQUARE, size=ICON_SIZE
        )
        robot_move_away_button.SetBackgroundColour(GREY_COLOR)
        robot_move_away_button.SetBitmap(BMP_ENABLE_MOVE_AWAY)
        robot_move_away_button.SetToolTip(tooltip)
        robot_move_away_button.SetValue(False)
        robot_move_away_button.Enable(False)
        robot_move_away_button.Bind(
            wx.EVT_TOGGLEBUTTON, partial(self.OnRobotMoveAwayButton, ctrl=robot_move_away_button)
        )
        self.robot_move_away_button = robot_move_away_button

        # Toggle button for enable/disable free drive robot mode
        tooltip = _("Free drive robot")
        BMP_FREE_DRIVE = wx.Bitmap(
            str(inv_paths.ICON_DIR.joinpath("robot_free_drive.png")), wx.BITMAP_TYPE_PNG
        )
        robot_free_drive_button = wx.ToggleButton(
            self, -1, "", style=pbtn.PB_STYLE_SQUARE, size=ICON_SIZE
        )
        robot_free_drive_button.SetBackgroundColour(GREY_COLOR)
        robot_free_drive_button.SetBitmap(BMP_FREE_DRIVE)
        robot_free_drive_button.SetToolTip(tooltip)
        robot_free_drive_button.SetValue(False)
        robot_free_drive_button.Enable(False)
        robot_free_drive_button.Bind(
            wx.EVT_TOGGLEBUTTON,
            partial(self.OnRobotFreeDriveButton, ctrl=robot_free_drive_button),
        )
        self.robot_free_drive_button = robot_free_drive_button

        # Toggle button for reset error from robot
        tooltip = _("Reset robot errors")
        BMP_RESET_ERRORS = wx.Bitmap(
            str(inv_paths.ICON_DIR.joinpath("robot_clear_errors.png")), wx.BITMAP_TYPE_PNG
        )
        robot_reset_errors_button = wx.ToggleButton(
            self, -1, "", style=pbtn.PB_STYLE_SQUARE, size=ICON_SIZE
        )
        robot_reset_errors_button.SetBackgroundColour(GREY_COLOR)
        robot_reset_errors_button.SetBitmap(BMP_RESET_ERRORS)
        robot_reset_errors_button.SetToolTip(tooltip)
        robot_reset_errors_button.SetValue(False)
        robot_reset_errors_button.Enable(False)
        robot_reset_errors_button.Bind(
            wx.EVT_TOGGLEBUTTON,
            partial(self.OnRobotResetErrorsButton, ctrl=robot_reset_errors_button),
        )
        self.robot_reset_errors_button = robot_reset_errors_button

        # Sizer
        buttons_sizer = wx.FlexGridSizer(4, 5, 5)
        buttons_sizer.AddMany(
            [
                (robot_track_target_button),
                (robot_move_away_button),
                (robot_free_drive_button),
                (robot_reset_errors_button),
            ]
        )

        label_text = f"Robot {self.robot.robot_id}"
        if getattr(self.robot, "coil_name", None):
            label_text += f" - {self.robot.coil_name}"

        self.label = wx.StaticText(self, -1, label_text)
        font = self.label.GetFont()
        font.SetWeight(wx.FONTWEIGHT_BOLD)
        self.label.SetFont(font)

        if not show_label:
            self.label.Hide()

        main_sizer = wx.BoxSizer(wx.VERTICAL)
        main_sizer.Add(self.label, 0, wx.ALIGN_CENTER_HORIZONTAL | wx.BOTTOM, 5)
        main_sizer.Add(buttons_sizer, 0, wx.ALIGN_CENTER_HORIZONTAL)

        self.SetSizer(main_sizer)

        self.__bind_events()

    def ShowLabel(self, show=True):
        self.label.Show(show)
        self.Layout()

    def __bind_events(self):
        # State tracking subscriptions
        Publisher.subscribe(self.OnNavigationStatus, "Navigation status")
        Publisher.subscribe(self.OnSetTarget, "Set target")
        Publisher.subscribe(self.OnUnsetTarget, "Unset target")
        Publisher.subscribe(self.SetTargetMode, "Set target mode")

        # Robot button control subscriptions
        Publisher.subscribe(self.UpdateRobotButtons, "Update robot buttons")
        Publisher.subscribe(self.PressRobotTrackTargetButton, "Press robot button")
        Publisher.subscribe(self.EnableRobotTrackTargetButton, "Enable robot button")
        Publisher.subscribe(self.PressRobotMoveAwayButton, "Press move away button")
        Publisher.subscribe(self.OnEnableRobotButtons, "Enable robot")
        Publisher.subscribe(self.UpdateRobotButtons, "Robot transformation matrix set")

    # Toggle Button Helpers
    def UpdateToggleButton(self, ctrl, state=None):
        if state is None:
            state = ctrl.GetValue()
        ctrl.SetValue(state)
        if state:
            ctrl.SetBackgroundColour(self.GREEN_COLOR)
        else:
            ctrl.SetBackgroundColour(self.RED_COLOR)

    def EnableToggleButton(self, ctrl, state):
        ctrl.Enable(state)
        if not state:
            ctrl.SetBackgroundColour(self.GREY_COLOR)

    # State tracking handlers
    def OnNavigationStatus(self, nav_status, vis_status):
        self.nav_status = nav_status
        self.UpdateRobotButtons()

    def OnSetTarget(self, marker):
        if marker.coil_name != self.robot.GetCoilName():
            return
        self.target_selected = True
        self.UpdateRobotButtons()

    def OnUnsetTarget(self, marker):
        self.UpdateRobotButtons()

    def SetTargetMode(self, enabled=False):
        self.target_mode = enabled
        self.robot.SetObjective(RobotObjective.NONE)
        self.UpdateRobotButtons()

    # Robot button state management
    def UpdateRobotButtons(self):
        # Enable 'track target' robot button if:
        #
        #   - Navigation is on
        #   - Target is set
        #   - Target mode is on
        #   - Robot is connected
        #   - Robot tracking registration is available
        #   - The name of the coil attached to robot is being tracked
        robot_coil = self.robot.GetCoilName()
        label_text = f"Robot {self.robot.robot_id}"
        if robot_coil is not None:
            label_text += f" - {robot_coil}"
        if self.label.GetLabel() != label_text:
            self.label.SetLabel(label_text)
            self.Layout()
        coil_check = robot_coil in self.navigation.coil_registrations
        self.target_selected = self.robot.target is not None

        track_target_button_enabled = (
            self.nav_status
            and self.target_selected
            and self.target_mode
            and self.robot.IsReady()
            and coil_check
        )

        if not track_target_button_enabled and self.robot_track_target_button.GetValue():
            self.robot_track_target_button.SetValue(False)
            self.OnRobotTrackTargetButton()

        self.EnableRobotTrackTargetButton(enabled=track_target_button_enabled)

        robot_connected = self.robot.IsConnected()

        # Enable 'move away' robot button if robot is connected.
        self.EnableRobotMoveAwayButton(enabled=robot_connected)

        # Enable 'free drive' robot button if robot is connected.
        self.EnableRobotFreeDriveButton(enabled=robot_connected)

        # Enable 'reset errors' robot button if robot is connected.
        self.EnableRobotResetErrorsButton(enabled=robot_connected)

    def OnEnableRobotButtons(self, enabled=False, robot_id=None):
        self.UpdateRobotButtons()

    # 'Track target with robot' button
    def EnableRobotTrackTargetButton(self, enabled=False, robot_id=None):
        if robot_id is not None and robot_id != self.robot.robot_id:
            return
        self.UpdateToggleButton(self.robot_track_target_button)
        self.EnableToggleButton(self.robot_track_target_button, enabled)

    def PressRobotTrackTargetButton(self, pressed, robot_id=None):
        if robot_id is not None and robot_id != self.robot.robot_id:
            return
        if pressed:
            if not self.robot_track_target_button.IsEnabled():
                return
        self.UpdateToggleButton(self.robot_track_target_button, pressed)
        self.OnRobotTrackTargetButton()

    def OnRobotTrackTargetButton(self, evt=None, ctrl=None):
        self.UpdateToggleButton(self.robot_track_target_button)
        pressed = self.robot_track_target_button.GetValue()
        Publisher.sendMessage("Robot tracking status", status=pressed, robot_id=self.robot.robot_id)
        if pressed:
            self.robot.SetObjective(RobotObjective.TRACK_TARGET)
        else:
            # If 'Robot' button is unpressed, set robot objective to NONE, but do not override
            # objective set by another button; hence this check.
            if self.robot.objective == RobotObjective.TRACK_TARGET:
                self.robot.SetObjective(RobotObjective.NONE)

    # 'Move away' button
    def EnableRobotMoveAwayButton(self, enabled=False):
        self.UpdateToggleButton(self.robot_move_away_button)
        self.EnableToggleButton(self.robot_move_away_button, enabled)

    def PressRobotMoveAwayButton(self, pressed, robot_id=None):
        if robot_id is not None and robot_id != self.robot.robot_id:
            return
        self.UpdateToggleButton(self.robot_move_away_button, pressed)
        self.OnRobotMoveAwayButton()

    def OnRobotMoveAwayButton(self, evt=None, ctrl=None):
        self.UpdateToggleButton(self.robot_move_away_button)
        pressed = self.robot_move_away_button.GetValue()
        if pressed:
            self.robot.SetObjective(RobotObjective.MOVE_AWAY_FROM_HEAD)
        else:
            # If 'Move away' button is unpressed, set robot objective to NONE, but do not override
            # objective set by another button; hence this check.
            if self.robot.objective == RobotObjective.MOVE_AWAY_FROM_HEAD:
                self.robot.SetObjective(RobotObjective.NONE)

    # 'Free drive' button
    def EnableRobotFreeDriveButton(self, enabled=False):
        self.UpdateToggleButton(self.robot_free_drive_button)
        self.EnableToggleButton(self.robot_free_drive_button, enabled)

    def OnRobotFreeDriveButton(self, evt=None, ctrl=None):
        self.UpdateToggleButton(self.robot_free_drive_button)
        pressed = self.robot_free_drive_button.GetValue()
        self.robot.SetFreeDrive(pressed)

    # 'Reset errors robot' button
    def EnableRobotResetErrorsButton(self, enabled=False):
        self.UpdateToggleButton(self.robot_reset_errors_button)
        self.EnableToggleButton(self.robot_reset_errors_button, enabled)

    def OnRobotResetErrorsButton(self, evt=None, ctrl=None):
        self.UpdateToggleButton(self.robot_reset_errors_button)
        pressed = self.robot_reset_errors_button.GetValue()
        if pressed:
            self.robot.ResetErrors()
            self.UpdateToggleButton(self.robot_reset_errors_button, False)


class ControlPanel(wx.Panel):
    def __init__(self, parent, nav_hub):
        wx.Panel.__init__(self, parent)

        self.navigation = nav_hub.navigation
        self.markers = nav_hub.markers
        self.tracker = nav_hub.tracker
        self.robots = nav_hub.robots
        self.icp = nav_hub.icp
        self.image = nav_hub.image
        self.mep_visualizer = nav_hub.mep_visualizer
        self.eeg_electrodes = nav_hub.eeg_electrodes

        self.nav_status = False

        self.navigation_status = False

        self.target_selected = False

        scroll_panel_size = wx.Size(-1, 150) if sys.platform != "win32" else wx.Size(-1, 230)
        scroll_panel = scrolled.ScrolledPanel(self, -1, size=scroll_panel_size)
        scroll_panel.SetupScrolling(scroll_x=False, scroll_y=True)
        self.scroll_panel = scroll_panel

        # Toggle button for neuronavigation
        tooltip = _("Start navigation")
        btn_nav = wx.ToggleButton(self, -1, _("Start navigation"), size=wx.Size(215, -1))
        btn_nav.SetFont(wx.Font(9, wx.DEFAULT, wx.NORMAL, wx.BOLD))
        btn_nav.SetToolTip(tooltip)
        self.btn_nav = btn_nav
        self.btn_nav.Bind(
            wx.EVT_TOGGLEBUTTON, partial(self.OnStartNavigationButton, btn_nav=self.btn_nav)
        )

        # Constants for bitmap parent toggle button
        ICON_SIZE = (48, 48)
        RED_COLOR = const.RED_COLOR_RGB
        self.RED_COLOR = RED_COLOR
        GREEN_COLOR = const.GREEN_COLOR_RGB
        self.GREEN_COLOR = GREEN_COLOR
        GREY_COLOR = (217, 217, 217)
        self.GREY_COLOR = GREY_COLOR

        # Toggle Button for Tractography
        tooltip = _("Control Tractography")
        BMP_TRACT = wx.Bitmap(str(inv_paths.ICON_DIR.joinpath("tract.png")), wx.BITMAP_TYPE_PNG)
        tractography_checkbox = wx.ToggleButton(
            scroll_panel, -1, "", style=pbtn.PB_STYLE_SQUARE, size=ICON_SIZE
        )
        tractography_checkbox.SetBackgroundColour(GREY_COLOR)
        tractography_checkbox.SetBitmap(BMP_TRACT)
        tractography_checkbox.SetValue(False)
        tractography_checkbox.Enable(False)
        tractography_checkbox.SetToolTip(tooltip)
        tractography_checkbox.Bind(
            wx.EVT_TOGGLEBUTTON, partial(self.OnTractographyCheckbox, ctrl=tractography_checkbox)
        )
        self.tractography_checkbox = tractography_checkbox

        # Toggle button to track the coil
        tooltip = _("Track coil")
        BMP_TRACK = wx.Bitmap(str(inv_paths.ICON_DIR.joinpath("coil.png")), wx.BITMAP_TYPE_PNG)
        track_object_button = wx.ToggleButton(
            scroll_panel, -1, "", style=pbtn.PB_STYLE_SQUARE, size=ICON_SIZE
        )
        track_object_button.SetBackgroundColour(GREY_COLOR)
        track_object_button.SetBitmap(BMP_TRACK)
        track_object_button.Enable(True)
        track_object_button.SetValue(False)
        track_object_button.SetToolTip(tooltip)
        track_object_button.Bind(wx.EVT_TOGGLEBUTTON, self.OnTrackObjectButton)
        self.track_object_button = track_object_button
        self._track_object_enabled = True

        # Toggle button for allowing triggering only if coil is at target
        tooltip = _("Allow triggering only if the coil is at the target")
        BMP_LOCK = wx.Bitmap(
            str(inv_paths.ICON_DIR.joinpath("lock_to_target.png")), wx.BITMAP_TYPE_PNG
        )
        lock_to_target_button = wx.ToggleButton(
            scroll_panel, -1, "", style=pbtn.PB_STYLE_SQUARE, size=ICON_SIZE
        )
        lock_to_target_button.SetBackgroundColour(GREY_COLOR)
        lock_to_target_button.SetBitmap(BMP_LOCK)
        lock_to_target_button.SetValue(False)
        lock_to_target_button.Enable(False)
        lock_to_target_button.Bind(
            wx.EVT_TOGGLEBUTTON, partial(self.OnLockToTargetButton, ctrl=lock_to_target_button)
        )
        lock_to_target_button.SetToolTip(tooltip)
        self.lock_to_target_button = lock_to_target_button

        # Toggle button for showing coil during navigation
        tooltip = _("Show coil")
        BMP_SHOW_COIL = wx.Bitmap(
            str(inv_paths.ICON_DIR.joinpath("coil_eye.png")), wx.BITMAP_TYPE_PNG
        )
        show_coil_button = wx.ToggleButton(
            scroll_panel, -1, "", style=pbtn.PB_STYLE_SQUARE, size=ICON_SIZE
        )
        show_coil_button.SetBackgroundColour(GREY_COLOR)
        show_coil_button.SetBitmap(BMP_SHOW_COIL)
        show_coil_button.SetToolTip(tooltip)
        show_coil_button.SetValue(False)
        show_coil_button.Enable(True)
        show_coil_button.Bind(wx.EVT_TOGGLEBUTTON, self.OnShowCoil)
        show_coil_button.Bind(wx.EVT_RIGHT_DOWN, self.ShowCoilChoice)
        self.show_coil_button = show_coil_button

        # Toggle button for showing probe during navigation
        tooltip = _("Show probe")
        BMP_SHOW_PROBE = wx.Bitmap(
            str(inv_paths.ICON_DIR.joinpath("stylus_eye.png")), wx.BITMAP_TYPE_PNG
        )
        show_probe_button = wx.ToggleButton(
            scroll_panel, -1, "", style=pbtn.PB_STYLE_SQUARE, size=ICON_SIZE
        )
        show_probe_button.SetBackgroundColour(GREY_COLOR)
        show_probe_button.SetBitmap(BMP_SHOW_PROBE)
        show_probe_button.SetToolTip(tooltip)
        show_probe_button.Enable(True)
        self.UpdateToggleButton(show_probe_button, False)  # the probe is hidden at start
        show_probe_button.Bind(wx.EVT_TOGGLEBUTTON, self.OnShowProbe)
        self.show_probe_button = show_probe_button

        # Toggle button for digitizing EEG electrodes with the probe.
        tooltip = _("Enable digitization of EEG electrodes with the probe")
        BMP_SHOW_PROBE = wx.Bitmap(
            str(inv_paths.ICON_DIR.joinpath("brain_eeg.png")), wx.BITMAP_TYPE_PNG
        )
        eeg_registration_button = wx.ToggleButton(
            scroll_panel, -1, "", style=pbtn.PB_STYLE_SQUARE, size=ICON_SIZE
        )
        eeg_registration_button.SetBackgroundColour(RED_COLOR)
        eeg_registration_button.SetBitmap(BMP_SHOW_PROBE)
        eeg_registration_button.SetValue(self.eeg_electrodes.registration_active)
        eeg_registration_button.SetToolTip(tooltip)
        eeg_registration_button.Bind(wx.EVT_TOGGLEBUTTON, self.OnEEGRegistrationButton)
        self.eeg_registration_button = eeg_registration_button

        # Toggle Button to use serial port to trigger pulse signal and create markers
        tooltip = _("Enable serial port communication to trigger pulse and create markers")
        BMP_PORT = wx.Bitmap(str(inv_paths.ICON_DIR.joinpath("wave.png")), wx.BITMAP_TYPE_PNG)
        checkbox_serial_port = wx.ToggleButton(
            scroll_panel, -1, "", style=pbtn.PB_STYLE_SQUARE, size=ICON_SIZE
        )
        checkbox_serial_port.SetBackgroundColour(RED_COLOR)
        checkbox_serial_port.SetBitmap(BMP_PORT)
        checkbox_serial_port.SetToolTip(tooltip)
        checkbox_serial_port.SetValue(False)
        checkbox_serial_port.Bind(
            wx.EVT_TOGGLEBUTTON, partial(self.OnEnableSerialPort, ctrl=checkbox_serial_port)
        )
        self.checkbox_serial_port = checkbox_serial_port

        # Toggle Button for Efield
        tooltip = _("Control E-Field")
        BMP_FIELD = wx.Bitmap(str(inv_paths.ICON_DIR.joinpath("field.png")), wx.BITMAP_TYPE_PNG)
        efield_checkbox = wx.ToggleButton(
            scroll_panel, -1, "", style=pbtn.PB_STYLE_SQUARE, size=ICON_SIZE
        )
        efield_checkbox.SetBackgroundColour(GREY_COLOR)
        efield_checkbox.SetBitmap(BMP_FIELD)
        efield_checkbox.SetValue(False)
        efield_checkbox.Enable(False)
        efield_checkbox.Bind(
            wx.EVT_TOGGLEBUTTON, partial(self.OnEfieldCheckbox, ctrl=efield_checkbox)
        )
        efield_checkbox.SetToolTip(tooltip)
        self.efield_checkbox = efield_checkbox

        # Toggle Button for Target Mode
        tooltip = _("Target mode")
        BMP_TARGET = wx.Bitmap(str(inv_paths.ICON_DIR.joinpath("target.png")), wx.BITMAP_TYPE_PNG)
        target_mode_button = wx.ToggleButton(
            scroll_panel, -1, "", style=pbtn.PB_STYLE_SQUARE, size=ICON_SIZE
        )
        target_mode_button.SetBackgroundColour(GREY_COLOR)
        target_mode_button.SetBitmap(BMP_TARGET)
        target_mode_button.SetValue(False)
        target_mode_button.Enable(False)
        target_mode_button.Bind(wx.EVT_TOGGLEBUTTON, partial(self.OnTargetButton))
        target_mode_button.SetToolTip(tooltip)
        self.target_mode_button = target_mode_button
        self.UpdateTargetButton()

        # Initially this is a visual mirror of the primary navigation scene.
        tooltip = _("Dual navigation view")
        BMP_DUAL_NAVIGATION = wx.Bitmap(
            str(inv_paths.ICON_DIR.joinpath("multi_target.png")), wx.BITMAP_TYPE_PNG
        )
        dual_navigation_button = wx.ToggleButton(
            scroll_panel, -1, "", style=pbtn.PB_STYLE_SQUARE, size=ICON_SIZE
        )
        dual_navigation_button.SetBitmap(BMP_DUAL_NAVIGATION)
        dual_navigation_button.SetToolTip(tooltip)
        dual_navigation_button.Bind(wx.EVT_TOGGLEBUTTON, self.OnDualNavigation)
        self.dual_navigation_button = dual_navigation_button
        self.UpdateToggleButton(dual_navigation_button, self.navigation.dual_navigation)
        self.UpdateDualNavigationButton()

        # Robot buttons panels
        self.robot_panels = {}
        self.robots_sizer = wx.BoxSizer(wx.VERTICAL)

        # Toggle button for displaying TMS motor mapping on brain
        tooltip = _("Show TMS motor mapping on brain")
        BMP_MOTOR_MAP = wx.Bitmap(
            str(inv_paths.ICON_DIR.joinpath("brain_eye.png")), wx.BITMAP_TYPE_PNG
        )
        show_motor_map_button = wx.ToggleButton(
            scroll_panel, -1, "", style=pbtn.PB_STYLE_SQUARE, size=ICON_SIZE
        )
        show_motor_map_button.SetBackgroundColour(GREY_COLOR)
        show_motor_map_button.SetBitmap(BMP_MOTOR_MAP)
        show_motor_map_button.SetToolTip(tooltip)
        show_motor_map_button.SetValue(False)
        show_motor_map_button.Enable(True)

        show_motor_map_button.Bind(
            wx.EVT_TOGGLEBUTTON, partial(self.OnShowMotorMapButton, ctrl=show_motor_map_button)
        )
        self.show_motor_map_button = show_motor_map_button

        # Sizers
        start_navigation_button_sizer = wx.BoxSizer(wx.VERTICAL)
        start_navigation_button_sizer.AddMany(
            [
                (btn_nav, 0, wx.ALIGN_CENTER_HORIZONTAL | wx.RIGHT, 15),
            ]
        )

        navigation_buttons_sizer = wx.FlexGridSizer(4, 5, 5)
        navigation_buttons_sizer.AddMany(
            [
                (tractography_checkbox),
                (target_mode_button),
                (track_object_button),
                (checkbox_serial_port),
                (efield_checkbox),
                (lock_to_target_button),
                (show_coil_button),
                (show_probe_button),
                (eeg_registration_button),
                (show_motor_map_button),
                (dual_navigation_button),
            ]
        )

        scroll_sizer = wx.BoxSizer(wx.VERTICAL)
        scroll_sizer.Add(navigation_buttons_sizer, 0, wx.ALIGN_CENTER_HORIZONTAL | wx.ALL, 10)
        scroll_sizer.Add(self.robots_sizer, 0, wx.ALIGN_CENTER_HORIZONTAL | wx.BOTTOM, 10)
        scroll_panel.SetSizer(scroll_sizer)

        main_sizer = wx.BoxSizer(wx.VERTICAL)
        main_sizer.AddMany(
            [
                (start_navigation_button_sizer, 0, wx.EXPAND | wx.ALL, 10),
                (scroll_panel, 0, wx.EXPAND),
            ]
        )

        self.sizer = main_sizer
        self.SetSizerAndFit(main_sizer)

        self.__bind_events()
        self.Update()
        self.LoadConfig()

    def __bind_events(self):
        Publisher.subscribe(self.OnStartNavigation, "Start navigation")
        Publisher.subscribe(self.OnStopNavigation, "Stop navigation")
        Publisher.subscribe(self.PressStartNavigationButton, "Press start navigation button")
        Publisher.subscribe(self.OnCheckStatus, "Navigation status")
        Publisher.subscribe(self.SetTarget, "Set target")
        Publisher.subscribe(self.UnsetTarget, "Unset target")
        Publisher.subscribe(self.UpdateNavigationStatus, "Navigation status")

        Publisher.subscribe(self.OnRobotAdded, "Robot added")

        Publisher.subscribe(self.UpdateTractsVisualization, "Update tracts visualization")

        # Externally press/unpress and enable/disable buttons.
        Publisher.subscribe(self.PressShowProbeButton, "Press show-probe button")
        Publisher.subscribe(self.OnEEGRegistrationModeChanged, "EEG registration mode changed")
        Publisher.subscribe(self.OnCreateEEGElectrode, "Create EEG electrode")

        Publisher.subscribe(self.OnCoilSelectionDone, "Coil selection done")
        Publisher.subscribe(self.OnDualNavigationChanged, "Dual navigation changed")
        Publisher.subscribe(self.OnMainCoilChanged, "Main coil changed")
        Publisher.subscribe(
            self.OnProbeOnlyNavigationModeChanged, "Probe-only navigation mode changed"
        )

        Publisher.subscribe(self.PressShowCoilButton, "Press show-coil button")
        Publisher.subscribe(self.EnableShowCoilButton, "Enable show-coil button")

        Publisher.subscribe(self.PressTrackObjectButton, "Press track object button")
        Publisher.subscribe(self.EnableTrackObjectButton, "Enable track object button")

        Publisher.subscribe(self.ShowTargetButton, "Show target button")
        Publisher.subscribe(self.HideTargetButton, "Hide target button")
        Publisher.subscribe(self.PressTargetModeButton, "Press target mode button")

        Publisher.subscribe(self.PressMotorMapButton, "Press motor map button")
        Publisher.subscribe(self.EnableMotorMapButton, "Enable motor map button")

        # Conditions for enabling 'target mode' button:
        Publisher.subscribe(self.TrackObject, "Track object")

        # Tractography
        Publisher.subscribe(self.UpdateTrekkerObject, "Update Trekker object")
        Publisher.subscribe(self.UpdateNumTracts, "Update number of tracts")
        Publisher.subscribe(self.UpdateSeedOffset, "Update seed offset")
        Publisher.subscribe(self.UpdateSeedRadius, "Update seed radius")
        Publisher.subscribe(self.UpdateNumberThreads, "Update number of threads")
        Publisher.subscribe(self.UpdateTractsVisualization, "Update tracts visualization")
        Publisher.subscribe(self.UpdatePeelVisualization, "Update peel visualization")
        Publisher.subscribe(self.UpdateEfieldVisualization, "Update e-field visualization")
        Publisher.subscribe(self.EnableACT, "Enable ACT")
        Publisher.subscribe(self.UpdateACTData, "Update ACT data")

    def LoadConfig(self):
        session = ses.Session()
        state = session.GetConfig("navigation", {})
        track_coil = state.get("track_coil", False)
        self.PressTrackObjectButton(track_coil)
        self.UpdateToggleButton(
            self.dual_navigation_button,
            self.navigation.dual_navigation and self.navigation.CanUseDualNavigation(),
        )
        self.UpdateDualNavigationButton()

    # Toggle Button Helpers
    def UpdateToggleButton(self, ctrl, state=None):
        # Changes background colour based on current state of toggle button if state is not set,
        # otherwise, uses state to set value.
        if state is None:
            state = ctrl.GetValue()

        ctrl.SetValue(state)

        if state:
            ctrl.SetBackgroundColour(self.GREEN_COLOR)
        else:
            ctrl.SetBackgroundColour(self.RED_COLOR)

    def EnableToggleButton(self, ctrl, state):
        # Always call ctrl.Enable(state) — on Windows, SetBackgroundColour/SetValue
        # can silently re-enable a disabled native ToggleButton, so we must ensure
        # Enable() is called even if the internal flag hasn't changed.
        ctrl.Enable(state)
        if not state:
            ctrl.SetBackgroundColour(self.GREY_COLOR)

    # Navigation
    def OnStartNavigation(self):
        if not self.tracker.AreTrackerFiducialsSet() or not self.image.AreImageFiducialsSet():
            wx.MessageBox(_("Invalid fiducials, select all coordinates."), _("InVesalius 3"))

        elif not self.tracker.IsTrackerInitialized():
            dlg.ShowNavigationTrackerWarning(0, "choose")

        else:
            # Prepare GUI for navigation.
            Publisher.sendMessage("Enable style", style=const.STATE_NAVIGATION)
            Publisher.sendMessage("Hide current mask")

            self.navigation.EstimateTrackerToInVTransformationMatrix(self.tracker, self.image)
            self.navigation.StartNavigation(
                self.tracker, self.icp, target_provider=self.markers.GetDebugTargetPoses
            )

            # Ensure that the target is sent to robot when navigation starts.
            self.robots.SendTargetToAll()

    def PressStartNavigationButton(self, pressed):
        self.btn_nav.SetValue(pressed)
        self.OnStartNavigationButton(evt=None, btn_nav=self.btn_nav)

    def OnStartNavigationButton(self, evt, btn_nav):
        nav_id = btn_nav.GetValue()
        if not nav_id:
            wx.CallAfter(Publisher.sendMessage, "Stop navigation")
        else:
            Publisher.sendMessage("Start navigation")
            if not self.nav_status:
                btn_nav.SetValue(False)

    def OnStopNavigation(self):
        Publisher.sendMessage("Disable style", style=const.STATE_NAVIGATION)

        # Set robot objective to NONE when stopping navigation.
        self.robots.SetNoneObjectiveToAll()

        self.navigation.StopNavigation()

    def UnsetTarget(self, marker):
        self.target_selected = any(m.is_target for m in self.markers.list)
        self.UpdateTargetButton()

    def SetTarget(self, marker):
        self.navigation.SetTarget(marker)

        self.EnableToggleButton(self.lock_to_target_button, 1)
        self.UpdateToggleButton(self.lock_to_target_button, True)
        self.navigation.SetLockToTarget(True)

        self.target_selected = True
        self.UpdateTargetButton()

    def UpdateNavigationStatus(self, nav_status, vis_status):
        if not nav_status:
            self.nav_status = False
            self.current_orientation = None, None, None
        else:
            self.nav_status = True
        self.btn_nav.SetValue(nav_status)
        label = _("Stop navigation") if nav_status else _("Start navigation")
        self.btn_nav.SetToolTip(label)
        self.btn_nav.SetLabelText(label)

    def OnCheckStatus(self, nav_status, vis_status):
        if nav_status:
            self.UpdateToggleButton(self.checkbox_serial_port)
            self.EnableToggleButton(self.checkbox_serial_port, 0)
        else:
            self.EnableToggleButton(self.checkbox_serial_port, 1)
            self.UpdateToggleButton(self.checkbox_serial_port)

    def OnCoilSelectionDone(self, done):
        if self.navigation.probe_only:
            self.UpdateDualNavigationButton()
            return

        self.PressTrackObjectButton(done)
        self.PressShowCoilButton(pressed=done)
        self.UpdateDualNavigationButton()

    def UpdateDualNavigationButton(self):
        enabled = self.navigation.CanUseDualNavigation()
        if not enabled and self.navigation.dual_navigation:
            self.navigation.SetDualNavigation(False)
            return
        self.UpdateToggleButton(self.dual_navigation_button, self.navigation.dual_navigation)
        self.EnableToggleButton(self.dual_navigation_button, enabled)

    def OnDualNavigation(self, evt=None):
        if self.nav_status:
            self.OnStopNavigation()
        enabled = self.dual_navigation_button.GetValue()
        coil_names = None
        if enabled and len(self.navigation.coil_registrations) > 2:
            coil_names = self._ChooseDualNavigationCoils()
            if coil_names is None:
                self.OnDualNavigationChanged(
                    enabled=self.navigation.dual_navigation,
                    coil_names=self.navigation.dual_navigation_coils,
                )
                return
        if enabled:
            self._EnableDualNavigation(coil_names)
        else:
            self.navigation.SetDualNavigation(False, coil_names=coil_names)

    def _EnableDualNavigation(self, coil_names):
        parent = wx.GetTopLevelParent(self)
        progress_dialog = wx.ProgressDialog(
            _("Dual navigation"),
            _("Preparing dual navigation..."),
            maximum=100,
            parent=parent,
            style=wx.PD_APP_MODAL | wx.PD_SMOOTH,
        )
        try:
            progress_dialog.CenterOnParent()
            progress_dialog.Pulse()
            # Paint the dialog before creating the secondary VTK scene.
            wx.SafeYield()
            self.navigation.SetDualNavigation(True, coil_names=coil_names)
        finally:
            progress_dialog.Destroy()

    def _ChooseDualNavigationCoils(self):
        coil_names = list(self.navigation.coil_registrations)
        selected_coils = self.navigation.dual_navigation_coils

        left_dialog = wx.SingleChoiceDialog(
            self,
            _("Select the coil for the left navigation scene"),
            _("Dual navigation"),
            coil_names,
        )
        preferred_left = selected_coils[0] if selected_coils else self.navigation.main_coil
        if preferred_left in coil_names:
            left_dialog.SetSelection(coil_names.index(preferred_left))
        else:
            left_dialog.SetSelection(0)
        try:
            if left_dialog.ShowModal() != wx.ID_OK:
                return None
            left_coil = left_dialog.GetStringSelection()
        finally:
            left_dialog.Destroy()

        right_choices = [name for name in coil_names if name != left_coil]
        right_dialog = wx.SingleChoiceDialog(
            self,
            _("Select the coil for the right navigation scene"),
            _("Dual navigation"),
            right_choices,
        )
        preferred_right = selected_coils[1] if len(selected_coils) > 1 else None
        if preferred_right in right_choices:
            right_dialog.SetSelection(right_choices.index(preferred_right))
        else:
            right_dialog.SetSelection(0)
        try:
            if right_dialog.ShowModal() != wx.ID_OK:
                return None
            right_coil = right_dialog.GetStringSelection()
        finally:
            right_dialog.Destroy()

        return left_coil, right_coil

    def OnDualNavigationChanged(self, enabled=False, coil_names=()):
        self.UpdateToggleButton(self.dual_navigation_button, enabled)
        self.EnableToggleButton(self.dual_navigation_button, self.navigation.CanUseDualNavigation())
        self.UpdateTargetButton()

    def OnMainCoilChanged(self, coil_name):
        self.UpdateTargetButton()

    def OnProbeOnlyNavigationModeChanged(self, enabled):
        self.UpdateDualNavigationButton()
        if enabled:
            self.PressTrackObjectButton(False)
            self.PressShowCoilButton(False)
            self.EnableTrackObjectButton(False)
            self.EnableToggleButton(self.show_coil_button, False)
            self.PressShowProbeButton(True)
            return

        coils_ready = self.navigation.CoilSelectionDone()
        self.PressTrackObjectButton(coils_ready)
        self.PressShowCoilButton(coils_ready)
        self.EnableTrackObjectButton(coils_ready)
        self.EnableToggleButton(self.show_coil_button, coils_ready)

    # Tractography
    def OnTractographyCheckbox(self, evt, ctrl):
        self.view_tracts = ctrl.GetValue()
        self.UpdateToggleButton(ctrl)
        Publisher.sendMessage("Update tracts visualization", data=self.view_tracts)
        if not self.view_tracts:
            Publisher.sendMessage("Remove tracts")
            Publisher.sendMessage("Update marker offset state", create=False)

    def UpdateTractsVisualization(self, data):
        self.navigation.view_tracts = data
        self.EnableToggleButton(self.tractography_checkbox, 1)
        self.UpdateToggleButton(self.tractography_checkbox, data)

    def UpdatePeelVisualization(self, data):
        self.navigation.peel_loaded = data

    def UpdateEfieldVisualization(self, data):
        self.navigation.e_field_loaded = data

    def UpdateTrekkerObject(self, data):
        # self.trk_inp = data
        self.navigation.trekker = data

    def UpdateNumTracts(self, data):
        self.navigation.n_tracts = data

    def UpdateSeedOffset(self, data):
        self.navigation.seed_offset = data

    def UpdateSeedRadius(self, data):
        self.navigation.seed_radius = data

    def UpdateNumberThreads(self, data):
        self.navigation.n_threads = data

    def UpdateACTData(self, data):
        self.navigation.act_data = data

    def EnableACT(self, data):
        self.navigation.enable_act = data

    # 'Track object' button
    def EnableTrackObjectButton(self, enabled):
        self._track_object_enabled = enabled
        self.UpdateToggleButton(self.track_object_button)
        # Apply Enable last: changing the colour can re-enable native Windows buttons.
        self.track_object_button.Enable(enabled and not self.eeg_electrodes.registration_active)

    def PressTrackObjectButton(self, pressed):
        self.UpdateToggleButton(self.track_object_button, pressed)
        self.OnTrackObjectButton()

    def OnTrackObjectButton(self, evt=None):
        pressed = (
            self.track_object_button.GetValue() and not self.eeg_electrodes.registration_active
        )
        self.UpdateToggleButton(self.track_object_button, pressed)
        Publisher.sendMessage("Track object", enabled=pressed)
        if not pressed and self.target_mode_button.GetValue():
            Publisher.sendMessage("Press target mode button", pressed=False)

        # Automatically press or unpress 'Show coil' and 'Show probe' button.
        Publisher.sendMessage("Press show-coil button", pressed=pressed)
        Publisher.sendMessage("Press show-probe button", pressed=(not pressed))
        self.EnableTrackObjectButton(self._track_object_enabled)

    # 'Lock to Target' button
    def OnLockToTargetButton(self, evt, ctrl):
        self.UpdateToggleButton(ctrl)
        value = ctrl.GetValue()
        self.navigation.SetLockToTarget(value)

    # 'Show coil' button
    def PressShowCoilButton(self, pressed=False):
        self.UpdateToggleButton(self.show_coil_button, pressed)
        self.OnShowCoil()

    def EnableShowCoilButton(self, enabled=False):
        self.EnableToggleButton(self.show_coil_button, enabled)
        self.UpdateToggleButton(self.show_coil_button)

    def ShowCoilChoice(self, evt):
        coil_names = list(self.navigation.coil_registrations)

        show_coil_menu = wx.Menu()
        for coil_name in coil_names:
            item = wx.MenuItem(show_coil_menu, wx.ID_ANY, coil_name)
            self.Bind(
                wx.EVT_MENU, lambda evt, name=coil_name: self.OnShowCoil(coil_name=name), item
            )
            show_coil_menu.Append(item)

        self.PopupMenu(show_coil_menu, evt.GetPosition())
        show_coil_menu.Destroy()

    def OnShowCoil(self, evt=None, coil_name=None):
        self.UpdateToggleButton(self.show_coil_button)
        pressed = self.show_coil_button.GetValue()
        Publisher.sendMessage("Show coil in viewer volume", state=pressed, coil_name=coil_name)

    # 'Show probe' button
    def PressShowProbeButton(self, pressed=False):
        self.UpdateToggleButton(self.show_probe_button, pressed)
        self.OnShowProbe()

    def OnShowProbe(self, evt=None):
        active = self.eeg_electrodes.registration_active
        pressed = self.show_probe_button.GetValue() or active
        self.UpdateToggleButton(self.show_probe_button, pressed)
        self.show_probe_button.Enable(not active)
        Publisher.sendMessage("Show probe in viewer volume", state=pressed)

    def OnEEGRegistrationButton(self, evt):
        active = self.eeg_registration_button.GetValue()
        if active and not self.eeg_electrodes.prepare_scalp_surface():
            self.UpdateToggleButton(self.eeg_registration_button, False)
            wx.MessageBox(
                _("Create a 3D scalp surface before registering EEG electrodes."),
                _("InVesalius 3"),
                wx.OK | wx.ICON_WARNING,
            )
            return

        self.eeg_electrodes.set_registration_active(active)

    def OnCreateEEGElectrode(
        self, position=None, colour=None, size=None, label=None, session_id=None
    ):
        """Handle only the UI decisions for an EEG capture prepared by the manager."""
        try:
            capture = self.eeg_electrodes.prepare_capture(position)
        except RuntimeError as error:
            wx.MessageBox(str(error), _("InVesalius 3"), wx.OK | wx.ICON_WARNING)
            return

        if capture.needs_confirmation:
            message = (
                _(
                    "The projection to the scalp surface moved the electrode by %.1f mm "
                    "(above the 3 mm limit). This may indicate an inaccurate capture.\n\n"
                    "Do you want to keep this electrode anyway?"
                )
                % capture.distance_mm
            )
            dialog = wx.MessageDialog(
                self,
                message,
                _("Displacement Warning"),
                wx.YES_NO | wx.NO_DEFAULT | wx.ICON_WARNING,
            )
            try:
                keep_electrode = dialog.ShowModal() == wx.ID_YES
            finally:
                dialog.Destroy()
            if not keep_electrode:
                return

        self.eeg_electrodes.create_from_capture(
            capture,
            label=label,
            colour=colour if colour is not None else (0.0, 1.0, 0.0),
            size=size if size is not None else 2.0,
            session_id=session_id if session_id is not None else 1,
            focus=True,
        )

    def OnEEGRegistrationModeChanged(self, active):
        self.UpdateToggleButton(self.eeg_registration_button, active)
        if active:
            self.PressTrackObjectButton(False)
        else:
            self.EnableTrackObjectButton(self._track_object_enabled)
            self.OnShowProbe()

    # 'Serial Port Com'
    def OnEnableSerialPort(self, evt, ctrl):
        self.UpdateToggleButton(ctrl)
        if ctrl.GetValue():
            from wx import ID_OK

            dlg_port = dlg.SetCOMPort(select_baud_rate=False)

            if dlg_port.ShowModal() != ID_OK:
                self.UpdateToggleButton(ctrl, False)
                return

            com_port = dlg_port.GetCOMPort()
            if not com_port:
                self.UpdateToggleButton(ctrl, False)
                return
            baud_rate = 115200

            Publisher.sendMessage(
                "Update serial port",
                serial_port_in_use=True,
                com_port=com_port,
                baud_rate=baud_rate,
            )
        else:
            Publisher.sendMessage("Update serial port", serial_port_in_use=False)

    # 'E Field'
    def OnEfieldCheckbox(self, evt, ctrl):
        self.UpdateToggleButton(ctrl)

    # 'Target mode' button
    def TrackObject(self, enabled=False):
        self.UpdateTargetButton()

    def ShowTargetButton(self):
        self.target_mode_button.Show()

    def HideTargetButton(self):
        self.target_mode_button.Hide()

    def UpdateTargetButton(self):
        # Enable or disable 'Target mode' button based on if target is selected and if 'Track object' button is pressed.
        coil_names = (
            self.navigation.dual_navigation_coils
            if self.navigation.dual_navigation
            else (self.navigation.main_coil,)
        )
        self.target_selected = any(
            m.is_target and m.coil_name in coil_names for m in self.markers.list
        )
        enabled = self.target_selected and self.navigation.track_coil
        self.EnableToggleButton(self.target_mode_button, enabled)

    def PressTargetModeButton(self, pressed):
        # If pressed, ensure that the button is also enabled.
        if pressed:
            self.EnableToggleButton(self.target_mode_button, True)

        self.UpdateToggleButton(self.target_mode_button, pressed)
        self.OnTargetButton()

    def OnTargetButton(self, evt=None):
        pressed = self.target_mode_button.GetValue()
        self.UpdateToggleButton(self.target_mode_button, pressed)
        Publisher.sendMessage("Set target mode", enabled=pressed)

    # TMS Motor Mapping related
    # 'Motor Map' button
    def PressMotorMapButton(self, pressed=False):
        self.UpdateToggleButton(self.show_motor_map_button, pressed)

    def EnableMotorMapButton(self, enabled=False):
        self.EnableToggleButton(self.show_motor_map_button, enabled)
        self.UpdateToggleButton(self.show_motor_map_button)

    def OnShowMotorMapButton(self, evt=None, ctrl=None):
        pressed = self.show_motor_map_button.GetValue()
        if self.mep_visualizer.DisplayMotorMap(show=pressed):
            self.UpdateToggleButton(self.show_motor_map_button)

    def OnRobotAdded(self, robot):
        show_labels = len(self.robot_panels) > 0
        panel = RobotButtonsPanel(self.scroll_panel, robot, self.navigation, show_label=show_labels)
        self.robot_panels[robot.robot_id] = panel
        self.robots_sizer.Add(panel, 0, wx.ALIGN_CENTER_HORIZONTAL | wx.BOTTOM, 10)

        if show_labels:
            for p in self.robot_panels.values():
                p.ShowLabel(True)

        self.scroll_panel.Layout()
        self.Layout()
        self.Refresh()


class MarkersPanel(wx.Panel, ColumnSorterMixin):
    def __init__(self, parent, nav_hub):
        wx.Panel.__init__(self, parent)
        try:
            default_colour = wx.SystemSettings.GetColour(wx.SYS_COLOUR_MENUBAR)
        except AttributeError:
            default_colour = wx.SystemSettings_GetColour(wx.SYS_COLOUR_MENUBAR)
        self.SetBackgroundColour(default_colour)

        self.SetAutoLayout(1)

        self.navigation = nav_hub.navigation
        self.markers = nav_hub.markers
        self.eeg_electrodes = nav_hub.eeg_electrodes
        self.robots = nav_hub.robots

        if has_mTMS:
            self.mTMS = mTMS()
        else:
            self.mTMS = None

        self.__bind_events()

        self.session = ses.Session()

        self.currently_focused_marker = None
        self.current_position = [0, 0, 0]
        self.current_orientation = [None, None, None]
        self.current_seed = 0, 0, 0
        self.cortex_position_orientation = [None, None, None, None, None, None]
        self.nav_status = False
        self.efield_data_saved = False
        self.efield_target_idx = None

        self.marker_colour = const.MARKER_COLOUR
        self.marker_size = const.MARKER_SIZE
        self.arrow_marker_size = const.ARROW_MARKER_SIZE
        self.current_session = 1

        """ 
        Stores all the marker data that is visible in the GUI, as well as the marker UUID.
        Sorting the marker list in the GUI by column is based on values stored here. 
        """
        self.itemDataMap = {}

        self.brain_actor = None
        # Change session
        spin_session = wx.SpinCtrl(self, -1, "", size=wx.Size(40, 23))
        spin_session.SetRange(1, 99)
        spin_session.SetValue(self.current_session)
        spin_session.SetToolTip("Set session")
        spin_session.Bind(wx.EVT_TEXT, partial(self.OnSessionChanged, ctrl=spin_session))
        spin_session.Bind(wx.EVT_SPINCTRL, partial(self.OnSessionChanged, ctrl=spin_session))

        # Marker colour select
        select_colour = csel.ColourSelect(
            self, -1, colour=[255 * s for s in self.marker_colour], size=wx.Size(20, 23)
        )
        select_colour.SetToolTip("Set colour")
        select_colour.Bind(csel.EVT_COLOURSELECT, partial(self.OnSelectColour, ctrl=select_colour))

        btn_create = wx.Button(self, -1, label=_("Create marker"), size=wx.Size(95, 23))
        btn_create.Bind(wx.EVT_BUTTON, self.OnCreateMarker)

        # Buttons to save and load markers and to change its visibility as well
        btn_save = wx.Button(self, -1, label=_("Save"), size=wx.Size(85, 23))
        btn_save.Bind(wx.EVT_BUTTON, self.OnSaveMarkers)

        btn_load = wx.Button(self, -1, label=_("Load"), size=wx.Size(85, 23))
        btn_load.Bind(wx.EVT_BUTTON, self.OnLoadMarkers)

        btn_show_hide_all = wx.ToggleButton(self, -1, _("Hide all"), size=wx.Size(85, 23))
        btn_show_hide_all.Bind(
            wx.EVT_TOGGLEBUTTON, partial(self.OnShowHideAllMarkers, ctrl=btn_show_hide_all)
        )

        sizer_btns = wx.FlexGridSizer(rows=1, cols=3, hgap=5, vgap=5)
        sizer_btns.AddMany(
            [
                (btn_save, 1, wx.RIGHT),
                (btn_load, 0, wx.LEFT | wx.RIGHT),
                (btn_show_hide_all, 0, wx.LEFT),
            ]
        )

        # Buttons to delete markers
        btn_delete_single = wx.Button(self, -1, label=_("Delete"), size=wx.Size(85, 23))
        btn_delete_single.Bind(wx.EVT_BUTTON, self.OnDeleteSelectedMarkers)

        btn_delete_all = wx.Button(self, -1, label=_("Delete all"), size=wx.Size(175, 23))
        btn_delete_all.Bind(wx.EVT_BUTTON, self.OnDeleteAllMarkers)

        sizer_delete = wx.FlexGridSizer(rows=1, cols=2, hgap=5, vgap=5)
        sizer_delete.AddMany([(btn_delete_single, 1, wx.RIGHT), (btn_delete_all, 0, wx.LEFT)])

        # Combobox for choosing the main coil (ie. the coil which to track with pointer and to use for marker creation)
        init_choices = self.GetMainCoilComboboxChoices()

        self.select_main_coil = select_main_coil = wx.ComboBox(
            self,
            -1,
            "",
            size=(95, -1),
            choices=init_choices,
            style=wx.CB_DROPDOWN | wx.CB_READONLY,
        )
        maincoil_tooltip = "Select which coil to record markers with"
        select_main_coil.SetToolTip(maincoil_tooltip)
        select_main_coil.Bind(
            wx.EVT_COMBOBOX, partial(self.OnChooseMainCoil, ctrl=select_main_coil)
        )

        # If main coil is defined, select this in the combobox
        nav_state = self.session.GetConfig("navigation", {})
        if (main_coil := nav_state.get("main_coil", None)) is not None:
            try:
                main_coil_index = list(self.navigation.coil_registrations).index(main_coil)
                select_main_coil.SetSelection(main_coil_index)
            except ValueError:
                pass

        sizer_create = wx.BoxSizer(wx.HORIZONTAL)
        sizer_create.Add(spin_session, 0, wx.ALIGN_CENTER_VERTICAL)
        sizer_create.Add(select_colour, 0, wx.LEFT | wx.ALIGN_CENTER_VERTICAL, 5)
        sizer_create.Add(select_main_coil, 0, wx.LEFT | wx.ALIGN_CENTER_VERTICAL, 5)
        sizer_create.Add(btn_create, 0, wx.LEFT | wx.ALIGN_CENTER_VERTICAL, 5)

        # Keep the single-coil widths from master and the adjusted multicoil widths above.
        self._marker_button_widths = tuple(
            (button, single_coil_width, button.GetSize().GetWidth())
            for button, single_coil_width in (
                (btn_create, 135),
                (btn_save, 65),
                (btn_load, 65),
                (btn_show_hide_all, 65),
                (btn_delete_single, 65),
                (btn_delete_all, 135),
            )
        )

        screen_width, screen_height = wx.DisplaySize()

        # The marker list height is set to 120 pixels (accommodating 4 markers) if the screen height is
        # at most 1080 pixels (a commonly used height in laptops). Otherwise, the height grows linearly with
        # the screen height.
        marker_list_height = max(120, int(screen_height / 5))
        self.marker_list_height = marker_list_height

        marker_list_ctrl = wx.ListCtrl(
            self, -1, style=wx.LC_REPORT, size=wx.Size(0, marker_list_height)
        )
        marker_list_ctrl.InsertColumn(const.ID_COLUMN, "#")
        marker_list_ctrl.SetColumnWidth(const.ID_COLUMN, 24)

        marker_list_ctrl.InsertColumn(const.SESSION_COLUMN, _("Sess."))
        marker_list_ctrl.SetColumnWidth(const.SESSION_COLUMN, 38)

        marker_list_ctrl.InsertColumn(const.MARKER_TYPE_COLUMN, "Type")
        marker_list_ctrl.SetColumnWidth(const.MARKER_TYPE_COLUMN, 77)

        marker_list_ctrl.InsertColumn(const.LABEL_COLUMN, "Label")
        marker_list_ctrl.SetColumnWidth(const.LABEL_COLUMN, 95)

        marker_list_ctrl.InsertColumn(const.TARGET_COLUMN, "Target")
        marker_list_ctrl.SetColumnWidth(const.TARGET_COLUMN, 58)

        marker_list_ctrl.InsertColumn(const.Z_OFFSET_COLUMN, "Z-offset")
        marker_list_ctrl.SetColumnWidth(const.Z_OFFSET_COLUMN, 45)

        marker_list_ctrl.InsertColumn(const.POINT_OF_INTEREST_TARGET_COLUMN, "Efield Target")
        marker_list_ctrl.SetColumnWidth(const.POINT_OF_INTEREST_TARGET_COLUMN, 45)

        marker_list_ctrl.InsertColumn(const.MEP_COLUMN, "MEP (uV)")
        marker_list_ctrl.SetColumnWidth(const.MEP_COLUMN, 45)

        marker_list_ctrl.InsertColumn(const.UUID, "UUID")
        marker_list_ctrl.SetColumnWidth(const.UUID, 45)

        if self.session.GetConfig("debug"):
            marker_list_ctrl.InsertColumn(const.X_COLUMN, "X")
            marker_list_ctrl.SetColumnWidth(const.X_COLUMN, 45)

            marker_list_ctrl.InsertColumn(const.Y_COLUMN, "Y")
            marker_list_ctrl.SetColumnWidth(const.Y_COLUMN, 45)

            marker_list_ctrl.InsertColumn(const.Z_COLUMN, "Z")
            marker_list_ctrl.SetColumnWidth(const.Z_COLUMN, 45)

        marker_list_ctrl.Bind(wx.EVT_LIST_ITEM_RIGHT_CLICK, self.OnMouseRightDown)
        marker_list_ctrl.Bind(wx.EVT_LIST_ITEM_SELECTED, self.OnMarkerFocused)
        marker_list_ctrl.Bind(wx.EVT_LIST_ITEM_DESELECTED, self.OnMarkerUnfocused)
        marker_list_ctrl.Bind(wx.EVT_LIST_ITEM_ACTIVATED, self.SetCameraToFocusOnMarker)
        marker_list_ctrl.Bind(wx.EVT_CHAR_HOOK, self.OnMarkerListKeyDown)
        marker_list_ctrl.Bind(wx.EVT_MOTION, self.OnMarkerListMouseMove)
        marker_list_ctrl.Bind(wx.EVT_LEAVE_WINDOW, self.OnMarkerListMouseLeave)

        self.marker_list_ctrl = marker_list_ctrl
        self.column_sorter = ColumnSorterMixin.__init__(
            self, self.marker_list_ctrl.GetColumnCount()
        )

        # Sub List Control
        brain_targets_list_ctrl = wx.ListCtrl(
            self, style=wx.LC_REPORT, size=wx.Size(0, marker_list_height)
        )
        brain_targets_list_ctrl.InsertColumn(const.BRAIN_ID_COLUMN, "#")
        brain_targets_list_ctrl.SetColumnWidth(const.BRAIN_ID_COLUMN, 26)

        brain_targets_list_ctrl.InsertColumn(const.BRAIN_SESSION_COLUMN, "Session")
        brain_targets_list_ctrl.SetColumnWidth(const.BRAIN_SESSION_COLUMN, 51)

        brain_targets_list_ctrl.InsertColumn(const.BRAIN_MARKER_TYPE_COLUMN, "Type")
        brain_targets_list_ctrl.SetColumnWidth(const.BRAIN_MARKER_TYPE_COLUMN, 77)

        brain_targets_list_ctrl.InsertColumn(const.BRAIN_LABEL_COLUMN, "Label")
        brain_targets_list_ctrl.SetColumnWidth(const.BRAIN_LABEL_COLUMN, 95)

        brain_targets_list_ctrl.InsertColumn(const.BRAIN_MEP_COLUMN, "MEP (uV)")
        brain_targets_list_ctrl.SetColumnWidth(const.BRAIN_MEP_COLUMN, 45)

        brain_targets_list_ctrl.InsertColumn(const.BRAIN_X_MTMS, "X (mm)")
        brain_targets_list_ctrl.SetColumnWidth(const.BRAIN_X_MTMS, 45)

        brain_targets_list_ctrl.InsertColumn(const.BRAIN_Y_MTMS, "Y (mm)")
        brain_targets_list_ctrl.SetColumnWidth(const.BRAIN_Y_MTMS, 45)

        brain_targets_list_ctrl.InsertColumn(const.BRAIN_R_MTMS, "R (°)")
        brain_targets_list_ctrl.SetColumnWidth(const.BRAIN_R_MTMS, 45)

        brain_targets_list_ctrl.InsertColumn(const.BRAIN_INTENSITY_MTMS, "Int. (V/m)")
        brain_targets_list_ctrl.SetColumnWidth(const.BRAIN_INTENSITY_MTMS, 45)

        brain_targets_list_ctrl.InsertColumn(const.BRAIN_UUID, "UUID")
        brain_targets_list_ctrl.SetColumnWidth(const.BRAIN_UUID, 45)
        brain_targets_list_ctrl.Hide()

        brain_targets_list_ctrl.Bind(
            wx.EVT_LIST_ITEM_RIGHT_CLICK, self.OnMouseRightDownBrainTargets
        )
        brain_targets_list_ctrl.Bind(wx.EVT_CHAR_HOOK, self.OnBrainTargetsKeyDown)
        self.brain_targets_list_ctrl = brain_targets_list_ctrl
        if self.markers.list:
            for marker in self.markers.list:
                self._AddMarker(marker, render=False, focus=False)
                if marker.is_target:
                    self._SetTarget(marker)
        else:
            try:
                self.markers.LoadState()
            except:
                self.session.DeleteStateFile()  # Delete state file if it is erroneous

        # Add all lines into main sizer
        group_sizer = wx.BoxSizer(wx.VERTICAL)
        group_sizer.Add(sizer_create, 0, wx.TOP | wx.BOTTOM | wx.ALIGN_CENTER_HORIZONTAL, 5)
        group_sizer.Add(sizer_btns, 0, wx.BOTTOM | wx.ALIGN_CENTER_HORIZONTAL, 5)
        group_sizer.Add(sizer_delete, 0, wx.BOTTOM | wx.ALIGN_CENTER_HORIZONTAL, 5)
        group_sizer.Add(marker_list_ctrl, 0, wx.EXPAND | wx.ALL, 5)
        group_sizer.Add(brain_targets_list_ctrl, 0, wx.EXPAND | wx.ALL, 5)
        self.SetSizer(group_sizer)
        self._UpdateMarkerControlsLayout()
        group_sizer.Fit(self)
        self.Update()

    # Required function for sorting the marker list
    def GetListCtrl(self):
        return self.marker_list_ctrl

    # Show ascending or descending indicator in the column after sorting
    def OnSortOrderChanged(self):
        column, ascending = self.GetSortState()
        self.marker_list_ctrl.ShowSortIndicator(column, ascending)

    def __bind_events(self):
        Publisher.subscribe(self.UpdateCurrentCoord, "Set cross focal point")

        # Called when selecting a marker in the volume viewer.
        Publisher.subscribe(self.OnSelectMarkerByActor, "Select marker by actor")

        Publisher.subscribe(self.OnDeleteFiducialMarker, "Delete fiducial marker")
        Publisher.subscribe(self.OnDeleteSelectedMarkers, "Delete selected markers")
        Publisher.subscribe(self.OnDeleteAllMarkers, "Delete all markers")
        Publisher.subscribe(self.OnCreateMarker, "Create marker")
        Publisher.subscribe(self.UpdateNavigationStatus, "Navigation status")
        Publisher.subscribe(self.UpdateSeedCoordinates, "Update tracts")
        Publisher.subscribe(self.OnChangeCurrentSession, "Current session changed")
        Publisher.subscribe(self.UpdateMarker, "Update marker")
        Publisher.subscribe(self.UpdateMarkerOrientation, "Open marker orientation dialog")
        Publisher.subscribe(self.AddPeeledSurface, "Update peel")
        Publisher.subscribe(self.GetEfieldDataStatus, "Get status of Efield saved data")
        Publisher.subscribe(self.GetIdList, "Get ID list")
        Publisher.subscribe(self.GetRotationPosition, "Send coil position and rotation")
        Publisher.subscribe(self.CreateMarkerEfield, "Create Marker from tangential")
        Publisher.subscribe(self.UpdateCortexMarker, "Update Cortex Marker")

        # External controller (e.g. an experiment pipeline) attached via
        # --remote-host: accept marker-creation requests from it.
        _ext = ses.Session().GetConfig("external_controller")
        if _ext:
            Publisher.subscribe(
                self.CreateMarkerFromExternalController,
                "External Controller to Neuronavigation: Create Marker",
            )
        Publisher.subscribe(
            self.UpdateCoilTarget, "NeuroSimo to Neuronavigation: Update coil target"
        )

        Publisher.subscribe(self.CreateCoilTargetFromLandmark, "Create coil target from landmark")

        # Update main_coil combobox
        Publisher.subscribe(self.UpdateMainCoilCombobox, "Coil selection done")
        Publisher.subscribe(self.UpdateMainCoilCombobox, "Update option main coil")

        # Update marker_list_ctrl
        Publisher.subscribe(self._AddMarker, "Add marker")
        Publisher.subscribe(self._DeleteMarker, "Delete marker")
        Publisher.subscribe(self._DeleteMultiple, "Delete markers")
        Publisher.subscribe(self._DuplicateMarker, "Duplicate marker")
        Publisher.subscribe(self._SetPointOfInterest, "Set point of interest")
        Publisher.subscribe(self._SetTarget, "Set target")
        Publisher.subscribe(self._UnsetTarget, "Unset target")
        Publisher.subscribe(self._UnsetPointOfInterest, "Unset point of interest")
        Publisher.subscribe(self._UpdateMarkerLabel, "Update marker label")
        Publisher.subscribe(self._UpdateMEP, "Update marker mep")

        Publisher.subscribe(self.SetBrainTarget, "Set brain targets")
        # Publisher.subscribe(self.SetVectorField, "Set vector field")

    def OnMarkerListMouseMove(self, evt):
        ctrl = self.marker_list_ctrl
        row, _hit_flags, column = ctrl.HitTestSubItem(evt.GetPosition())
        tooltip = ""
        if row != wx.NOT_FOUND and column == const.TARGET_COLUMN:
            # Keep the full cell text available when the column truncates it.
            tooltip = ctrl.GetItemText(row, column)
        if ctrl.GetToolTipText() != tooltip:
            ctrl.SetToolTip(tooltip)
        evt.Skip()

    def OnMarkerListMouseLeave(self, evt):
        self.marker_list_ctrl.UnsetToolTip()
        evt.Skip()

    def __get_selected_items(self):
        """
        Returns a (possibly empty) list of the selected items in the list control.
        """
        selection = []

        next = self.marker_list_ctrl.GetFirstSelected()

        while next != -1:
            selection.append(next)
            next = self.marker_list_ctrl.GetNextSelected(next)

        return selection

    def __get_selected_brain_targets(self):
        """Returns a (possibly empty) list of the selected items in the brain targets list control."""
        selection = []
        next = self.brain_targets_list_ctrl.GetFirstSelected()
        while next != -1:
            selection.append(next)
            next = self.brain_targets_list_ctrl.GetNextSelected(next)
        return selection

    def __delete_multiple_markers(self, indexes):
        marker_ids = [self.__get_marker_id(idx) for idx in indexes]
        self.markers.DeleteMultiple(marker_ids)

    def _DeleteMarker(self, marker):
        deleted_marker_id = marker.marker_id
        deleted_marker_uuid = marker.marker_uuid
        idx = self.__find_marker_index(deleted_marker_id)
        self.marker_list_ctrl.DeleteItem(idx)
        print("_DeleteMarker:", deleted_marker_uuid)

        # Delete the marker from itemDataMap
        for key, data in self.itemDataMap.items():
            current_uuid = data[-1]
            if current_uuid == deleted_marker_uuid:
                self.itemDataMap.pop(key)

        num_items = self.marker_list_ctrl.GetItemCount()
        for n in range(num_items):
            m_id = self.__get_marker_id(n)
            if m_id > deleted_marker_id:
                self.marker_list_ctrl.SetItem(n, const.ID_COLUMN, str(m_id - 1))

    def _DeleteMultiple(self, markers):
        if len(markers) == self.marker_list_ctrl.GetItemCount():
            self.marker_list_ctrl.DeleteAllItems()
            self.itemDataMap.clear()
            return

        min_for_fast_deletion = 10
        if len(markers) > min_for_fast_deletion:
            self.marker_list_ctrl.Hide()

        deleted_ids = []
        deleted_keys = []
        for marker in markers:
            idx = self.__find_marker_index(marker.marker_id)
            if idx is None:
                continue
            deleted_uuid = marker.marker_uuid
            for key, data in self.itemDataMap.items():
                current_uuid = data[-1]

                if current_uuid == deleted_uuid:
                    deleted_keys.append(key)

            self.marker_list_ctrl.DeleteItem(idx)
            deleted_ids.append(marker.marker_id)

        # Remove all the deleted markers from itemDataMap
        for key in deleted_keys:
            try:
                self.itemDataMap.pop(key)
            except KeyError:
                print("Invalid itemDataMap key:", key)

        for idx in range(self.marker_list_ctrl.GetItemCount()):
            self.marker_list_ctrl.SetItem(idx, const.ID_COLUMN, str(idx))

        self.marker_list_ctrl.Show()

    def _SetPointOfInterest(self, marker):
        idx = self.__find_marker_index(marker.marker_id)
        self.marker_list_ctrl.SetItemBackgroundColour(idx, "PURPLE")
        self.marker_list_ctrl.SetItem(idx, const.POINT_OF_INTEREST_TARGET_COLUMN, _("Yes"))
        uuid = marker.marker_uuid

        # Set the point of interest in itemDataMap
        for key, data in self.itemDataMap.items():
            current_uuid = data[-1]
            if current_uuid == uuid:
                self.itemDataMap[key][const.POINT_OF_INTEREST_TARGET_COLUMN] = "Yes"

    def _UnsetPointOfInterest(self, marker):
        idx = self.__find_marker_index(marker.marker_id)

        self.marker_list_ctrl.SetItemBackgroundColour(idx, "white")
        self.marker_list_ctrl.SetItem(idx, const.POINT_OF_INTEREST_TARGET_COLUMN, "")
        uuid = marker.marker_uuid

        # Unset the point of interest in itemDataMap
        for key, data in self.itemDataMap.items():
            current_uuid = data[-1]
            if current_uuid == uuid:
                self.itemDataMap[key][const.POINT_OF_INTEREST_TARGET_COLUMN] = ""

    def _UpdateMarkerLabel(self, marker):
        idx = self.__find_marker_index(marker.marker_id)
        self.marker_list_ctrl.SetItem(idx, const.LABEL_COLUMN, marker.label)

        # Update the marker label in self.itemDataMap so that sorting works
        uuid = marker.marker_uuid
        for key, data in self.itemDataMap.items():
            current_uuid = data[-1]
            if current_uuid == uuid:
                self.itemDataMap[key][const.LABEL_COLUMN] = marker.label

    def _UpdateMEP(self, marker):
        idx = self.__find_marker_index(marker.marker_id)
        self.marker_list_ctrl.SetItem(idx, const.MEP_COLUMN, str(marker.mep_value))

        # Update the marker label in self.itemDataMap so that sorting works
        uuid = marker.marker_uuid
        for key, data in self.itemDataMap.items():
            current_uuid = data[-1]
            if current_uuid == uuid:
                self.itemDataMap[key][const.MEP_COLUMN] = marker.mep_value

        # Trigger redraw MEP mapping
        Publisher.sendMessage("Redraw MEP mapping")

    @staticmethod
    def __list_fiducial_labels():
        """Return the list of marker labels denoting fiducials."""
        return list(
            itertools.chain(*(const.BTNS_IMG_MARKERS[i].values() for i in const.BTNS_IMG_MARKERS))
        )

    def UpdateCurrentCoord(self, position):
        self.current_position = list(position[:3])
        if self.navigation.track_coil and len(position) >= 6:
            self.current_orientation = list(position[3:6])
        else:
            self.current_orientation = None, None, None

    def UpdateNavigationStatus(self, nav_status, vis_status):
        if not nav_status:
            self.nav_status = False
            self.current_orientation = None, None, None
        else:
            self.nav_status = True

    def UpdateSeedCoordinates(
        self,
        root=None,
        affine_vtk=None,
        coord_offset=(0, 0, 0),
        coord_offset_w=(0, 0, 0),
        coil_name=None,
    ):
        self.current_seed = coord_offset_w

    def UpdateCortexMarker(self, CoGposition, CoGorientation):
        self.cortex_position_orientation = CoGposition + CoGorientation

    def UpdateCoilTarget(self, coil_target):
        # Find markers associated with the given coil_target label
        markers = self.markers.FindLabel(coil_target)
        if markers:
            wx.CallAfter(Publisher.sendMessage, "Press robot button", pressed=False)
            # Look for an existing marker that is a COIL_TARGET
            for marker in markers:
                if marker.marker_type == MarkerType.COIL_TARGET:
                    # Set the found marker as the current target
                    self.markers.SetTarget(marker.marker_id)
                    wx.CallAfter(Publisher.sendMessage, "Press robot button", pressed=True)
                    return  # Exit once we find the first valid coil target

            # If no marker with COIL_TARGET type was found, create a new one
            self.markers.CreateCoilTargetFromLandmark(markers[0], markers[0].label)
            self.markers.SetTarget(-1)
            wx.CallAfter(Publisher.sendMessage, "Press robot button", pressed=True)
        return

    def SetBrainTarget(self, brain_targets):
        marker_target = self.markers.FindTarget()
        if not marker_target:
            return

        position = marker_target.position
        orientation = marker_target.orientation
        position[1] = -position[1]
        m_marker_target = dco.coordinates_to_transformation_matrix(
            position=position,
            orientation=orientation,
            axes="sxyz",
        )

        for target in brain_targets:
            m_offset_brain = dco.coordinates_to_transformation_matrix(
                position=target["position"],
                orientation=target["orientation"],
                axes="sxyz",
            )
            m_brain = m_marker_target @ m_offset_brain
            new_position, new_orientation = dco.transformation_matrix_to_coordinates(
                m_brain, "sxyz"
            )
            new_position[1] = -new_position[1]
            marker = self.CreateMarker(
                position=new_position.tolist(),
                orientation=new_orientation.tolist(),
                colour=target["color"],
                size=target["length"],
                label=str(marker_target.label),
                marker_type=MarkerType.BRAIN_TARGET,
            )
            marker.marker_uuid = str(uuid.uuid4())
            marker.x_mtms = target["mtms"][0]
            marker.y_mtms = target["mtms"][1]
            marker.r_mtms = target["mtms"][2]
            marker.intensity_mtms = target["mtms"][3]
            marker.mep_value = target["mep"] or None
            marker_target.brain_target_list.append(marker.to_brain_targets_dict())

        self.marker_list_ctrl.SetItemBackgroundColour(
            self.__find_marker_index(marker_target.marker_id), wx.Colour(246, 226, 182)
        )
        Publisher.sendMessage(
            "Redraw MEP mapping from brain targets",
            marker_target=marker_target,
            brain_target_list=marker_target.brain_target_list,
        )
        self.markers.SaveState()

    def OnMouseRightDown(self, evt):
        focused_marker_idx = self.marker_list_ctrl.GetFocusedItem()
        focused_marker = self.__get_marker(focused_marker_idx)
        marker_type = focused_marker.marker_type
        unique_menu_id = 1

        # Check if the currently focused marker is the active target.
        is_active_target = focused_marker.is_target

        # Check if the currently focused marker is of the type 'coil target'.
        is_coil_target = marker_type == MarkerType.COIL_TARGET

        # Check if the currently focused marker is of the type 'coil pose'.
        is_coil_pose = marker_type == MarkerType.COIL_POSE

        # Check if the currently focused marker is of the type 'landmark'.
        is_landmark = marker_type == MarkerType.LANDMARK

        # Check if the currently focused marker is of the type 'fiducial'.
        is_fiducial = marker_type == MarkerType.FIDUCIAL

        e_field_loaded = self.navigation.e_field_loaded

        # Create the context menu.
        menu_id = wx.Menu()

        edit_id = menu_id.Append(unique_menu_id, _("Change label"))
        menu_id.Bind(wx.EVT_MENU, self.ChangeLabel, edit_id)

        color_id = menu_id.Append(unique_menu_id + 1, _("Change color"))
        menu_id.Bind(wx.EVT_MENU, self.ChangeColor, color_id)

        delete_id = menu_id.Append(unique_menu_id + 2, _("Delete"))
        menu_id.Bind(wx.EVT_MENU, self.OnDeleteSelectedMarkers, delete_id)

        # Allow duplicate only for markers that are not fiducials.
        if not is_fiducial:
            duplicate_menu_item = menu_id.Append(unique_menu_id + 3, _("Duplicate"))
            menu_id.Bind(wx.EVT_MENU, self.OnMenuDuplicateMarker, duplicate_menu_item)

        menu_id.AppendSeparator()

        # Show 'Set as target'/'Unset target' menu item only if the marker is a coil target.
        if is_coil_target:
            # 'Create target grid' menu item for coil targets.
            grid_menu_item = menu_id.Append(unique_menu_id + 19, _("Create target grid"))
            menu_id.Bind(wx.EVT_MENU, self.OnCreateTargetGrid, grid_menu_item)

            mep_menu_item = menu_id.Append(unique_menu_id + 4, _("Change MEP value"))
            menu_id.Bind(wx.EVT_MENU, self.OnMenuChangeMEP, mep_menu_item)
            if is_active_target:
                target_menu_item = menu_id.Append(unique_menu_id + 5, _("Unset target"))
                menu_id.Bind(wx.EVT_MENU, self.OnMenuUnsetTarget, target_menu_item)
                if has_mTMS:
                    brain_target_menu_item = menu_id.Append(
                        unique_menu_id + 6, _("Set brain target")
                    )
                    menu_id.Bind(wx.EVT_MENU, self.OnSetBrainTarget, brain_target_menu_item)
            else:
                if self.navigation.n_coils > 1:
                    coil_menu = wx.Menu()
                    coil_names = (
                        self.navigation.dual_navigation_coils
                        if self.navigation.dual_navigation
                        else self.navigation.coil_registrations
                    )
                    for coil_name in coil_names:
                        item = coil_menu.Append(wx.ID_ANY, coil_name)
                        coil_menu.Bind(
                            wx.EVT_MENU,
                            partial(self.OnMenuSetTarget, coil_name=coil_name),
                            item,
                        )
                    menu_id.AppendSubMenu(coil_menu, _("Set as target"))
                else:
                    target_menu_item = menu_id.Append(unique_menu_id + 7, _("Set as target"))
                    menu_id.Bind(wx.EVT_MENU, self.OnMenuSetTarget, target_menu_item)

        # Show 'Create coil target' menu item if the marker is a coil pose.
        if is_coil_pose:
            # 'Create coil target' menu item.
            create_coil_target_menu_item = menu_id.Append(
                unique_menu_id + 8, _("Create coil target")
            )
            menu_id.Bind(
                wx.EVT_MENU, self.OnCreateCoilTargetFromCoilPose, create_coil_target_menu_item
            )

        # Show 'Create brain target' and 'Create coil target' menu items only if the marker is a landmark.
        if is_landmark:
            # 'Create brain target' menu item.
            create_brain_target_menu_item = menu_id.Append(
                unique_menu_id + 9, _("Create brain target")
            )
            menu_id.Bind(
                wx.EVT_MENU, self.OnCreateBrainTargetFromLandmark, create_brain_target_menu_item
            )

            # 'Create coil target' menu item.
            create_coil_target_menu_item = menu_id.Append(
                unique_menu_id + 10, _("Create coil target")
            )
            menu_id.Bind(
                wx.EVT_MENU, self.OnCreateCoilTargetFromLandmark, create_coil_target_menu_item
            )

        is_brain_target = focused_marker.marker_type == MarkerType.BRAIN_TARGET
        if is_brain_target and has_mTMS:
            send_brain_target_menu_item = menu_id.Append(
                unique_menu_id + 11, _("Send brain target to mTMS")
            )
            menu_id.Bind(wx.EVT_MENU, self.OnSendBrainTarget, send_brain_target_menu_item)

        if self.nav_status and e_field_loaded:
            # Publisher.sendMessage('Check efield data')
            if is_active_target:
                efield_menu_item = menu_id.Append(unique_menu_id + 12, _("Save Efield target Data"))
                menu_id.Bind(wx.EVT_MENU, self.OnMenuSaveEfieldTargetData, efield_menu_item)

        if e_field_loaded:
            efield_target_menu_item = menu_id.Append(
                unique_menu_id + 13, _("Clear saved Efield data")
            )
            menu_id.Bind(wx.EVT_MENU, self.OnClearEfieldSavedData, efield_target_menu_item)

            efield_target_menu_item = menu_id.Append(
                unique_menu_id + 14, _("Set as Efield target 1 (origin)")
            )
            menu_id.Bind(wx.EVT_MENU, self.OnMenuSetEfieldTarget, efield_target_menu_item)

            efield_target_menu_item = menu_id.Append(
                unique_menu_id + 15, _("Set as Efield target 2")
            )
            menu_id.Bind(wx.EVT_MENU, self.OnMenuSetEfieldTarget2, efield_target_menu_item)

        if e_field_loaded and not self.nav_status:
            if is_active_target:
                efield_vector_plot_menu_item = menu_id.Append(
                    unique_menu_id + 16, _("Show vector field")
                )
                menu_id.Bind(wx.EVT_MENU, self.OnMenuShowVectorField, efield_vector_plot_menu_item)

        if e_field_loaded:
            if focused_marker.is_point_of_interest:
                create_efield_target = menu_id.Append(
                    unique_menu_id + 17, _("Remove Efield Cortex target")
                )
                menu_id.Bind(
                    wx.EVT_MENU, self.OnMenuRemoveEfieldTargetatCortex, create_efield_target
                )
            else:
                create_efield_target = menu_id.Append(
                    unique_menu_id + 18, _("Set as Efield Cortex target")
                )
                menu_id.Bind(wx.EVT_MENU, self.OnSetEfieldBrainTarget, create_efield_target)

        menu_id.AppendSeparator()

        self.PopupMenu(menu_id)
        menu_id.Destroy()

    def OnMouseRightDownBrainTargets(self, evt):
        if not self.currently_focused_marker:
            return

        selected_indices = self.__get_selected_brain_targets()
        selection_count = len(selected_indices)

        # For single selection, set the focused brain marker for single-item actions.
        if selection_count == 1:
            focused_marker_idx = selected_indices[0]
            focused_marker = self.currently_focused_marker.brain_target_list[focused_marker_idx]
            self.focused_brain_marker = focused_marker
        elif selection_count == 0:
            # Fall back to the focused item if nothing is explicitly selected.
            focused_marker_idx = self.brain_targets_list_ctrl.GetFocusedItem()
            if focused_marker_idx != -1:
                focused_marker = self.currently_focused_marker.brain_target_list[focused_marker_idx]
                self.focused_brain_marker = focused_marker
                selection_count = 1

        # Create the context menu.
        menu_id = wx.Menu()

        # Single-item actions: only shown when exactly 1 target is selected.
        if selection_count == 1:
            edit_id = menu_id.Append(wx.ID_ANY, _("Change label"))
            menu_id.Bind(wx.EVT_MENU, self.ChangeLabelBrainTarget, edit_id)

        # Delete option — label adapts to count.
        if selection_count == 1:
            delete_id = menu_id.Append(wx.ID_ANY, _("Delete target"))
            menu_id.Bind(wx.EVT_MENU, self.OnDeleteSelectedBrainTarget, delete_id)
        elif selection_count > 1:
            delete_id = menu_id.Append(
                wx.ID_ANY, _("Delete selected targets (%d)") % selection_count
            )
            menu_id.Bind(wx.EVT_MENU, self.OnDeleteSelectedBrainTarget, delete_id)

        # "Delete all" is always available.
        delete_all_id = menu_id.Append(wx.ID_ANY, _("Delete all targets"))
        menu_id.Bind(wx.EVT_MENU, self.OnDeleteAllBrainTargets, delete_all_id)

        # Single-item actions below the separator.
        if selection_count == 1:
            menu_id.AppendSeparator()

            mep_menu_item = menu_id.Append(wx.ID_ANY, _("Change MEP value"))
            menu_id.Bind(wx.EVT_MENU, self.OnMenuChangeMEPBrainTarget, mep_menu_item)

            create_coil_target_menu_item = menu_id.Append(wx.ID_ANY, _("Create coil target"))
            menu_id.Bind(
                wx.EVT_MENU, self.OnCreateCoilTargetFromBrainTargets, create_coil_target_menu_item
            )

            if has_mTMS:
                send_brain_target_menu_item = menu_id.Append(
                    wx.ID_ANY, _("Send brain target to mTMS")
                )
                menu_id.Bind(wx.EVT_MENU, self.OnSendBrainTarget, send_brain_target_menu_item)

        self.PopupMenu(menu_id)
        menu_id.Destroy()

    # Programmatically set the focus on the marker with the given index, simulating left click.
    def FocusOnMarker(self, idx):
        # Deselect the previously focused marker.
        if self.currently_focused_marker is not None:
            current_marker_idx = self.__find_marker_index(self.currently_focused_marker.marker_id)

            # If the marker has been deleted, it might not be found in the list of markers. In that case,
            # do not try to deselect it.
            if current_marker_idx is not None:
                self.marker_list_ctrl.SetItemState(
                    current_marker_idx, 0, wx.LIST_STATE_SELECTED | wx.LIST_STATE_FOCUSED
                )

                # Trigger EVT_LIST_ITEM_DESELECTED event manually for the old item.
                event_deselect = wx.ListEvent(
                    wx.EVT_LIST_ITEM_DESELECTED.typeId, self.marker_list_ctrl.GetId()
                )
                event_deselect.SetIndex(current_marker_idx)
                event_deselect.SetEventObject(self.marker_list_ctrl)
                self.marker_list_ctrl.GetEventHandler().ProcessEvent(event_deselect)

        # Select the item.
        self.marker_list_ctrl.SetItemState(idx, wx.LIST_STATE_SELECTED, wx.LIST_STATE_SELECTED)

        # Focus on the item.
        self.marker_list_ctrl.SetItemState(idx, wx.LIST_STATE_FOCUSED, wx.LIST_STATE_FOCUSED)
        self.marker_list_ctrl.EnsureVisible(idx)

        # Trigger EVT_LIST_ITEM_SELECTED event manually.
        event = wx.ListEvent(wx.EVT_LIST_ITEM_SELECTED.typeId, self.marker_list_ctrl.GetId())
        event.SetIndex(idx)
        event.SetEventObject(self.marker_list_ctrl)
        self.marker_list_ctrl.GetEventHandler().ProcessEvent(event)

    def populate_sub_list(self, sub_items_list):
        """Populate the sub list"""
        self.brain_targets_list_ctrl.DeleteAllItems()
        focused_marker_idx = self.marker_list_ctrl.GetFocusedItem()
        marker = self.__get_marker(focused_marker_idx)
        num_items = focused_marker_idx
        brain_targets = []
        for i, sub_item in enumerate(sub_items_list):
            list_entry = ["" for _ in range(0, const.BRAIN_UUID + 1)]
            list_entry[const.BRAIN_ID_COLUMN] = str(num_items) + "." + str(i)
            list_entry[const.BRAIN_SESSION_COLUMN] = str(marker.brain_target_list[i]["session_id"])
            list_entry[const.BRAIN_MARKER_TYPE_COLUMN] = MarkerType.BRAIN_TARGET.human_readable
            list_entry[const.BRAIN_LABEL_COLUMN] = marker.brain_target_list[i]["label"]
            list_entry[const.BRAIN_MEP_COLUMN] = (
                str(marker.brain_target_list[i]["mep_value"])
                if marker.brain_target_list[i]["mep_value"]
                else ""
            )
            list_entry[const.BRAIN_X_MTMS] = marker.brain_target_list[i]["x_mtms"]
            list_entry[const.BRAIN_Y_MTMS] = marker.brain_target_list[i]["y_mtms"]
            list_entry[const.BRAIN_R_MTMS] = marker.brain_target_list[i]["r_mtms"]
            list_entry[const.BRAIN_INTENSITY_MTMS] = marker.brain_target_list[i]["intensity_mtms"]
            list_entry[const.BRAIN_UUID] = (
                str(marker.brain_target_list[i]["marker_uuid"])
                if marker.brain_target_list[i]["marker_uuid"]
                else ""
            )
            self.brain_targets_list_ctrl.Append(list_entry)
            x, y, z = marker.brain_target_list[i]["position"]
            brain_targets.append(
                {
                    "position": [x, -y, z],
                    "orientation": marker.brain_target_list[i]["orientation"],
                    "color": marker.brain_target_list[i]["colour"],
                    "length": marker.brain_target_list[i]["size"],
                }
            )
        Publisher.sendMessage("Update brain targets", brain_targets=brain_targets)

    def ResizeListCtrl(self, width):
        self.brain_targets_list_ctrl.SetMinSize((self.marker_list_ctrl.GetSize()[0], width))
        self.marker_list_ctrl.SetMinSize((self.marker_list_ctrl.GetSize()[0], width))
        self.brain_targets_list_ctrl.SetSize((self.marker_list_ctrl.GetSize()[0], width))
        self.marker_list_ctrl.SetSize((self.marker_list_ctrl.GetSize()[0], width))

    def __restore_default_marker_view(self):
        """
        Restore the marker list to its default view state.

        This hides the brain targets list, disables the vector field assembly,
        and resizes the marker list control to full height. Called when all
        markers are deleted or when the last marker with brain targets is removed.
        """
        self.currently_focused_marker = None
        Publisher.sendMessage("Set vector field assembly visibility", enabled=False)
        self.brain_targets_list_ctrl.DeleteAllItems()
        self.brain_targets_list_ctrl.Hide()
        self.ResizeListCtrl(self.marker_list_height)
        Publisher.sendMessage("Update navigation panel")
        self.Update()

    # Called when a marker on the list gets the focus by the user left-clicking on it.
    def OnMarkerFocused(self, evt):
        idx = self.marker_list_ctrl.GetFocusedItem()

        # Selection of more than 1 marker not supported by MarkerTransformator
        if idx == -1:
            return

        marker_id = self.__get_marker_id(idx)
        marker = self.__get_marker(idx)

        # XXX: There seems to be a bug in WxPython when selecting multiple items on the list using,
        #   e.g., shift and page-up/page-down keys. The bug is that the EVT_LIST_ITEM_SELECTED event
        #   is triggered repeatedly for the same item (the one that was first selected). This is a
        #   workaround to prevent the event from being triggered repeatedly for the same item.
        # TODO: check here!!
        # if self.currently_focused_marker is not None and marker == self.currently_focused_marker:
        #     return

        # When selecting multiple markers, e.g., by pressing ctrl while clicking on the markers, EVT_LIST_ITEM_SELECTED
        # event is triggered for each selected item, without triggering EVT_LIST_ITEM_DESELECTED event for the previously
        # selected item. By unhighlighting the previously focused marker here, we ensure that only one marker is highlighted
        # at a time.
        #
        # TODO: Support multiple highlighted markers at the same time.
        if self.currently_focused_marker is not None:
            # Unhighlight the previously focused marker in the viewer volume.
            Publisher.sendMessage("Unhighlight marker")

        self.currently_focused_marker = marker
        self.markers.SelectMarker(marker_id)
        self.brain_targets_list_ctrl.DeleteAllItems()
        if marker.brain_target_list:
            Publisher.sendMessage("Set vector field assembly visibility", enabled=True)
            self.populate_sub_list(marker.brain_target_list)
            self.brain_targets_list_ctrl.Show()
            width = self.marker_list_height / 2
            Publisher.sendMessage(
                "Redraw MEP mapping from brain targets",
                marker_target=marker,
                brain_target_list=marker.brain_target_list,
            )
        else:
            Publisher.sendMessage("Set vector field assembly visibility", enabled=False)
            self.brain_targets_list_ctrl.Hide()
            width = self.marker_list_height
        self.ResizeListCtrl(width)
        Publisher.sendMessage("Update navigation panel")
        self.Update()

    # Called when a marker on the list loses the focus by the user left-clicking on another marker.
    #
    # Note: This is called also when re-clicking on the same marker that is already focused.
    def OnMarkerUnfocused(self, evt):
        self.markers.DeselectMarker()

    def SetCameraToFocusOnMarker(self, evt):
        idx = self.marker_list_ctrl.GetFocusedItem()
        marker = self.__get_marker(idx)
        Publisher.sendMessage("Set camera to focus on marker", marker=marker)

    def CreateCoilTargetFromLandmark(self, index=None, label=None):
        if index:
            self.FocusOnMarker(index)
        self.OnCreateCoilTargetFromLandmark(label=label)

    def OnCreateCoilTargetFromLandmark(self, evt=None, label=None):
        list_index = self.marker_list_ctrl.GetFocusedItem()
        if list_index == -1:
            wx.MessageBox(_("No data selected."), _("InVesalius 3"))
            return
        marker = self.__get_marker(list_index)

        proj = prj.Project()
        if not proj.surface_dict:
            wx.MessageBox(_("No 3D surface was created."), _("InVesalius 3"))
            return
        self.markers.CreateCoilTargetFromLandmark(marker, label)

    def OnCreateCoilTargetFromBrainTargets(self, evt):
        self.markers.CreateCoilTargetFromBrainTarget(self.focused_brain_marker)

    def OnCreateCoilTargetFromCoilPose(self, evt):
        list_index = self.marker_list_ctrl.GetFocusedItem()
        if list_index == -1:
            wx.MessageBox(_("No data selected."), _("InVesalius 3"))
            return
        marker = self.__get_marker(list_index)

        self.markers.CreateCoilTargetFromCoilPose(marker)

    def OnCreateTargetGrid(self, evt):
        """Open the grid configuration dialog and create a target grid around the
        currently focused coil target marker."""
        list_index = self.marker_list_ctrl.GetFocusedItem()
        if list_index == -1:
            wx.MessageBox(_("No data selected."), _("InVesalius 3"))
            return

        marker = self.__get_marker(list_index)

        if marker.marker_type != MarkerType.COIL_TARGET:
            wx.MessageBox(_("Please select a coil target."), _("InVesalius 3"))
            return

        proj = prj.Project()
        if not proj.surface_dict:
            wx.MessageBox(_("No 3D surface was created."), _("InVesalius 3"))
            return

        # Show the grid configuration dialog.
        grid_dlg = dlg.GridConfigDialog(self)
        if grid_dlg.ShowModal() == wx.ID_OK:
            config = grid_dlg.GetGridConfig()
            try:
                self.markers.CreateGridFromTarget(
                    reference_marker=marker,
                    grid_type=config["type"],
                    rows=config.get("rows", 3),
                    cols=config.get("cols", 3),
                    rings=config.get("rings", 2),
                    points_per_ring=config.get("points_per_ring", 6),
                    spacing=config["spacing"],
                )
            except (ValueError, RuntimeError) as e:
                wx.MessageBox(str(e), _("InVesalius 3"), wx.OK | wx.ICON_ERROR)
        grid_dlg.Destroy()

    def GetMainCoilComboboxChoices(self):
        coil_to_robots = {}
        if hasattr(self, "robots") and self.robots is not None:
            for r_id, r in self.robots.robots_by_id.items():
                if not r.IsConnected():
                    continue
                r_coil = r.GetCoilName()
                if r_coil:
                    if r_coil not in coil_to_robots:
                        coil_to_robots[r_coil] = []
                    coil_to_robots[r_coil].append(str(r_id))

        choices = []
        for coil in self.navigation.coil_registrations:
            if coil in coil_to_robots:
                r_str = ", ".join(coil_to_robots[coil])
                choices.append(f"{coil} (robot {r_str})")
            else:
                choices.append(coil)
        return choices

    def _UpdateMarkerControlsLayout(self):
        multicoil = len(self.navigation.coil_registrations) > 1
        self.select_main_coil.Show(multicoil)
        for button, single_coil_width, multicoil_width in self._marker_button_widths:
            width = multicoil_width if multicoil else single_coil_width
            button.SetMinSize(wx.Size(width, 23))
            button.SetSize(wx.Size(width, 23))
        self.Layout()

    def UpdateMainCoilCombobox(self, done):
        select_main_coil = self.select_main_coil
        if done:
            select_main_coil.Clear()

            choices = self.GetMainCoilComboboxChoices()

            select_main_coil.AppendItems(choices)
            try:
                main_coil_index = list(self.navigation.coil_registrations).index(
                    self.navigation.main_coil
                )
                select_main_coil.SetSelection(main_coil_index)
            except ValueError:
                pass
        else:
            select_main_coil.Clear()

        for marker in self.markers.list:
            if marker.is_target:
                self._SetTarget(marker)
        self._UpdateMarkerControlsLayout()

    def OnChooseMainCoil(self, evt, ctrl):
        choice = evt.GetSelection()
        main_coil = ctrl.GetString(choice)
        if " (robot " in main_coil:
            main_coil = main_coil.split(" (robot ")[0]
        elif main_coil.endswith(" (robot)"):
            main_coil = main_coil[:-8]
        self.navigation.SetMainCoil(main_coil)
        self.robots.SetMainCoil(main_coil)

        ctrl.SetSelection(choice)
        Publisher.sendMessage("Update robot buttons")

    def ChangeLabel(self, evt):
        list_index = self.marker_list_ctrl.GetFocusedItem()
        if list_index == -1:
            wx.MessageBox(_("No data selected."), _("InVesalius 3"))
            return
        marker = self.__get_marker(list_index)
        new_label = dlg.ShowEnterMarkerID(
            self.marker_list_ctrl.GetItemText(list_index, const.LABEL_COLUMN)
        )
        self.markers.ChangeLabel(marker, new_label)

    def ChangeLabelBrainTarget(self, evt):
        list_index = self.brain_targets_list_ctrl.GetFocusedItem()
        if list_index == -1:
            wx.MessageBox(_("No data selected."), _("InVesalius 3"))
            return
        marker = self.currently_focused_marker.brain_target_list[list_index]
        marker["label"] = dlg.ShowEnterMarkerID(marker["label"])
        self.brain_targets_list_ctrl.SetItem(list_index, const.BRAIN_LABEL_COLUMN, marker["label"])
        self.markers.SaveState()

    def OnMenuSetTarget(self, evt, coil_name=None):
        idx = self.marker_list_ctrl.GetFocusedItem()
        if idx == -1:
            wx.MessageBox(_("No data selected."), _("InVesalius 3"))
            return
        if not self.navigation.coil_registrations:
            wx.MessageBox(_("TMS coil not registered."), _("InVesalius 3"))
            return

        marker_id = self.__get_marker_id(idx)
        try:
            self.markers.SetTarget(marker_id, coil_name=coil_name)
        except ValueError as error:
            wx.MessageBox(str(error), _("InVesalius 3"), wx.OK | wx.ICON_WARNING)

    def _TargetColumnText(self, marker):
        if not marker.is_target:
            return ""
        if self.navigation.n_coils == 1:
            return _("Yes")
        return marker.coil_name or _("Yes")

    def _SetTarget(self, marker):
        idx = self.__find_marker_index(marker.marker_id)
        self.marker_list_ctrl.SetItemBackgroundColour(idx, wx.Colour(255, 220, 209))
        target_text = self._TargetColumnText(marker)
        self.marker_list_ctrl.SetItem(idx, const.TARGET_COLUMN, target_text)

        target_uuid = marker.marker_uuid

        # Set the target column to "Yes" in itemDataMap
        for key, data in self.itemDataMap.items():
            current_uuid = data[-1]
            if current_uuid == target_uuid:
                self.itemDataMap[key][const.TARGET_COLUMN] = target_text

    @staticmethod
    def _make_copy_label(original_label: str, existing_labels: list[str]) -> str:
        """Generate a duplicate label that avoids stacking, e.g. 'M (copy)', 'M (copy 2)'."""
        # Strip an existing " (copy)" or " (copy N)" suffix so we always work from the base.
        base = re.sub(r" \(copy(?: \d+)?\)$", "", original_label)

        candidate = f"{base} (copy)"
        if candidate not in existing_labels:
            return candidate

        # Find the next available number.
        n = 2
        while f"{base} (copy {n})" in existing_labels:
            n += 1
        return f"{base} (copy {n})"

    def _DuplicateMarker(
        self, marker_idx: Optional[int] = None, duplicate_brain_target_list: bool = True
    ) -> None:
        """
        Duplicate a marker by index or by the current target if no index is provided.
        Args:
            marker_idx: Index of the marker to duplicate. If None, uses the current target.
            duplicate_brain_target_list: Whether to copy the marker's brain_target_list.
        """
        set_target = False
        # Use target marker if no index is given
        if marker_idx is None:
            target = self.markers.FindTarget()
            if target:
                marker_idx = self.__find_marker_index(target.marker_id)
                set_target = marker_idx is not None

        # Validate marker index
        item_count = self.marker_list_ctrl.GetItemCount()
        if marker_idx is None or not (0 <= marker_idx < item_count):
            wx.MessageBox(_("Marker index not valid."), _("InVesalius 3"))
            return

        # Duplicate the marker
        marker = self.__get_marker(marker_idx)
        new_marker = marker.duplicate()

        # Generate a unique copy label that avoids stacking.
        existing_labels = [m.label for m in self.markers.list]
        new_marker.label = self._make_copy_label(new_marker.label, existing_labels)

        if not duplicate_brain_target_list:
            new_marker.brain_target_list = []
        else:
            # Regenerate UUIDs for each brain target to avoid collisions with the original.
            for brain_target in new_marker.brain_target_list:
                brain_target["marker_uuid"] = str(uuid.uuid4())

        # Add the new marker
        self.markers.AddMarker(new_marker, render=True, focus=True)

        # Scroll the marker list to ensure the duplicated marker is visible.
        new_index = self.marker_list_ctrl.GetItemCount() - 1
        self.marker_list_ctrl.EnsureVisible(new_index)

        # Update target if necessary
        if set_target:
            current_target = self.markers.FindTarget(marker.coil_name)
            coil_name = current_target.coil_name if current_target else self.navigation.main_coil
            if current_target:
                self.markers.UnsetTarget(current_target.marker_id)
            self.markers.SetTarget(new_marker.marker_id, coil_name=coil_name)

        # Force brain target visualization refresh to ensure correct rendering.
        if new_marker.brain_target_list:
            self.OnMarkerFocused(evt=None)

    def OnMarkerListKeyDown(self, evt):
        """Handle keyboard shortcuts on the marker list (Ctrl/Cmd+D to duplicate)."""
        key_code = evt.GetKeyCode()
        if (
            key_code in (ord("D"), ord("d"))
            and (evt.ControlDown() or evt.CmdDown())
            and not evt.ShiftDown()
        ):
            # Handle Ctrl+D for duplication
            self.OnMenuDuplicateMarker(None)

        # Always skip the event to allow other handlers (like menu accelerators) to process it
        evt.Skip()

    def OnMenuDuplicateMarker(self, evt):
        marker_idx = self.marker_list_ctrl.GetFocusedItem()
        if marker_idx == -1:
            wx.MessageBox(_("No data selected."), _("InVesalius 3"))
            return

        marker = self.__get_marker(marker_idx)

        # If the marker has brain targets, ask the user whether to duplicate them.
        if marker.brain_target_list:
            dlg_confirm = wx.MessageDialog(
                self,
                _("Duplicate associated brain targets as well?"),
                _("Duplicate Marker"),
                wx.YES_NO | wx.CANCEL | wx.ICON_QUESTION,
            )
            result = dlg_confirm.ShowModal()
            dlg_confirm.Destroy()

            if result == wx.ID_CANCEL:
                return

            duplicate_brain_targets = result == wx.ID_YES
            self._DuplicateMarker(marker_idx, duplicate_brain_target_list=duplicate_brain_targets)
        else:
            # No brain targets — duplicate directly without prompting.
            self._DuplicateMarker(marker_idx)

    def GetEfieldDataStatus(self, efield_data_loaded, indexes_saved_list):
        self.indexes_saved_lists = []
        self.efield_data_saved = efield_data_loaded
        self.indexes_saved_lists = indexes_saved_list

    def CreateMarkerEfield(self, point, orientation):
        from vtkmodules.vtkCommonColor import vtkNamedColors

        vtk_colors = vtkNamedColors()
        position_flip = list(point)
        position_flip[1] = -position_flip[1]

        marker = self.CreateMarker(
            position=position_flip,
            orientation=list(orientation),
            colour=vtk_colors.GetColor3d("Orange"),
            size=2,
            marker_type=MarkerType.COIL_TARGET,
        )
        self.markers.AddMarker(marker, render=True, focus=True)

    def OnMenuShowVectorField(self, evt):
        import invesalius.data.imagedata_utils as imagedata_utils
        import invesalius.data.transformations as tr

        session = ses.Session()
        idx = self.marker_list_ctrl.GetFocusedItem()
        marker = self.__get_marker(idx)
        position = marker.position
        orientation = marker.orientation
        coord = np.concatenate([np.asarray(position, float), np.asarray(orientation, float)])

        m_img = tr.compose_matrix(angles=np.radians(orientation), translate=position)

        position, orientation = imagedata_utils.convert_invesalius_to_world(
            position=position,
            orientation=orientation,
        )
        # orientation = np.radians(orientation)
        Publisher.sendMessage(
            "Calculate position and rotation", position=position, orientation=orientation
        )

        # Check here, it resets the radious list
        Publisher.sendMessage(
            "Update interseccion offline",
            m_img=m_img,
            coord=np.concatenate(
                [np.asarray(position, float), np.radians(np.asarray(orientation, float))]
            ),
            list_index=marker.marker_id,
        )

        if session.GetConfig("debug_efield"):
            enorm = self.navigation.debug_efield_enorm
        else:
            enorm = self.navigation.neuronavigation_api.update_efield_vectorROI(
                position=self.cp, orientation=orientation, T_rot=self.T_rot, id_list=self.ID_list
            )
        enorm_data = [self.T_rot, self.cp, coord, enorm, self.ID_list]
        Publisher.sendMessage("Get enorm", enorm_data=enorm_data, plot_vector=True)
        plot_efield_vectors = self.navigation.plot_efield_vectors
        Publisher.sendMessage(
            "Save target data",
            target_list_index=marker.marker_id,
            position=position,
            orientation=orientation,
            plot_efield_vectors=plot_efield_vectors,
        )

    def GetRotationPosition(self, T_rot, cp, m_img):
        self.T_rot = T_rot
        self.cp = cp
        self.m_img_offline = m_img

    def GetIdList(self, ID_list):
        self.ID_list = ID_list

    def OnMenuSetEfieldTarget(self, evt):
        idx = self.marker_list_ctrl.GetFocusedItem()
        if idx == -1:
            wx.MessageBox(_("No data selected."), _("InVesalius 3"))
            return
        marker_id = self.__get_marker_id(idx)
        self.markers.SetTarget(marker_id)
        self.efield_target_idx_origin = marker_id

        # Publisher.sendMessage('Get target index efield', target_index_list = marker_id )

    def OnMenuSetEfieldTarget2(self, evt):
        idx = self.marker_list_ctrl.GetFocusedItem()
        if idx == -1:
            wx.MessageBox(_("No data selected."), _("InVesalius 3"))
            return

        efield_target_idx_2 = self.__get_marker_id(idx)
        target1_origin = self.markers.list[
            self.efield_target_idx_origin
        ].cortex_position_orientation
        target2 = self.markers.list[efield_target_idx_2].cortex_position_orientation
        Publisher.sendMessage(
            "Get targets Ids for mtms", target1_origin=target1_origin, target2=target2
        )

    def OnMenuSaveEfieldTargetData(self, evt):
        list_index = self.marker_list_ctrl.GetFocusedItem()
        marker = self.__get_marker(list_index)
        position = marker.position
        orientation = marker.orientation
        plot_efield_vectors = self.navigation.plot_efield_vectors
        Publisher.sendMessage(
            "Save target data",
            target_list_index=marker.marker_id,
            position=position,
            orientation=orientation,
            plot_efield_vectors=plot_efield_vectors,
        )

    def OnClearEfieldSavedData(self, evt):
        Publisher.sendMessage("Clear saved efield data")

    def OnSetEfieldBrainTarget(self, evt):
        idx = self.marker_list_ctrl.GetFocusedItem()
        marker = self.__get_marker(idx)
        position = marker.position
        orientation = marker.orientation
        marker_id = marker.marker_id
        if all([o is None for o in orientation]):
            orientation = [0, 0, 0]

        self.markers.SetPointOfInterest(marker_id)
        Publisher.sendMessage(
            "Set as Efield target at cortex",
            position=position,
            orientation=orientation,
        )

    def transform_to_mtms(self, coil_position, coil_orientation_euler, brain_position):
        """
        Transforms the brain position from InVesalius coordinates to the coil's coordinate system.

        Parameters:
        - coil_position: array-like, shape (3,)
          The position of the coil in the world coordinate system [x, y, z].
        - coil_orientation_euler: array-like, shape (3,)
          The orientation of the coil in Euler angles [roll, pitch, yaw] in radians.
        - brain_position: array-like, shape (3,)
          The position of the brain in the world coordinate system [x, y, z].

        Returns:
        - brain_position_in_coil_coords: numpy array, shape (3,)
          The brain position in the coil's coordinate system.
        """
        import invesalius.data.transformations as tr

        # Convert inputs to numpy arrays
        coil_position = np.array(coil_position)
        brain_position = np.array(brain_position)

        # Convert Euler angles to rotation matrix
        coil_rotation_matrix = tr.euler_matrix(
            coil_orientation_euler[0], coil_orientation_euler[1], coil_orientation_euler[2], "sxyz"
        )

        # Step 1: Translate brain position to the coil's origin
        translated_position = brain_position - coil_position

        # Step 2: Rotate the translated position into the coil's coordinate system
        brain_position_in_coil_coords = np.dot(coil_rotation_matrix[:3, :3].T, translated_position)

        return brain_position_in_coil_coords

    def OnCreateBrainTargetFromLandmark(self, evt):
        list_index = self.marker_list_ctrl.GetFocusedItem()
        marker_coil = self.__get_marker(list_index)
        position_coil = marker_coil.position
        orientation_coil = marker_coil.orientation

        dialog = dlg.CreateBrainTargetDialog(
            marker=position_coil + orientation_coil, brain_actor=self.brain_actor
        )
        if dialog.ShowModal() == wx.ID_OK:
            (
                coil_position_list,
                coil_orientation_list,
                brain_position_list,
                brain_orientation_list,
            ) = dialog.GetValue()

            position = list(coil_position_list[0])
            orientation = list(coil_orientation_list[0])
            marker = self.CreateMarker(
                position=position,
                orientation=orientation,
                marker_type=MarkerType.BRAIN_TARGET,
                size=1,
                label=str(marker_coil.label),
            )
            marker.marker_uuid = str(uuid.uuid4())
            # EXAMPLE. TODO with mtms
            mtms_coords = self.transform_to_mtms(position_coil, orientation, position)
            marker.x_mtms = np.round(mtms_coords[0], 1)
            marker.y_mtms = np.round(mtms_coords[1], 1)
            marker.r_mtms = np.round(orientation[2], 0)
            marker.intensity_mtms = 10
            marker_coil.brain_target_list.append(marker.to_brain_targets_dict())

            for position, orientation in zip(brain_position_list, brain_orientation_list):
                marker = self.CreateMarker(
                    position=list(position),
                    orientation=list(orientation),
                    marker_type=MarkerType.BRAIN_TARGET,
                    size=1,
                    label=str(marker_coil.label),
                )
                marker.marker_uuid = str(uuid.uuid4())
                mtms_coords = self.transform_to_mtms(position_coil, orientation, position)
                marker.x_mtms = np.round(mtms_coords[0], 1)
                marker.y_mtms = np.round(mtms_coords[1], 1)
                marker.r_mtms = np.round(orientation[2], 0)
                marker.intensity_mtms = 10
                marker_coil.brain_target_list.append(marker.to_brain_targets_dict())

        if marker_coil.brain_target_list:
            self.marker_list_ctrl.SetItemBackgroundColour(list_index, wx.Colour(251, 243, 226))
            self.marker_list_ctrl.SetItemTextColour(list_index, wx.Colour(0, 0, 0))
        self.OnMarkerFocused(evt=None)
        self.markers.SaveState()
        dialog.Destroy()

    def OnMenuRemoveEfieldTarget(self, evt):
        idx = self.marker_list_ctrl.GetFocusedItem()
        marker_id = self.__get_marker_id(idx)

        self.markers.UnsetTarget(marker_id)

        self.efield_target_idx = None

    def OnMenuRemoveEfieldTargetatCortex(self, evt):
        idx = self.marker_list_ctrl.GetFocusedItem()
        marker = self.__get_marker(idx)

        # TODO: Is this correct? Should it be "brain target"?
        marker.marker_type = MarkerType.LANDMARK

        self.markers.UnsetPointOfInterest(marker.marker_id)
        Publisher.sendMessage("Clear efield target at cortex")

    def OnMenuUnsetTarget(self, evt):
        idx = self.marker_list_ctrl.GetFocusedItem()
        marker_id = self.__get_marker_id(idx)
        self.markers.UnsetTarget(marker_id)

    def OnMenuChangeMEP(self, evt):
        idx = self.marker_list_ctrl.GetFocusedItem()
        marker = self.__get_marker(idx)

        new_mep = dlg.ShowEnterMEPValue(self.marker_list_ctrl.GetItemText(idx, const.MEP_COLUMN))
        self.markers.ChangeMEP(marker, new_mep)

    def OnMenuChangeMEPBrainTarget(self, evt):
        list_index = self.brain_targets_list_ctrl.GetFocusedItem()
        if list_index == -1:
            wx.MessageBox(_("No data selected."), _("InVesalius 3"))
            return
        marker = self.currently_focused_marker.brain_target_list[list_index]
        if not marker["mep_value"]:
            marker["mep_value"] = "0"
        marker["mep_value"] = dlg.ShowEnterMEPValue(str(marker["mep_value"]))
        self.brain_targets_list_ctrl.SetItem(
            list_index, const.BRAIN_MEP_COLUMN, str(marker["mep_value"])
        )
        Publisher.sendMessage(
            "Redraw MEP mapping from brain targets",
            marker_target=marker,
            brain_target_list=self.currently_focused_marker.brain_target_list,
        )

    def _UnsetTarget(self, marker):
        idx = self.__find_marker_index(marker.marker_id)

        # Removing one coil's target must not disable the other scene.
        if not any(m.is_target for m in self.markers.list):
            Publisher.sendMessage("Press target mode button", pressed=False)

        # Update the marker list control.
        if marker.brain_target_list:
            self.marker_list_ctrl.SetItemBackgroundColour(idx, wx.Colour(251, 243, 226))
            self.marker_list_ctrl.SetItemTextColour(idx, wx.Colour(0, 0, 0))
        else:
            self.marker_list_ctrl.SetItemBackgroundColour(idx, "white")
        self.marker_list_ctrl.SetItem(idx, const.TARGET_COLUMN, "")

        # Unset the target in itemDataMap
        target_uuid = marker.marker_uuid
        for key, data in self.itemDataMap.items():
            current_uuid = data[-1]
            if current_uuid == target_uuid:
                self.itemDataMap[key][const.TARGET_COLUMN] = ""

    def __find_marker_index(self, marker_id):
        """
        For a marker_id, returns the corresponding index in self.marker_list_ctrl.
        """
        num_items = self.marker_list_ctrl.GetItemCount()
        for idx in range(num_items):
            item_marker_id = self.__get_marker_id(idx)
            if item_marker_id == marker_id:
                return idx
        return None

    def __get_marker_id(self, idx):
        """
        For an index in self.marker_list_ctrl, returns the corresponding marker_id
        """
        current_uuid = self.marker_list_ctrl.GetItem(idx, const.UUID).GetText()
        for i, marker in enumerate(self.markers.list):
            if marker.marker_uuid == current_uuid:
                return i
        list_item = self.marker_list_ctrl.GetItem(idx, const.ID_COLUMN)
        return int(list_item.GetText())

    def __get_marker(self, idx):
        """
        For an index in self.marker_list_ctrl, returns the corresponding marker
        """
        marker_id = self.__get_marker_id(idx)
        return self.markers.list[marker_id]

    def ChangeColor(self, evt):
        index = self.marker_list_ctrl.GetFocusedItem()
        if index == -1:
            wx.MessageBox(_("No data selected."), _("InVesalius 3"))
            return
        marker = self.__get_marker(index)

        current_color = marker.colour8bit
        new_color = dlg.ShowColorDialog(color_current=current_color)

        if not new_color:
            return

        self.markers.ChangeColor(marker, new_color)

    def OnSetBrainTarget(self, evt):
        if isinstance(evt, int):
            self.marker_list_ctrl.Focus(evt)
        index = self.marker_list_ctrl.GetFocusedItem()
        if index == -1:
            wx.MessageBox(_("No data selected."), _("InVesalius 3"))
            return
        marker = self.__get_marker(index)

        position = marker.position
        orientation = marker.orientation
        dialog = dlg.CreateBrainTargetDialog(
            mTMS=self.mTMS,
            marker=position + orientation,
            brain_target=True,
            brain_actor=self.brain_actor,
        )

        if dialog.ShowModal() == wx.ID_OK:
            position_list, orientation_list = dialog.GetValueBrainTarget()
            for position, orientation in zip(position_list, orientation_list):
                new_marker = self.CreateMarker(
                    position=list(position),
                    orientation=list(orientation),
                    size=0.05,
                    marker_type=MarkerType.BRAIN_TARGET,
                )
                new_marker.marker_uuid = str(uuid.uuid4())
                new_marker.label = str(marker.label)
                marker.brain_target_list.append(new_marker.to_brain_targets_dict())
        self.markers.SaveState()
        dialog.Destroy()

    def OnSendBrainTarget(self, evt):
        if isinstance(evt, int):
            self.marker_list_ctrl.Focus(evt)
        index = self.marker_list_ctrl.GetFocusedItem()
        if index == -1:
            wx.MessageBox(_("No data selected."), _("InVesalius 3"))
            return
        marker = self.__get_marker(index)
        brain_target = marker.position + marker.orientation
        target = self.markers.FindTarget()
        if target is not None:
            coil_pose = target.position + target.orientation
            if self.navigation.coil_at_target:
                self.mTMS.UpdateTarget(coil_pose, brain_target)
                # wx.CallAfter(Publisher.sendMessage, 'Send brain target to mTMS API', coil_pose=coil_pose, brain_target=brain_target)
                print("Send brain target to mTMS API")
            else:
                print("The coil is not at the target")
        else:
            print("Target not set")

    def OnSessionChanged(self, evt, ctrl):
        value = ctrl.GetValue()
        Publisher.sendMessage("Current session changed", new_session_id=value)

    def OnSelectMarkerByActor(self, actor):
        """
        Given an actor, select and focus on the corresponding marker in the list control.

        TODO: This is not in the optimal place. Ideally, information about the 3D view should not
              be passed to the markers panel. However, currently MarkersPanel is the only
              place where the list of markers, including information about their visualization, is
              stored.
        """
        for m, idx in zip(self.markers.list, range(len(self.markers.list))):
            visualization = m.visualization
            if visualization is None:
                continue

            if visualization.get("actor") == actor:
                # Unselect the previously selected item.
                idx_old = self.marker_list_ctrl.GetFocusedItem()
                if idx_old != -1 and idx_old != idx:
                    self.marker_list_ctrl.Select(idx_old, on=False)

                current_uuid = m.marker_uuid
                for i in range(self.marker_list_ctrl.GetItemCount()):
                    if current_uuid == self.marker_list_ctrl.GetItem(i, const.UUID).GetText():
                        idx = i

                self.marker_list_ctrl.Focus(idx)
                self.marker_list_ctrl.Select(idx, on=True)
                break

    def OnDeleteAllMarkers(self, evt=None):
        if evt is not None:
            result = dlg.ShowConfirmationDialog(msg=_("Delete all markers? Cannot be undone."))
            if result != wx.ID_OK:
                return
        self.markers.Clear()
        self.itemDataMap.clear()
        self.__restore_default_marker_view()

    def OnDeleteFiducialMarker(self, label):
        indexes = []
        if label and (label in self.__list_fiducial_labels()):
            for id_n in range(self.marker_list_ctrl.GetItemCount()):
                item = self.marker_list_ctrl.GetItem(id_n, const.LABEL_COLUMN)
                if item.GetText() == label:
                    self.marker_list_ctrl.Focus(item.GetId())
                    indexes = [self.marker_list_ctrl.GetFocusedItem()]

        self.__delete_multiple_markers(indexes)

    def OnDeleteSelectedMarkers(self, evt=None):
        indexes = self.__get_selected_items()

        if not indexes:
            wx.MessageBox(_("No data selected."), _("InVesalius 3"))
            return

        msg = _("Delete marker?") if len(indexes) == 1 else _("Delete markers?")

        result = dlg.ShowConfirmationDialog(msg=msg)
        if result != wx.ID_OK:
            return

        self.__delete_multiple_markers(indexes)

        # Re-focus on a reasonable marker after deletion
        remaining_count = self.marker_list_ctrl.GetItemCount()
        if remaining_count > 0:
            focus_index = min(indexes[0], remaining_count - 1)
            self.FocusOnMarker(focus_index)
        else:
            # No markers left - restore the default view
            self.__restore_default_marker_view()

    def OnDeleteSelectedBrainTarget(self, evt):
        if not self.currently_focused_marker:
            return

        selected_indices = self.__get_selected_brain_targets()

        # Fall back to the focused item if nothing is explicitly selected (single-click compat).
        if not selected_indices:
            focused = self.brain_targets_list_ctrl.GetFocusedItem()
            if focused == -1:
                wx.MessageBox(_("No data selected."), _("InVesalius 3"))
                return
            selected_indices = [focused]

        # Confirmation dialog for bulk deletion (more than 1 target).
        if len(selected_indices) > 1:
            msg = _("Delete %d brain targets?") % len(selected_indices)
            result = dlg.ShowConfirmationDialog(msg=msg)
            if result != wx.ID_OK:
                return

        # Collect UUIDs of all selected brain targets.
        uuids_to_delete = set()
        for idx in selected_indices:
            uuid = self.brain_targets_list_ctrl.GetItemText(idx, const.BRAIN_UUID)
            uuids_to_delete.add(uuid)

        # Filter out the deleted entries in one pass.
        brain_target_list = self.currently_focused_marker.brain_target_list
        self.currently_focused_marker.brain_target_list = [
            marker
            for marker in brain_target_list
            if marker.get("marker_uuid") not in uuids_to_delete
        ]
        self.OnMarkerFocused(evt=None)
        self.markers.SaveState()

    def OnDeleteAllBrainTargets(self, evt):
        """Delete all brain targets for the currently focused parent marker."""
        if not self.currently_focused_marker:
            return

        target_count = len(self.currently_focused_marker.brain_target_list)
        if target_count == 0:
            return

        msg = _("Delete all %d brain targets?") % target_count
        result = dlg.ShowConfirmationDialog(msg=msg)
        if result != wx.ID_OK:
            return

        self.currently_focused_marker.brain_target_list = []
        self.OnMarkerFocused(evt=None)
        self.markers.SaveState()

    def OnBrainTargetsKeyDown(self, evt):
        """Handle keyboard shortcuts for the brain targets sub-list."""
        if not self.brain_targets_list_ctrl.HasFocus():
            evt.Skip()
            return

        key_code = evt.GetKeyCode()

        if key_code == wx.WXK_DELETE or key_code == wx.WXK_BACK:
            self.OnDeleteSelectedBrainTarget(evt)
        elif key_code in (ord("A"), ord("a")) and (evt.ControlDown() or evt.CmdDown()):
            # Select all items in the brain targets list.
            for i in range(self.brain_targets_list_ctrl.GetItemCount()):
                self.brain_targets_list_ctrl.Select(i)
        else:
            evt.Skip()

    def GetNextMarkerLabel(self):
        return self.markers.GetNextMarkerLabel()

    def CreateMarkerFromExternalController(
        self, position, orientation, marker_type=None, label=None, is_target=False
    ):
        """
        Create a marker from a pose given in world (SimNIBS) space.

        Called when an external controller (attached via --remote-host) sends
        an 'External Controller to Neuronavigation: Create Marker' message.
        The message payload arrives unpacked as keyword arguments (the relay
        client injects it into the pubsub system). Converts the pose to
        InVesalius space and hands it over to the regular marker-creation
        flow.
        """
        from invesalius.data import imagedata_utils

        position, orientation = imagedata_utils.convert_world_to_invesalius(position, orientation)
        if position is None:
            print("[W] External controller: no affine matrix -- cannot convert pose.", flush=True)
            return
        Publisher.sendMessage(
            "Create marker",
            position=position.tolist(),
            orientation=orientation.tolist(),
            marker_type=MarkerType(marker_type),
            label=label,
            is_target=is_target,
        )

    def OnCreateMarker(
        self,
        evt=None,
        position=None,
        orientation=None,
        colour=None,
        size=None,
        label=None,
        is_target=False,
        seed=None,
        session_id=None,
        marker_type=None,
        cortex_position_orientation=None,
        mep_value=None,
    ):
        if marker_type is None and self.eeg_electrodes.registration_active:
            Publisher.sendMessage(
                "Create EEG electrode",
                position=position,
                colour=colour if colour is not None else self.marker_colour,
                size=size if size is not None else self.marker_size,
                label=label,
                session_id=session_id if session_id is not None else self.current_session,
            )
            return

        if label is None:
            label = self.GetNextMarkerLabel()

        if self.nav_status and self.navigation.e_field_loaded:
            Publisher.sendMessage("Get Cortex position")

        # XXX: Set marker type to 'coil target' if created during navigation, otherwise 'landmark'. This enables creating
        #   coil targets during navigation. However, this logic shouldn't be inferred from the navigation status. Ideally,
        #   there would be two buttons for creating coil targets and landmarks, and the user would choose which one to create,
        #   or a similar explicit logic.
        #
        #   In addition, if marker_type is explicitly given as an argument (e.g., it is set to MarkerType.COIL or
        #   MarkerType.FIDUCIAL by the caller), do not automatically infer the marker type; only do it, if
        #   marker_type is None.
        if marker_type is None:
            marker_type = (
                MarkerType.COIL_TARGET
                if self.nav_status and self.navigation.track_coil
                else MarkerType.LANDMARK
            )
        # Ensure LANDMARK is used when navigation is off
        if not self.nav_status and orientation is None:
            marker_type = MarkerType.LANDMARK
            orientation = None, None, None

        marker = self.CreateMarker(
            position=position,
            orientation=orientation,
            colour=colour,
            size=size,
            label=label,
            is_target=is_target,
            seed=seed,
            session_id=session_id,
            marker_type=marker_type,
            cortex_position_orientation=cortex_position_orientation,
            mep_value=mep_value,
        )
        self.markers.AddMarker(marker, render=True, focus=True)

        # Report the realized marker pose (world space) to the external
        # controller, if one is attached.
        if ses.Session().GetConfig("external_controller"):
            world_pos, world_ori = marker.to_world()
            wx.CallAfter(
                Publisher.sendMessage,
                "From Neuronavigation: Coil target created",
                markers=[
                    [np.float64(i) for i in world_pos],
                    [np.float64(i) for i in world_ori],
                ],
            )

    # Given a string, try to parse it as an integer, float, or string.
    #
    # TODO: This shouldn't be here, but there's currently no good place for the function.
    #   If csv-related functions are moved to a separate module, this function should be moved there.
    def ParseValue(self, value):
        value = value.strip()

        # Handle None, booleans, empty list, and basic types
        if value == "None":
            return None
        if value == "True":
            return True
        if value == "False":
            return False
        if value == "[]":
            return []

        # Handle lists and dictionaries
        if value.startswith("[") and value.endswith("]"):
            return self._parse_list(value)
        if value.startswith("{") and value.endswith("}"):
            return self._parse_dict(value)

        # Try to convert to int or float
        try:
            if "." in value or "e" in value.lower():
                return float(value)
            return int(value)
        except ValueError:
            # Handle quoted strings
            if (value.startswith('"') and value.endswith('"')) or (
                value.startswith("'") and value.endswith("'")
            ):
                return value[1:-1]
            return value  # Return as is if not recognized

    def _parse_list(self, list_str):
        """Parse a list from string format."""
        return [
            self.ParseValue(el.strip())
            for el in self._split_by_outer_commas(list_str[1:-1].strip())
        ]

    def _parse_dict(self, dict_str):
        """Parse a dictionary from string format."""
        items = self._split_by_outer_commas(dict_str[1:-1].strip())
        return {
            self.ParseValue(kv.split(":", 1)[0].strip()): self.ParseValue(
                kv.split(":", 1)[1].strip()
            )
            for kv in items
        }

    def _split_by_outer_commas(self, string):
        """Split a string by commas that are not inside brackets or braces."""
        elements = []
        depth = 0
        current_element = []

        for char in string:
            if char in "[{":
                depth += 1
            elif char in "]}" and depth > 0:
                depth -= 1

            if char == "," and depth == 0:
                elements.append("".join(current_element).strip())
                current_element = []
            else:
                current_element.append(char)

        if current_element:
            elements.append("".join(current_element).strip())

        return elements

    def GetMarkersFromFile(self, filename, overwrite_image_fiducials):
        try:
            with open(filename) as file:
                magick_line = file.readline()
                assert magick_line.startswith(const.MARKER_FILE_MAGICK_STRING)
                version = int(magick_line.split("_")[-1])
                if version not in const.SUPPORTED_MARKER_FILE_VERSIONS:
                    wx.MessageBox(_("Unknown version of the markers file."), _("InVesalius 3"))
                    return

                # Use the first line after the magick_line as the names for dictionary keys.
                column_names = file.readline().strip().split("\t")
                column_names_parsed = [self.ParseValue(name) for name in column_names]

                markers_data = []
                for line in file:
                    values = line.strip().split("\t")
                    values_parsed = [self.ParseValue(value) for value in values]
                    marker_data = dict(zip(column_names_parsed, values_parsed))

                    markers_data.append(marker_data)

            self.marker_list_ctrl.Hide()

            # Create markers from the dictionary.
            for data in markers_data:
                if data.get("marker_type") == 5:
                    continue
                marker = Marker(version=version)
                marker.from_dict(data)

                # Legacy marker files keep their previous import behavior.
                # New files carry an explicit coil association, validated by
                # MarkersControl when adding the marker.
                if not data.get("coil_name"):
                    marker.is_target = False

                # Note that we don't want to render or focus on the markers here for each loop iteration.
                self.markers.AddMarker(marker, render=False)

                if overwrite_image_fiducials and marker.label in self.__list_fiducial_labels():
                    Publisher.sendMessage(
                        "Load image fiducials", label=marker.label, position=marker.position
                    )

        except Exception as e:
            wx.MessageBox(_("Invalid markers file."), _("InVesalius 3"))
            utils.debug(e)

        self.marker_list_ctrl.Show()
        Publisher.sendMessage("Render volume viewer")
        Publisher.sendMessage("Update UI for refine tab")
        self.markers.SaveState()

    def OnLoadMarkers(self, evt):
        """Loads markers from file and appends them to the current marker list.
        The file should contain no more than a single target marker. Also the
        file should not contain any fiducials already in the list."""

        last_directory = ses.Session().GetConfig("last_directory_3d_surface", "")
        dialog = dlg.FileSelectionDialog(
            _("Load markers"), last_directory, const.WILDCARD_MARKER_FILES
        )
        overwrite_checkbox = wx.CheckBox(dialog, -1, _("Overwrite current image fiducials"))
        dialog.sizer.Add(overwrite_checkbox, 0, wx.CENTER)
        dialog.FitSizers()
        if dialog.ShowModal() == wx.ID_OK:
            filename = dialog.GetPath()
            self.GetMarkersFromFile(filename, overwrite_checkbox.GetValue())

    def OnShowHideAllMarkers(self, evt, ctrl):
        if ctrl.GetValue():
            Publisher.sendMessage("Hide markers", markers=self.markers.list)
            ctrl.SetLabel("Show all")
        else:
            Publisher.sendMessage("Show markers", markers=self.markers.list)
            ctrl.SetLabel("Hide all")

    def OnSaveMarkers(self, evt):
        prj_data = prj.Project()
        timestamp = time.localtime(time.time())
        stamp_date = f"{timestamp.tm_year:0>4d}{timestamp.tm_mon:0>2d}{timestamp.tm_mday:0>2d}"
        stamp_time = f"{timestamp.tm_hour:0>2d}{timestamp.tm_min:0>2d}{timestamp.tm_sec:0>2d}"
        sep = "-"
        parts = [stamp_date, stamp_time, prj_data.name, "markers"]
        default_filename = sep.join(parts) + ".mkss"

        filename = dlg.ShowLoadSaveDialog(
            message=_("Save markers as..."),
            wildcard=const.WILDCARD_MARKER_FILES,
            style=wx.FD_SAVE | wx.FD_OVERWRITE_PROMPT,
            default_filename=default_filename,
        )

        if not filename:
            return

        version_line = "%s%i\n" % (
            const.MARKER_FILE_MAGICK_STRING,
            const.CURRENT_MARKER_FILE_VERSION,
        )
        header_line = f"{Marker.to_csv_header()}\n"
        data_lines = [marker.to_csv_row() + "\n" for marker in self.markers.list]
        try:
            with open(filename, "w", newline="") as file:
                file.writelines([version_line, header_line])
                file.writelines(data_lines)
                file.close()
        except Exception as e:
            wx.MessageBox(_("Error writing markers file."), _("InVesalius 3"))
            utils.debug(str(e))

    def OnSelectColour(self, evt, ctrl):
        # TODO: Make sure GetValue returns 3 numbers (without alpha)
        self.marker_colour = [colour / 255.0 for colour in ctrl.GetValue()][:3]

    def OnSelectSize(self, evt, ctrl):
        self.marker_size = ctrl.GetValue()

    def OnChangeCurrentSession(self, new_session_id):
        self.current_session = new_session_id

    def UpdateMarker(self, marker, new_position, new_orientation):
        marker_id = marker.marker_id
        self.markers.list[marker_id].position = new_position
        self.markers.list[marker_id].orientation = new_orientation
        self.UpdateMarkerInList(marker)
        self.markers.SaveState()

    def UpdateMarkerInList(self, marker):
        idx = self.__find_marker_index(marker.marker_id)
        if idx is None:
            return

        z_offset_str = str(marker.z_offset) if marker.z_offset != 0.0 else ""
        self.marker_list_ctrl.SetItem(idx, const.Z_OFFSET_COLUMN, z_offset_str)

    def UpdateMarkerOrientation(self, marker_id=None):
        list_index = marker_id if marker_id else 0
        position = self.markers.list[list_index].position
        orientation = self.markers.list[list_index].orientation
        dialog = dlg.CreateBrainTargetDialog(mTMS=self.mTMS, marker=position + orientation)

        if dialog.ShowModal() == wx.ID_OK:
            orientation = dialog.GetValue()
            Publisher.sendMessage(
                "Update target orientation", target_id=marker_id, orientation=list(orientation)
            )
        dialog.Destroy()

    def AddPeeledSurface(self, flag, actor):
        self.brain_actor = actor

    def CreateMarker(
        self,
        position=None,
        orientation=None,
        colour=None,
        size=None,
        label=None,
        is_target=False,
        seed=None,
        session_id=None,
        marker_type=MarkerType.LANDMARK,
        cortex_position_orientation=None,
        z_offset=0.0,
        z_rotation=0.0,
        mep_value=None,
    ):
        """
        Create a new marker object.
        """
        if label is None:
            label = self.GetNextMarkerLabel()

        marker = Marker()
        marker.position = position or self.current_position
        marker.orientation = orientation or self.current_orientation

        marker.colour = colour or self.marker_colour
        marker.size = size or self.marker_size
        marker.label = label
        marker.is_target = is_target
        marker.seed = seed or self.current_seed
        marker.session_id = session_id or self.current_session
        marker.marker_type = marker_type
        marker.cortex_position_orientation = (
            cortex_position_orientation or self.cortex_position_orientation
        )
        marker.z_offset = z_offset
        marker.z_rotation = z_rotation
        marker.mep_value = mep_value

        # Marker IDs start from zero, hence len(self.markers) will be the ID of the new marker.
        marker.marker_id = len(self.markers.list)

        # Create an uuid for the marker
        marker.marker_uuid = str(uuid.uuid4())

        # if marker.marker_type == MarkerType.BRAIN_TARGET:
        #    marker.colour = [0, 0, 1]

        return marker

    def _AddMarker(self, marker, render, focus):
        # Add marker to the marker list in GUI and to the itemDataMap.
        num_items = self.marker_list_ctrl.GetItemCount()

        list_entry = ["" for _ in range(0, const.X_COLUMN)]
        list_entry[const.ID_COLUMN] = num_items
        list_entry[const.SESSION_COLUMN] = str(marker.session_id)
        list_entry[const.MARKER_TYPE_COLUMN] = marker.marker_type.human_readable
        list_entry[const.LABEL_COLUMN] = marker.label
        list_entry[const.Z_OFFSET_COLUMN] = str(marker.z_offset) if marker.z_offset != 0.0 else ""
        list_entry[const.TARGET_COLUMN] = self._TargetColumnText(marker)
        list_entry[const.POINT_OF_INTEREST_TARGET_COLUMN] = (
            "Yes" if marker.is_point_of_interest else ""
        )
        list_entry[const.MEP_COLUMN] = str(marker.mep_value) if marker.mep_value else ""
        list_entry[const.UUID] = str(marker.marker_uuid) if marker.marker_uuid else ""

        if self.session.GetConfig("debug"):
            list_entry.append(round(marker.x, 1))
            list_entry.append(round(marker.y, 1))
            list_entry.append(round(marker.z, 1))

        key = 0
        if len(self.itemDataMap) > 0:
            # If itemDataMap is not empty, set the new key as last key + 1
            key = len(self.itemDataMap.keys()) + 1
        self.marker_list_ctrl.Append(list_entry)
        self.marker_list_ctrl.SetItemData(num_items, key)

        data_map_entry = list_entry.copy()

        # Add the UUID to the entry in itemDataMap
        data_map_entry.append(marker.marker_uuid)
        self.itemDataMap[key] = data_map_entry

        if marker.brain_target_list:
            self.marker_list_ctrl.SetItemBackgroundColour(num_items, wx.Colour(251, 243, 226))
            self.marker_list_ctrl.SetItemTextColour(num_items, wx.Colour(0, 0, 0))

        self.marker_list_ctrl.EnsureVisible(num_items)

        # Wait for all 'Add marker' listeners to create the 3D actors before focusing.
        if focus:
            wx.CallAfter(self.FocusOnMarker, num_items)
