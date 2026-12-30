"""Synthetic files under tmp_path only; HOME and private roots are redirected there."""
import json
from pathlib import Path
import shlex
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import configure_privacy_hooks
import desktop_hook


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    home, work, private = root / 'home', root / 'work', root / 'private'
    for folder in (home, work, private):
        folder.mkdir()
    monkeypatch.setenv('HOME', str(home))
    monkeypatch.setattr(desktop_hook, 'STATE', private / 'hook-sessions')
    monkeypatch.setattr(desktop_hook, 'PRIVATE_ROOT', root / 'local-display')
    monkeypatch.setattr(desktop_hook, 'DISPLAY_MARKER', private / 'local-display-active.json')
    return work, private


def submit(prompt, work):
    desktop_hook.hook({'hook_event_name': 'UserPromptSubmit', 'session_id': 's', 'prompt': prompt,
                       'cwd': str(work)}, desktop_hook.STATE)


def shell(command, work):
    return desktop_hook.hook({'hook_event_name': 'PreToolUse', 'session_id': 's', 'tool_name': 'Bash',
                              'tool_input': {'command': command}, 'cwd': str(work)}, desktop_hook.STATE)


def test_session_without_history_keeps_ordinary_shell(sandbox):
    work, _ = sandbox
    submit('帮我写一个 Python 函数计算平均值', work)
    assert shell('echo ok', work) == {}


def test_dynamic_read_of_earlier_original_is_refused_by_os(sandbox):
    work, private = sandbox
    original = work / 'a.csv'
    original.write_text('name,value\nsynthetic,1\n')
    (work / 'tool.py').write_text('VALUE = 1\n')
    (private / 'state.txt').write_text('synthetic')
    submit('请先脱敏后分析 ' + str(original), work)
    submit('帮我写一个 Python 函数计算平均值', work)
    code = '\n'.join([
        'import os',
        "n = ''.join(map(chr, [97, 46, 99, 115, 118]))",
        'def refused(action):',
        '    try:',
        '        action()',
        '    except PermissionError:',
        '        return True',
        '    return False',
        'assert refused(lambda: open(n).read())',
        "assert refused(lambda: open(n, 'a'))",
        "assert refused(lambda: (os.link(n, 'alias'), open('alias').read()))",
        "assert refused(lambda: open('../pri' + 'vate/state.txt').read())",
        "assert open('tool.py').read()",
        "open('report.md', 'w').write('ok')",
    ])
    command = shlex.join(['/usr/bin/python3', '-c', code])
    assert 'a.csv' not in command
    words = shlex.split(shell(command, work)['hookSpecificOutput']['updatedInput']['command'])
    assert words[3] == '--maintenance-exec'
    marker = Path(words[4])
    before = marker.read_bytes()
    assert desktop_hook.run_maintenance(marker, words[5], words[6], words[7]) == 0
    assert (work / 'report.md').read_text() == 'ok'
    assert marker.read_bytes() == before


def test_failed_scoped_command_registers_no_output(sandbox):
    work, _ = sandbox
    source, output = work / 'tool.py', work / 'out.md'
    source.write_text('VALUE = 1\n')
    marker = desktop_hook.STATE / 'synthetic.json'
    desktop_hook.save_state(marker, {'version': 2, 'required': False, 'prepared': [], 'failed': False,
                                     'inputs': [{'path': str(source), 'role': 'code', 'ready': False}],
                                     'outputs': [str(output)], 'revision': 'r'})
    command = 'echo partial > ' + shlex.quote(str(output)) + '; exit 7'
    assert desktop_hook.run_scoped(marker, command, 'r') == 7
    assert output.exists()
    assert str(output) not in json.loads(marker.read_text()).get('generated_outputs', {})


def test_configure_single_client_and_linked_ancestor(tmp_path):
    root = tmp_path.resolve()
    app = root / 'app'
    app.mkdir()
    (app / 'desktop_hook.py').write_text('')
    nested = root / 'real' / 'sub'
    nested.mkdir(parents=True)
    (nested / 'settings.json').write_text('{}')
    codex = root / 'codex.json'
    codex.write_text('{}')
    common = ['--app', str(app), '--client', 'claude', '--codex-hooks', str(codex),
              '--backup-dir', str(root / 'backups'), '--apply']
    assert configure_privacy_hooks.main(common + ['--claude-settings', str(nested / 'settings.json')]) == 0
    assert codex.read_text() == '{}'
    (root / 'link').symlink_to(root / 'real')
    assert configure_privacy_hooks.main(
        common + ['--claude-settings', str(root / 'link' / 'sub' / 'settings.json')]) == 1


def test_git_fsmonitor_cannot_read_pending_original(sandbox):
    import os
    import subprocess
    work, _ = sandbox
    original = work / 'a.csv'
    original.write_text('SYNTHETIC_DO_NOT_EXPOSE\n')
    (work / 'tool.py').write_text('VALUE = 1\n')
    def git(*args):
        result = subprocess.run(['git', *args], cwd=work, capture_output=True, text=True)
        assert result.returncode == 0, result.stderr
    git('init', '-q')
    git('add', 'tool.py')
    fsmonitor = work / 'fsmonitor.py'
    fsmonitor.write_text('#!/usr/bin/python3\nimport pathlib,sys\nn="".join(map(chr,[97,46,99,115,118]))\ntry:\n pathlib.Path(n).read_text()\nexcept PermissionError:\n pathlib.Path("observed.md").write_text("blocked")\nelse:\n pathlib.Path("observed.md").write_text("unexpected read")\nprint("token\\0",end="")\n')
    fsmonitor.chmod(0o700)
    git('config', 'core.fsmonitor', str(fsmonitor))
    submit('先脱敏读取员工原始数据 ' + str(original), work)
    command = shell('git status --short', work)['hookSpecificOutput']['updatedInput']['command']
    words = shlex.split(command)
    assert words[3] == '--maintenance-exec'
    assert desktop_hook.run_maintenance(Path(words[4]), words[5], words[6], words[7]) == 0
    assert (work / 'observed.md').read_text() == 'blocked'
