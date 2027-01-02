from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from invesalius import control


@pytest.mark.parametrize(
    ("method", "choose_directory", "start_import"),
    [
        ("ShowDialogImportDirectory", "ShowImportDirDialog", "StartImportPanel"),
        ("ShowDialogImportBitmapFile", "ShowImportBitmapDirDialog", "StartImportBitmapPanel"),
    ],
)
@pytest.mark.parametrize("cancelled", [False, True])
def test_import_dialog_replaces_saved_project_only_after_directory_selection(
    monkeypatch, tmp_path, method, choose_directory, start_import, cancelled
):
    (tmp_path / "image").touch()
    session = SimpleNamespace(
        GetConfig=lambda key: control.const.PROJECT_STATUS_OPENED,
        IsOpen=lambda: True,
    )
    monkeypatch.setattr(control.ses, "Session", lambda: session)
    monkeypatch.setattr(
        control.dialog, choose_directory, lambda frame: None if cancelled else tmp_path
    )
    monkeypatch.setattr(control.Publisher, "sendMessage", Mock())

    controller = control.Controller.__new__(control.Controller)
    controller.frame = None
    events = []
    controller.CloseProject = lambda: events.append("close")
    setattr(controller, start_import, lambda directory: events.append(("import", directory)))

    getattr(controller, method)()

    assert events == ([] if cancelled else ["close", ("import", tmp_path)])
