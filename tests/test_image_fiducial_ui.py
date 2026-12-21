"""Image registration UI tests with headless controls and a simulated MRI affine."""

import sys
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest
import wx

from invesalius.gui import task_navigator as task
from invesalius.navigation.fiducial_sides import EarCheck


@pytest.fixture
def page(monkeypatch):
    cls = task.ImagePage

    class Panel:
        SetImageFiducial = cls.SetImageFiducial
        GetFiducialByAttribute = cls.GetFiducialByAttribute
        UpdateNextButton = cls.UpdateNextButton
        ConfirmEarSides = cls.ConfirmEarSides
        LoadImageFiducials = cls.LoadImageFiducials
        UpdateData = cls.UpdateData
        OnResetImageFiducials = cls.OnResetImageFiducials

    instance = Panel()
    instance.points = np.full((3, 3), np.nan)
    instance.image = Mock()
    instance.image.GetImageFiducials.return_value = instance.points
    instance.image.AreImageFiducialsSet.side_effect = lambda: bool(
        np.isfinite(instance.points).all()
    )
    instance.image.IsImageFiducialSet.side_effect = lambda i: bool(
        np.isfinite(instance.points[i]).all()
    )
    instance.image.SetImageFiducial.side_effect = lambda i, p: instance.points.__setitem__(i, p)
    instance.next_button, instance.start_button = Mock(), Mock()
    instance.ear_status = Mock()
    instance.ear_status.GetLabel.side_effect = lambda: instance.ear_status.SetLabel.call_args.args[
        0
    ]
    instance.StopRegistration = Mock()
    instance.OnStartRegistration = Mock()
    instance.btns_set_fiducial = [Mock() for _ in range(3)]
    instance.numctrls_fiducial = [[Mock() for _ in range(3)] for _ in range(3)]
    instance.affine = Mock(return_value=np.eye(4))
    eeg = SimpleNamespace(EEGMontage=SimpleNamespace(_image_to_scanner_ras_matrix=instance.affine))
    monkeypatch.setitem(sys.modules, "invesalius.data.eeg", eeg)
    return instance


LEFT = [-80.0, 0.0, 0.0]
RIGHT = [80.0, 0.0, 0.0]
NAS = [0.0, 90.0, 5.0]


@pytest.mark.parametrize("order", [("LE", "RE", "NA"), ("NA", "RE", "LE"), ("RE", "NA", "LE")])
def test_swapped_pair_warns_stays_editable_and_can_be_corrected(page, order):
    wrong = dict(LE=RIGHT, RE=LEFT, NA=NAS)
    for name in order:
        page.SetImageFiducial(name, wrong[name])
        if np.isfinite(page.points[:2]).all():
            assert page.UpdateNextButton() == EarCheck.REVERSED
    page.StopRegistration.assert_not_called()
    np.testing.assert_array_equal(page.points, [RIGHT, LEFT, NAS])
    old_label = page.ear_status.GetLabel()
    page.SetImageFiducial("RE", np.nan)
    assert page.UpdateNextButton() == EarCheck.PENDING
    page.next_button.Enable.assert_called_with(False)
    page.SetImageFiducial("LE", LEFT)
    page.SetImageFiducial("RE", RIGHT)
    assert page.UpdateNextButton() == EarCheck.CONSISTENT
    assert page.ear_status.GetLabel() != old_label
    page.StopRegistration.assert_called_once()
    page.next_button.Enable.assert_called_with(True)


def test_import_restore_reset_and_missing_affine(page, monkeypatch):
    def publish(topic, **kwargs):
        assert topic == "Set image fiducial"
        page.SetImageFiducial(**kwargs)

    monkeypatch.setattr(task.Publisher, "sendMessage", publish)
    page.LoadImageFiducials("LEI", RIGHT)
    page.LoadImageFiducials("REI", LEFT)
    assert page.UpdateNextButton() == EarCheck.REVERSED
    page.points[:] = [LEFT, RIGHT, NAS]
    page.UpdateData()
    assert page.UpdateNextButton() == EarCheck.CONSISTENT
    page.affine.side_effect = ValueError("no MRI orientation")
    assert page.UpdateNextButton() == EarCheck.NO_ORIENTATION
    page.next_button.Enable.assert_called_with(True)
    page.points[:] = np.nan
    page.OnResetImageFiducials()
    page.next_button.Enable.assert_called_with(False)
    assert page.UpdateNextButton() == EarCheck.PENDING


@pytest.mark.parametrize("answer", [wx.YES, wx.NO])
def test_tab_click_and_next_review_swapped_pair_without_changing_it(page, monkeypatch, answer):
    page.points[:] = [RIGHT, LEFT, NAS]
    page.start_button.GetValue.return_value = True
    event = Mock()
    event.GetOldSelection.return_value = task.const.IMAGE_PAGE
    event.GetSelection.return_value = task.const.TRACKER_PAGE
    event.GetEventObject.return_value.GetPage.return_value = page
    warning = Mock(return_value=answer)
    monkeypatch.setattr(wx, "MessageBox", warning)
    task.CoregistrationPanel.OnPageChanging(page, event)
    warning.assert_called_once()
    assert warning.call_args.args[2] & wx.NO_DEFAULT
    assert event.Veto.called == (answer == wx.NO)
    assert page.StopRegistration.called == (answer == wx.YES)
    np.testing.assert_array_equal(page.points, [RIGHT, LEFT, NAS])
    event.reset_mock()
    warning.reset_mock()
    page.points[:] = [LEFT, RIGHT, NAS]
    task.CoregistrationPanel.OnPageChanging(page, event)
    warning.assert_not_called()
    event.Veto.assert_not_called()
