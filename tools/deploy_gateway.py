#!/usr/bin/env python3
"""Reversible deploy of the dev gateway/engine into the installed app (no business data touched).

  deploy_gateway.py deploy            back up, then install dev files into the installed app
  deploy_gateway.py rollback <dir>    restore a backup made by `deploy`
  deploy_gateway.py check             dry-run: show which files differ (changes nothing)

Installed app: ~/.local/share/ai-file-privacy-app (gateway files + runtime/<VERSION>/{src,manifest.json}).
Install each engine in a separate version directory. Rollback restores the previous gateway modules.
"""
import hashlib
import json
import os
import shutil
import sys
import time
import tempfile

from release_layout import inventory, runtime_manifest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
APP = Path.home() / '.local/share/ai-file-privacy-app'
VERSION = '1.16.1'
RUNTIME = 'v' + VERSION
GATEWAY_FILES = ['pii_identifiers.py', 'desktop_hook.py', 'desktop_privacy.py', 'safe_files.py', 'excel_headers.py', 'document_gateway.py', 'local_restore_excel.py']


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def changed():
    gateway = [n for n in GATEWAY_FILES if not (APP / n).exists() or digest(REPO / 'tools/desktop_gateway' / n) != digest(APP / n)]
    manifest = runtime_manifest(inventory())
    live = APP / 'runtime' / RUNTIME
    if not live.exists():
        return gateway, list(manifest['files']), manifest
    if live.is_symlink() or (live / 'manifest.json').is_symlink():
        raise ValueError('LINKED_RUNTIME')
    installed = json.loads((live / 'manifest.json').read_text())
    if installed != manifest:
        raise ValueError('VERSION_ALREADY_USED: choose a new version, never replace another engine')
    validate_runtime(live, manifest)
    return gateway, [], manifest


def validate_runtime(directory, manifest):
    for name, expected in manifest['files'].items():
        file = directory / 'src' / name
        if file.resolve() != file or digest(file) != expected:
            raise ValueError('ENGINE_INTEGRITY_FAILED')


def stage_runtime(manifest):
    runtime = APP / 'runtime'
    if runtime.is_symlink() or not runtime.is_dir():
        raise ValueError('MISSING_OR_LINKED_RUNTIME')
    with tempfile.TemporaryDirectory(dir=runtime) as tmp:
        stage = Path(tmp) / RUNTIME
        for name in manifest['files']:
            target = stage / 'src' / name
            target.parent.mkdir(exist_ok=True, parents=True)
            shutil.copyfile(REPO / 'src' / name, target)
        validate_runtime(stage, manifest)
        (stage / 'manifest.json').write_text(json.dumps(manifest, indent=2))
        target = runtime / RUNTIME
        if os.path.lexists(target):
            raise FileExistsError('Runtime path already exists')
        stage.rename(target)


def atomic_copy(source, target):
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as staged:
        pending = Path(staged.name)
    try:
        shutil.copyfile(source, pending)
        os.replace(pending, target)
    finally:
        pending.unlink(missing_ok=True)


def restore_modules(backup, names):
    for name in reversed(names):
        if name not in GATEWAY_FILES:
            raise ValueError('INVALID_MODULE')
        if (backup / name).is_file():
            atomic_copy(backup / name, APP / name)
        elif (backup / (name + '.absent')).is_file():
            (APP / name).unlink(missing_ok=True)
        else:
            raise ValueError('INCOMPLETE_GATEWAY_BACKUP')


def deploy_gateway_only(gateway, manifest):
    """Keep the verified runtime and interpreter untouched for broker-only changes."""
    runtime = APP / 'runtime' / RUNTIME / 'src'
    if manifest['version'] != VERSION or any(digest(runtime / k) != v for k, v in manifest['files'].items()):
        raise ValueError('ENGINE_INTEGRITY_FAILED')
    src = REPO / 'tools/desktop_gateway'
    if digest(src / 'local_restore_excel.py') not in (src / 'desktop_hook.py').read_text():
        raise ValueError('RESTORE_LAUNCHER_MISMATCH')
    order = ['pii_identifiers.py', 'local_restore_excel.py', 'excel_headers.py', 'document_gateway.py',
             'safe_files.py', 'desktop_hook.py', 'desktop_privacy.py']
    names = [name for name in order if name in gateway]
    if set(names) != set(gateway):
        raise ValueError('UNKNOWN_GATEWAY_MODULE')
    backup = APP / 'backups' / (time.strftime('gateway-%Y%m%d-%H%M%S-') + str(time.time_ns()))
    backup.mkdir(mode=0o700, parents=True)
    for name in names:
        target = APP / name
        if target.is_symlink():
            raise ValueError('LINKED_GATEWAY_MODULE')
        if target.exists():
            shutil.copy2(target, backup / name)
        else:
            (backup / (name + '.absent')).touch(mode=0o600)
    (backup / 'gateway-only.json').write_text(json.dumps(names))
    checks = {name: digest(backup / name) for name in names if (backup / name).exists()}
    (backup / 'sha256.json').write_text(json.dumps(checks))
    print('backup:', backup)
    try:
        for name in names:
            atomic_copy(src / name, APP / name)
        if any(digest(src / name) != digest(APP / name) for name in GATEWAY_FILES):
            raise ValueError('GATEWAY_INSTALL_MISMATCH')
    except BaseException:
        restore_modules(backup, names)
        raise
    print('gateway updated:', names)


def deploy():
    gateway, engine, manifest = changed()
    if not gateway and not engine:
        print('nothing to deploy')
        return
    if (APP.is_symlink() or (APP / 'backups').is_symlink() or (APP / 'runtime').is_symlink()
            or any((APP / name).is_symlink() for name in GATEWAY_FILES)):
        raise ValueError('LINKED_INSTALL_PATH')
    if not (APP / 'vendor').is_dir() or not (APP / 'python-interpreter').is_file():
        raise ValueError('Install the trusted gateway environment first')
    if engine:
        stage_runtime(manifest)
    if gateway:
        deploy_gateway_only(gateway, manifest)
    print('runtime ready:', RUNTIME)


def rollback(backup):
    backup = Path(backup).absolute()
    if backup.resolve() != backup or backup.parent != APP / 'backups':
        raise ValueError('INVALID_BACKUP_DIRECTORY')
    if (backup / 'gateway-only.json').is_file():
        names = json.loads((backup / 'gateway-only.json').read_text())
        if not isinstance(names, list) or any(name not in GATEWAY_FILES for name in names):
            raise ValueError('INVALID_GATEWAY_BACKUP')
        checks = backup / 'sha256.json'
        if checks.exists():
            expected = json.loads(checks.read_text())
            if any(digest(backup / name) != expected.get(name) for name in names if (backup / name).exists()):
                raise ValueError('BACKUP_INTEGRITY_FAILED')
        restore_modules(backup, names)
        print('rolled back from', backup)
        return
    # Legacy full-runtime backups use the prior installer; don't replace a version in use.
    sys.exit('Use the saved historical deployment helper for a legacy full-runtime backup.')


if __name__ == '__main__':
    command = sys.argv[1] if len(sys.argv) > 1 else ''
    if command == 'deploy': deploy()
    elif command == 'rollback' and len(sys.argv) == 3: rollback(sys.argv[2])
    elif command == 'check':
        g, e, _ = changed(); print('gateway:', g or '-', '\nengine:', e or '-')
    else: sys.exit(__doc__)
