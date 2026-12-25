"""InVesalius must start without PyTorch: the tinygrad/ONNX backends exist so that
torch is optional (#1567).

Each check runs in a fresh interpreter with torch blocked, so the result does not
depend on (or leak into) modules that other tests already imported.
"""

import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def _run_without_torch(code):
    script = "import sys\nsys.modules['torch'] = None\n" + textwrap.dedent(code)
    return subprocess.run(
        [sys.executable, "-c", script],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=120,
    )


@pytest.mark.parametrize(
    "module",
    [
        "invesalius.control",
        "invesalius.segmentation.deep_learning.segment",
        "invesalius.gui.deep_learning_seg_dialog",
    ],
)
def test_import_without_torch(module):
    result = _run_without_torch(f"import {module}")
    assert result.returncode == 0, result.stderr


def test_segmenter_dialog_offers_tinygrad_without_torch():
    """With only tinygrad installed, the backend list must not be empty
    (it used to be, and opening the dialog raised IndexError)."""
    pytest.importorskip("tinygrad")
    result = _run_without_torch(
        """
        import wx
        app = wx.App(False)
        import invesalius.gui.deep_learning_seg_dialog as dlg
        assert not dlg.HAS_TORCH
        dialog = dlg.BrainSegmenterDialog(None)
        assert dialog.backends == ["Tinygrad"], dialog.backends
        dialog.Destroy()
        """
    )
    assert result.returncode == 0, result.stderr
