"""User-launched local display; no labels, screenshots or contents are printed."""
import json
import os
from pathlib import Path
import subprocess
import sys

STATE = Path.home() / '.local/share/ai-file-privacy'


def launch(state=STATE, probe=False):
    state = Path(state)
    html = state / 'local-display/payroll/dashboard.html'
    profile = state / 'local-display/browser-profile'
    marker = state / 'private/local-display-active.json'
    if not probe and not html.is_file():
        raise ValueError('LOCAL_DISPLAY_NOT_READY')
    profile.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(profile, 0o700)
    if probe:
        command = ['/bin/sleep', '90']
    else:
        command = ['/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
                   '--user-data-dir='+str(profile), '--disable-extensions', '--disable-sync',
                   '--disable-background-networking', '--disable-background-mode', '--no-first-run',
                   '--no-default-browser-check', '--host-resolver-rules=MAP * ~NOTFOUND',
                   '--app='+html.as_uri()]
    marker.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    marker.write_text(json.dumps({'launching':True}))
    os.chmod(marker, 0o600)
    process = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    marker.write_text(json.dumps({'pid':process.pid}))
    os.chmod(marker, 0o600)
    return process.pid


if __name__ == '__main__':
    try:
        launch(probe='--privacy-probe' in sys.argv)
        print('LOCAL_DISPLAY_STARTED' if '--privacy-probe' not in sys.argv else 'SYNTHETIC_GUARD_PROBE_STARTED')
    except Exception:
        print('LOCAL_DISPLAY_NOT_READY')
        raise SystemExit(1)
