"""Synthetic checks for configure_privacy_hooks.py; never touches real client configuration."""
import importlib.util
import json
import os
from pathlib import Path
import stat
import subprocess

import pytest


@pytest.fixture
def setup(tmp_path):
    spec = importlib.util.spec_from_file_location('hook_config', Path(__file__).with_name('configure_privacy_hooks.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    root = tmp_path.resolve()
    app = root / 'app'
    app.mkdir()
    (app / 'desktop_hook.py').write_text('print("{}")\n')
    claude, codex = root / 'settings.json', root / 'hooks.json'
    other = {'matcher': '*', 'hooks': [{'type': 'command', 'command': 'synthetic-other-hook'}]}
    claude.write_text(json.dumps({'env': {'SYNTHETIC_TOKEN': 'placeholder'}, 'hooks': {'PreToolUse': [other]}}))
    codex.write_text(json.dumps({'hooks': {}}))
    argv = ['--app', str(app), '--claude-settings', str(claude), '--codex-hooks', str(codex),
            '--backup-dir', str(root / 'backups')]
    return module, root, app, claude, codex, other, argv


def test_check_only_does_not_write(setup, capsys):
    module, root, app, claude, codex, other, argv = setup
    before = claude.read_bytes(), codex.read_bytes()
    assert module.main(argv) == 0
    assert (claude.read_bytes(), codex.read_bytes()) == before
    assert not (root / 'backups').exists()
    assert 'placeholder' not in capsys.readouterr().out


def test_apply_preserves_other_settings_and_is_idempotent(setup, capsys):
    module, root, app, claude, codex, other, argv = setup
    original = claude.read_bytes()
    assert module.main(argv + ['--apply']) == 0
    assert json.loads(capsys.readouterr().out)['changed_events'] == 7
    value = json.loads(claude.read_text())
    assert value['env'] == {'SYNTHETIC_TOKEN': 'placeholder'}
    assert value['hooks']['PreToolUse'][0] == other and len(value['hooks']['PreToolUse']) == 2
    assert stat.S_IMODE(claude.stat().st_mode) == 0o600
    assert next((root / 'backups').glob('*/claude.orig')).read_bytes() == original
    assert module.main(argv + ['--apply']) == 0
    assert json.loads(capsys.readouterr().out)['changed_events'] == 0


def test_broken_hook_script_yields_a_refusal(setup):
    module, root, app, *_ = setup
    (app / 'desktop_hook.py').write_text('raise SystemExit(3)\n')
    result = subprocess.run(['/bin/sh', '-c', module.hook_command(app, 'PreToolUse')], input='{}',
                            capture_output=True, text=True)
    assert json.loads(result.stdout)['hookSpecificOutput']['permissionDecision'] == 'deny'


@pytest.mark.parametrize('link', ['symlink', 'hardlink'])
def test_linked_configuration_is_rejected(setup, link):
    module, root, app, claude, codex, other, argv = setup
    target = root / 'linked.json'
    if link == 'symlink':
        target.symlink_to(claude)
    else:
        os.link(claude, target)
    before = claude.read_bytes()
    argv[argv.index('--claude-settings') + 1] = str(target)
    assert module.main(argv + ['--apply']) == 1
    assert claude.read_bytes() == before


def test_selecting_claude_preserves_codex_bytes(setup, capsys):
    module, root, app, claude, codex, other, argv = setup
    before = codex.read_bytes()
    assert module.main(argv + ['--apply', '--client', 'claude']) == 0
    assert codex.read_bytes() == before
    assert json.loads(capsys.readouterr().out)['changed_events'] == 4


def test_symlinked_ancestor_is_rejected(setup):
    module, root, app, claude, codex, other, argv = setup
    actual = root / 'actual'
    (actual / 'nested').mkdir(parents=True)
    config = actual / 'nested/settings.json'
    config.write_text(claude.read_text())
    linked = root / 'linked-ancestor'
    linked.symlink_to(actual, target_is_directory=True)
    argv[argv.index('--claude-settings') + 1] = str(linked / 'nested/settings.json')
    before = config.read_bytes()
    assert module.main(argv + ['--apply']) == 1
    assert config.read_bytes() == before


def test_config_transaction_rolls_back_first_client_when_second_write_fails(setup, monkeypatch):
    module, root, app, claude, codex, other, argv = setup
    claude.chmod(0o640)
    before = claude.read_bytes(), codex.read_bytes()
    write = module.atomic_write
    def fail_second(path, data, mode):
        if path == codex:
            raise OSError('synthetic write failure')
        return write(path, data, mode)
    monkeypatch.setattr(module, 'atomic_write', fail_second)
    assert module.main(argv + ['--apply']) == 1
    assert (claude.read_bytes(), codex.read_bytes()) == before
    assert stat.S_IMODE(claude.stat().st_mode) == 0o640
