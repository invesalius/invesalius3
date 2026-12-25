"""The test suite must never read or write the user's real InVesalius
configuration (see tests/conftest.py)."""

import os
import pathlib
import subprocess
import sys

from invesalius import inv_paths
from invesalius import session as ses


def _test_config_home():
    return pathlib.Path(os.environ["XDG_CONFIG_HOME"]).resolve()


def test_user_inv_dir_is_redirected():
    user_inv_dir = pathlib.Path(inv_paths.USER_INV_DIR).resolve()
    assert user_inv_dir.is_relative_to(_test_config_home())
    assert not user_inv_dir.is_relative_to((pathlib.Path.home() / ".config").resolve())


def test_session_files_are_redirected():
    for path in (ses.CONFIG_PATH, ses.STATE_PATH):
        assert pathlib.Path(path).resolve().is_relative_to(_test_config_home())


def test_subprocess_inherits_redirect():
    result = subprocess.run(
        [sys.executable, "-c", "from invesalius import inv_paths; print(inv_paths.USER_INV_DIR)"],
        cwd=pathlib.Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert pathlib.Path(result.stdout.strip()).resolve().is_relative_to(_test_config_home())
