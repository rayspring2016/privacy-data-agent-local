import os
from pathlib import Path
import shutil
import subprocess
import sys


def test_mac_installer_repairs_environment_without_pip(tmp_path):
    project = tmp_path / "local app"
    (project / "mac").mkdir(parents=True)
    script = project / "mac/00-install-mac.command"
    shutil.copyfile(Path(__file__).parents[1] / "mac/00-install-mac.command", script)
    environment = project / ".venv"
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(environment)], check=True)
    python = environment / "bin/python"
    assert subprocess.run([str(python), "-m", "pip", "--version"], capture_output=True).returncode != 0

    # No package metadata: stop after bootstrapping pip without installing dependencies.
    result = subprocess.run(
        ["zsh", str(script)],
        input="\n",
        capture_output=True,
        text=True,
        env={**os.environ, "PIP_NO_INDEX": "1", "PIP_DISABLE_PIP_VERSION_CHECK": "1"},
        timeout=60,
    )

    pip = subprocess.run([str(python), "-m", "pip", "--version"], capture_output=True, text=True)
    assert pip.returncode == 0, result.stdout + result.stderr
    assert "安装完成" not in result.stdout
