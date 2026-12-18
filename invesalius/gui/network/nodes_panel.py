import logging as logger
import sys

import wx
import wx.grid as gridlib

import invesalius.constants as const
import invesalius.net.dicom as dcm_net
import invesalius.session as ses
from invesalius.gui.language_dialog import ComboBoxLanguage
from invesalius.pubsub import pub as Publisher


class NodesPanel(wx.Panel):
    """Dicom Nodes Dialog."""

    def __init__(self, parent):
        wx.Panel.__init__(self, parent, -1)

        self.__session = ses.Session()
        self.__nodes = []
        self.__selected_index = None
        self.__selected_node = None
        self.__progress_dialog = None

        #   for MULTI-NODE-QUERIES
        self.__selected_indices = []
        self.__selected_nodes = []

        self.patients = {}
        self.__search_count = 0
        self.__search_completed = 0

        self.__session = ses.Session()

        # Create the main vertical box sizer
        main_sizer = wx.BoxSizer(wx.VERTICAL)

        self.__find_input = wx.TextCtrl(self, size=(550, -1))
        self.__find_input.SetHint("Enter patient name")
        self.__btn_find = wx.Button(self, label="Search")

        self.__check_button = wx.Button(self, label="Check status")

        find_sizer = self._create_find_box_sizer()
        buttons_sizer = self._create_buttons_box_sizer()

        hor = wx.BoxSizer(wx.HORIZONTAL)

        hor.Add(find_sizer, 0, wx.EXPAND | wx.ALL, 5)
        hor.AddStretchSpacer()
        hor.Add(buttons_sizer, 0, wx.EXPAND | wx.ALL, 5)

        main_sizer.Add(hor, 0, wx.EXPAND)

        self.__list_ctrl = self._create_list_ctrl()

        # Load values from config file
        self._load_values()

        # Add the grid table to the main sizer
        main_sizer.Add(self.__list_ctrl, 1, wx.GROW | wx.EXPAND)

        # Create the input fields
        self.__add_new_dialog = wx.Dialog(self, title="Add Node")

        self.__ipaddress_input = wx.TextCtrl(self.__add_new_dialog, size=(225, -1))
        self.__ipaddress_input.SetHint("127.0.0.1")
        self.__port_input = wx.TextCtrl(self.__add_new_dialog, size=(225, -1))
        self.__port_input.SetHint("4242")
        self.__aetitle_input = wx.TextCtrl(self.__add_new_dialog, size=(225, -1))
        self.__aetitle_input.SetHint("ORTHANC")
        self.__description_input = wx.TextCtrl(self.__add_new_dialog, size=(225, -1))
        self.__description_input.SetHint("My local server")

        self._create_form_dialog(self.__add_new_dialog)

        # Set the main sizer as the sizer for the frame
        self.SetSizer(main_sizer)

        self._bind_evt()

    def _on_button_find(self, evt):
        """Find button event."""
        if not self.__selected_nodes:
            wx.MessageBox(_("Please, select a node."), _("Error"), wx.OK | wx.ICON_ERROR)
            return

        self.patients = {}
        self.__search_count = len(self.__selected_nodes)
        self.__search_completed = 0

        self.__progress_dialog = wx.ProgressDialog(
            "Searching",
            "Searching for patients...",
            maximum=100,
            parent=self,
            style=wx.PD_ELAPSED_TIME | wx.PD_APP_MODAL,
        )

        self.__btn_find.Disable()
        self._pulse_progress(0)

        for idx, selected_node in enumerate(self.__selected_nodes):
            dn = dcm_net.DicomNet(
                selected_node["ipaddress"],
                int(selected_node["port"]),
                selected_node["aetitle"],
            )
            dn.SetSearchWord(self.__find_input.GetValue())
            dn.RunCFind(idx, self._on_search_done)

    def _pulse_progress(self, search_progress):
        if not self.__progress_dialog:
            return

        search_progress = (search_progress + 2) % 100
        self.__progress_dialog.Update(
            search_progress,
        )
        wx.CallLater(100, self._pulse_progress, search_progress)

    def _on_search_done(self, patients, error, idx):
        """Handle results from one node."""
        if error:
            logger.error(f"Search failed on {self.__selected_nodes[idx]['aetitle']}: {error}")
        elif patients:
            curr_ae = self.__selected_nodes[idx]["aetitle"]
            self.patients[curr_ae] = patients

        self.__search_completed += 1

        if self.__search_completed >= self.__search_count:
            self.__btn_find.Enable()
            if self.__progress_dialog:
                self.__progress_dialog.Destroy()
                self.__progress_dialog = None

            if self.patients:
                wx.MessageBox(
                    f"Found {len(self.patients)} patients across {self.__search_count} nodes",
                    "Info",
                    wx.OK | wx.ICON_INFORMATION,
                )
                Publisher.sendMessage("Populate tree", patients=self.patients)
            else:
                wx.MessageBox("No patients found", "Info", wx.OK | wx.ICON_INFORMATION)

    def _add_node(self, node):
        """Add a node to the nodes list."""

        self.__nodes.append(node)

    def _remove_node(self, idx):
        """Remove a node from the nodes list."""

        del self.__nodes[idx]

    def _load_values(self):
        """Load the values from the config file."""

        nodes = self.__session.GetConfig("nodes") if self.__session.GetConfig("nodes") else []

        for node in nodes:
            # Add node row to the grid
            self._add_node_to_list(node)

            # Add node row to the nodes list
            self._add_node(node)

        self.__selected_node = (
            self.__session.GetConfig("selected_node")
            if self.__session.GetConfig("selected_node")
            else None
        )

        self.__selected_index = (
            self.__nodes.index(self.__selected_node) if self.__selected_node else None
        )

        if self.__selected_index is not None:
            self.__list_ctrl.CheckItem(self.__selected_index, True)

        # MULTI-NODE-QUERIES: load variables
        self.__selected_nodes = (
            self.__session.GetConfig("selected_nodes")
            if self.__session.GetConfig("selected_nodes")
            else []
        )

        self.__selected_indices = (
            [self.__nodes.index(selected_node) for selected_node in self.__selected_nodes]
            if self.__selected_nodes
            else []
        )

        if self.__selected_indices:
            for selected_index in self.__selected_indices:
                self.__list_ctrl.CheckItem(selected_index, True)

    def _create_find_box_sizer(self):
        """Create the find box sizer."""

        find_sizer = wx.BoxSizer(wx.HORIZONTAL)

        self.__btn_find.Bind(wx.EVT_BUTTON, self._on_button_find)

        find_sizer.Add(self.__find_input, 0, wx.ALL, 5)
        find_sizer.Add(self.__btn_find, 0, wx.ALL, 5)

        return find_sizer

    def _create_buttons_box_sizer(self):
        """Create the buttons."""

        button_sizer = wx.BoxSizer(wx.HORIZONTAL)

        self.__check_button.Bind(wx.EVT_BUTTON, self._on_button_check)

        add_button = wx.Button(self, label="New")
        add_button.Bind(wx.EVT_BUTTON, self._on_add_button)

        remove_button = wx.Button(self, label="Remove")
        remove_button.Bind(wx.EVT_BUTTON, self._on_remove_button)

        # Add buttons to sizer
        button_sizer.Add(self.__check_button, 0, wx.ALL, 5)
        button_sizer.Add(add_button, 0, wx.ALL, 5)
        button_sizer.Add(remove_button, 0, wx.ALL, 5)

        return button_sizer

    def _create_list_ctrl(self):
        list_ctrl = wx.ListCtrl(self, style=wx.LC_REPORT | wx.LC_SINGLE_SEL)

        list_ctrl.InsertColumn(0, _("Active"))
        list_ctrl.InsertColumn(1, _("IP Address"))
        list_ctrl.InsertColumn(2, _("Port"))
        list_ctrl.InsertColumn(3, _("AE Title"), width=200)
        list_ctrl.InsertColumn(4, _("Description"), width=800)
        list_ctrl.InsertColumn(5, _("Status"))
        list_ctrl.EnableCheckBoxes()

        return list_ctrl

    def _bind_evt(self):
        """Bind events."""

        self.Bind(wx.EVT_LIST_ITEM_CHECKED, self._on_item_selected, self.__list_ctrl)
        self.Bind(wx.EVT_LIST_ITEM_UNCHECKED, self._on_item_deselected, self.__list_ctrl)

    def _add_node_to_list(self, node):
        """add node to list."""

        try:
            index = self.__list_ctrl.InsertItem(sys.maxsize, "")

        except (OverflowError, AssertionError):
            index = self.__list_ctrl.InsertItem(sys.maxsize, "")

        self.__list_ctrl.SetItem(index, 0, "", 0)
        self.__list_ctrl.SetItem(index, 1, node["ipaddress"])
        self.__list_ctrl.SetItem(index, 2, node["port"])
        self.__list_ctrl.SetItem(index, 3, node["aetitle"])
        self.__list_ctrl.SetItem(index, 4, node["description"])
        self.__list_ctrl.SetItem(index, 5, "-")

    def _on_button_check(self, evt):
        """check status button handler"""

        for selected_node in self.__selected_nodes:
            if selected_node is None:
                wx.MessageBox(_("Please select a node"), _("Error"), wx.OK | wx.ICON_ERROR)
                return

            dn = dcm_net.DicomNet(
                selected_node["ipaddress"],
                int(selected_node["port"]),
                selected_node["aetitle"],
            )

            selected_index = self.__nodes.index(selected_node)

            self.__list_ctrl.SetItem(selected_index, 5, "Checking ...")
            self.__check_button.Disable()

            dn.RunCEcho(selected_index, self._on_check_done)

    def _on_check_done(self, check, error, selected_index):
        dialog = wx.Dialog(self, title="Node Status")

        if error:
            message = "An error occurred while checking the node."
            title = "Error"
            self.__list_ctrl.SetItem(selected_index, 5, "Error")
        elif check:
            message = "The node is working correctly!"
            title = "Success"
            self.__list_ctrl.SetItem(selected_index, 5, "Working")
        else:
            message = "The node is not responding."
            title = "Info"
            self.__list_ctrl.SetItem(selected_index, 5, "No Response")

        dialog = wx.MessageDialog(self, message, title, wx.OK | wx.ICON_INFORMATION)
        dialog.ShowModal()
        dialog.Destroy()

        self.__check_button.Enable()

    def _on_item_deselected(self, evt):
        """unchecked item handler"""

        self.__session.SetConfig("selected_node", {})

        self.__selected_index = None
        self.__selected_node = None

        # MULTI-NODE-QUERIES
        idx = evt.GetIndex()

        # Remove the specific index and node if they exist in the lists
        if idx in self.__selected_indices:
            self.__selected_indices.remove(idx)

        node = self.__nodes[idx]
        if node in self.__selected_nodes:
            self.__selected_nodes.remove(node)

        self.__session.SetConfig("selected_nodes", self.__selected_nodes)

    def _on_item_selected(self, evt):
        """checked item handler"""

        idx = evt.GetIndex()

        self.__session.SetConfig("selected_node", self.__nodes[idx])

        self.__selected_index = idx
        self.__selected_node = self.__nodes[idx]

        # MULTI-NODE-QUERIES
        self.__selected_indices.append(idx)
        self.__selected_nodes.append(self.__nodes[idx])

        self.__session.SetConfig("selected_nodes", self.__selected_nodes)

    def _create_form_dialog(self, add_new_dialog):
        """Create the form sizer."""

        form_sizer = wx.BoxSizer(wx.VERTICAL)

        sizer1 = wx.BoxSizer(wx.VERTICAL)
        sizer1.Add(wx.StaticText(add_new_dialog, label="IP Address *"), 0, wx.ALL, 5)
        sizer1.Add(self.__ipaddress_input, 0, wx.ALL, 5)

        sizer2 = wx.BoxSizer(wx.VERTICAL)
        sizer2.Add(wx.StaticText(add_new_dialog, label="Port *"), 0, wx.ALL, 5)
        sizer2.Add(self.__port_input, 0, wx.ALL, 5)

        sizer3 = wx.BoxSizer(wx.VERTICAL)
        sizer3.Add(wx.StaticText(add_new_dialog, label="AE Title *"), 0, wx.ALL, 5)
        sizer3.Add(self.__aetitle_input, 0, wx.ALL, 5)

        sizer4 = wx.BoxSizer(wx.VERTICAL)
        sizer4.Add(wx.StaticText(add_new_dialog, label="Description"), 0, wx.ALL, 5)
        sizer4.Add(self.__description_input, 0, wx.ALL, 5)

        form_sizer.Add(sizer1, 0, wx.ALL, 5)
        form_sizer.Add(sizer2, 0, wx.ALL, 5)
        form_sizer.Add(sizer3, 0, wx.ALL, 5)
        form_sizer.Add(sizer4, 0, wx.ALL, 5)

        btn_sizer = add_new_dialog.CreateButtonSizer(wx.OK | wx.CANCEL)
        if btn_sizer:
            form_sizer.Add(btn_sizer, 0, wx.ALIGN_CENTER | wx.ALL, 10)

        add_new_dialog.SetSizer(form_sizer)
        add_new_dialog.SetSize(400, 450)
        add_new_dialog.CenterOnScreen()

        return add_new_dialog

    def _on_add_button(self, event):
        """Handler for the "Add" button."""

        result = self.__add_new_dialog.ShowModal()

        if result == wx.ID_CANCEL:
            self.__add_new_dialog.Close()
            return result

        self.__add_new_dialog.Close()

        ipaddress = self.__ipaddress_input.GetValue()
        port = self.__port_input.GetValue()
        aetitle = self.__aetitle_input.GetValue()
        description = self.__description_input.GetValue()

        if not (ipaddress and port and aetitle):
            dialog = wx.MessageDialog(
                self,
                "Please fill in all fields (IP Address, Port, and AE Title).",
                "Missing Fields",
                wx.OK | wx.ICON_WARNING,
            )
            dialog.ShowModal()
            dialog.Destroy()
            return

        node = {
            "ipaddress": ipaddress,
            "port": port,
            "aetitle": aetitle,
            "description": description,
        }

        # Add node row to the grid
        self._add_node_to_list(node)

        # Add node row to the nodes list
        self._add_node(node)

        # Save the nodes list to the config file
        self.__session.SetConfig("nodes", self.__nodes)

        # Clear the input fields
        self.__ipaddress_input.Clear()
        self.__port_input.Clear()
        self.__aetitle_input.Clear()
        self.__description_input.Clear()

    def _on_remove_button(self, event):
        """Handler for the "Remove" button."""

        if self.__selected_index is None:
            wx.MessageBox(_("Please select a node"), _("Error"), wx.OK | wx.ICON_ERROR)
            return

        # Remove node from the grid
        self.__list_ctrl.DeleteItem(self.__selected_index)

        # Remove node from the nodes list
        self._remove_node(self.__selected_index)

        self.__selected_index = None
        self.__selected_node = None

        # Updates nodes list and selected node in the config file
        self.__session.SetConfig("selected_node", {})
        self.__session.SetConfig("nodes", self.__nodes)
