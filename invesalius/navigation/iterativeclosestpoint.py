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

from typing import TYPE_CHECKING

import numpy as np
import wx

import invesalius.data.bases as db
import invesalius.gui.dialogs as dlg
import invesalius.session as ses
from invesalius.i18n import tr as _
from invesalius.utils import Singleton

if TYPE_CHECKING:
    from invesalius.navigation.navigation import Navigation
    from invesalius.navigation.tracker import Tracker


class IterativeClosestPoint(metaclass=Singleton):
    def __init__(self) -> None:
        self.use_icp = False
        self.m_icp = None
        self.icp_fre = None

        try:
            self.LoadState()
        except:  # noqa: E722
            ses.Session().DeleteStateFile()

    def SaveState(self) -> None:
        m_icp = self.m_icp.tolist() if self.m_icp is not None else None
        state = {
            "use_icp": self.use_icp,
            "m_icp": m_icp,
            "icp_fre": self.icp_fre,
        }

        session = ses.Session()
        session.SetState("icp", state)

    def LoadState(self) -> None:
        session = ses.Session()
        state = session.GetState("icp")

        if state is None:
            return

        self.use_icp = state["use_icp"]
        self.m_icp = np.array(state["m_icp"])
        self.icp_fre = state["icp_fre"]

    def RegisterICP(self, navigation: "Navigation", tracker: "Tracker") -> None:
        # The navigation thread uses a snapshot of the correction taken at startup.
        if tracker.TrackerCoordinates.nav_status:
            wx.MessageBox(_("Stop navigation before refining the registration."), _("Refine"))
            return
        if navigation.m_change is None or getattr(navigation, "fre", None) is None:
            wx.MessageBox(_("Complete image and patient registration first."), _("Refine"))
            return
        if not self.use_icp and not dlg.ICPcorregistration(navigation.fre):
            return

        # Refine samples are based on m_change, without the previous ICP correction.
        dialog = dlg.ICPCorregistrationDialog(navigation=navigation, tracker=tracker)
        try:
            if dialog.ShowModal() != wx.ID_OK:
                return
            candidate, _points, _actors, prev_error, final_error = dialog.GetValue()
        finally:
            dialog.Destroy()

        if candidate is None:
            return
        fre = db.calculate_fre(
            tracker.tracker_fiducials_raw,
            navigation.all_fiducials,
            navigation.GetReferenceMode(),
            navigation.m_change,
            candidate,
        )
        if not np.isfinite(fre):
            wx.MessageBox(
                _("Invalid landmark error. The registration was not changed."), _("Refine")
            )
            return

        self.m_icp, self.icp_fre = candidate, fre
        self.SetICP(navigation, True)
        dlg.ReportICPerror(prev_error, final_error)

    def SetICP(self, navigation: "Navigation", use_icp: bool) -> None:
        self.use_icp = use_icp

        self.SaveState()

    def ResetICP(self) -> None:
        self.use_icp = False
        self.m_icp = None
        self.icp_fre = None

        self.SaveState()

    def GetFreForUI(self) -> str:
        return f"{self.icp_fre:.2f}" if self.icp_fre else ""
