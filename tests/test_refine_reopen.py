"""Refine can replace a saved ICP fit without losing it on cancellation."""

from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest
import wx

from invesalius.navigation import iterativeclosestpoint as icp


@pytest.fixture
def setup(monkeypatch):
    session = Mock()
    previous = np.eye(4)
    previous[0, 3] = 3.0
    session.GetState.return_value = dict(use_icp=True, m_icp=previous.tolist(), icp_fre=2.0)
    monkeypatch.setattr(icp.ses, "Session", lambda: session)
    fit = object.__new__(icp.IterativeClosestPoint)
    fit.LoadState()
    nav = SimpleNamespace(
        fre=1.0, all_fiducials=np.zeros((6, 3)), m_change=np.eye(4), GetReferenceMode=lambda: 1
    )
    tracker = SimpleNamespace(
        TrackerCoordinates=SimpleNamespace(nav_status=False), tracker_fiducials_raw=np.zeros((6, 6))
    )
    dialog = Mock()
    dialog.ShowModal.return_value = wx.ID_OK
    dialog.GetValue.return_value = (np.eye(4), [], [], 2.0, 0.5)
    monkeypatch.setattr(icp.dlg, "ICPCorregistrationDialog", Mock(return_value=dialog))
    monkeypatch.setattr(icp.dlg, "ICPcorregistration", Mock(return_value=True))
    monkeypatch.setattr(icp.dlg, "ReportICPerror", Mock())
    monkeypatch.setattr(icp.db, "calculate_fre", Mock(return_value=1.5))
    monkeypatch.setattr(wx, "MessageBox", Mock())
    return fit, nav, tracker, dialog, session


def test_cancel_reopened_refine_preserves_saved_fit(setup):
    fit, nav, tracker, dialog, session = setup
    original = fit.m_icp
    dialog.ShowModal.return_value = wx.ID_CANCEL
    fit.RegisterICP(nav, tracker)
    dialog.ShowModal.assert_called_once()
    dialog.Destroy.assert_called_once()
    dialog.GetValue.assert_not_called()
    assert fit.use_icp and fit.m_icp is original and fit.icp_fre == 2.0
    session.SetState.assert_not_called()


@pytest.mark.parametrize("previous", [True, False])
def test_done_replaces_fit_without_composing_previous_matrix(setup, previous):
    fit, nav, tracker, dialog, session = setup
    fit.use_icp = previous
    fit.RegisterICP(nav, tracker)
    assert icp.dlg.ICPcorregistration.called == (not previous)
    dialog.ShowModal.assert_called_once()
    dialog.Destroy.assert_called_once()
    np.testing.assert_array_equal(fit.m_icp, np.eye(4))
    assert fit.use_icp and fit.icp_fre == 1.5
    session.SetState.assert_called_once()
    assert session.SetState.call_args.args[1]["m_icp"] == np.eye(4).tolist()


def test_navigation_in_progress_explains_why_refine_is_locked(setup):
    fit, nav, tracker, dialog, session = setup
    tracker.TrackerCoordinates.nav_status = True
    fit.RegisterICP(nav, tracker)
    wx.MessageBox.assert_called_once()
    dialog.ShowModal.assert_not_called()
    session.SetState.assert_not_called()


def test_invalid_refit_preserves_previous_matrix(setup):
    fit, nav, tracker, dialog, session = setup
    original = fit.m_icp
    icp.db.calculate_fre.return_value = np.nan
    fit.RegisterICP(nav, tracker)
    wx.MessageBox.assert_called_once()
    assert fit.use_icp and fit.m_icp is original and fit.icp_fre == 2.0
    session.SetState.assert_not_called()


def test_missing_initial_registration_keeps_saved_fit(setup):
    fit, nav, tracker, dialog, session = setup
    nav.m_change = None
    del nav.fre
    fit.RegisterICP(nav, tracker)
    wx.MessageBox.assert_called_once()
    dialog.ShowModal.assert_not_called()
    session.SetState.assert_not_called()
