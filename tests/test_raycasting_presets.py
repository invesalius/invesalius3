"""Tests for listing the volume rendering presets saved by the user."""

import json
import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def list_raycasting_types(config_home: Path) -> list:
    """Return the preset names InVesalius lists when it starts.

    The list is built when invesalius.constants is imported, so a new process is
    needed to see the presets of a different configuration folder.
    """
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import json, invesalius.constants as c; print(json.dumps(c.RAYCASTING_TYPES))",
        ],
        cwd=REPO_ROOT,
        env={**os.environ, "XDG_CONFIG_HOME": str(config_home)},
        capture_output=True,
        text=True,
        timeout=120,
        check=True,
    )
    return json.loads(result.stdout.splitlines()[-1])


def test_user_preset_names_are_listed_in_full(tmp_path: Path) -> None:
    presets_dir = tmp_path / "invesalius" / "presets" / "raycasting"
    presets_dir.mkdir(parents=True)
    names = ["My preset", "Bone 1.5"]
    for name in names:
        (presets_dir / f"{name}.plist").touch()
    (presets_dir / "notes.txt").touch()

    listed = list_raycasting_types(tmp_path)

    for name in names:
        assert name in listed
    assert "Bone 1" not in listed
    assert "notes" not in listed
