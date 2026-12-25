"""Keep the test suite away from the user's real InVesalius configuration.

invesalius.inv_paths builds USER_INV_DIR (config.json, state.json, logs, ...)
from XDG_CONFIG_HOME when the module is first imported. Without this, tests
that go through the Session singleton overwrite the developer's own settings
(language, recent projects, random_id, tracker state).

This module is imported by pytest before any test module, so setting the
variable here takes effect before invesalius is imported. Subprocesses
started by tests inherit it.
"""

import os
import shutil
import tempfile

_TEST_CONFIG_HOME = tempfile.mkdtemp(prefix="invesalius-tests-config-")
os.environ["XDG_CONFIG_HOME"] = _TEST_CONFIG_HOME


def pytest_unconfigure(config):
    shutil.rmtree(_TEST_CONFIG_HOME, ignore_errors=True)
