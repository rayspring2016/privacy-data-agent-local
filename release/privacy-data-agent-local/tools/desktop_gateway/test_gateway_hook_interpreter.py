"""The hook runs under the system Python (3.9 on macOS); a command must never crash it into a refusal.

Each call goes through a real subprocess so that interpreter's glob and regex rules apply. Synthetic files only."""
import json
import os
from pathlib import Path
import subprocess

import pytest

SYSTEM_PYTHON = '/usr/bin/python3'
pytestmark = pytest.mark.skipif(not os.path.exists(SYSTEM_PYTHON), reason='no system interpreter')

BRACKETS = ['[ -f privacy-data-agent-local-v1.16.0-gateway-1.4.7.zip ] && echo present',
            'cd . && [ -f my-data-file.zip ] && shasum -a 256 -c my-data-file.zip.sha256',
            'grep -n "x[y-d]" tool.py', 'ls "report[z-a].md"', 'echo "[9-0]" > note.txt']


@pytest.fixture
def run(tmp_path):
    root = tmp_path.resolve()
    home, work = root / 'home', root / 'work'
    for folder in (home, work):
        folder.mkdir()
    (work / 'salary.xlsx').write_bytes(b'synthetic')
    (work / 'tool.py').write_text('VALUE = 1\n')

    def call(kind, **event):
        payload = dict(hook_event_name=kind, session_id='s', cwd=str(work), **event)
        done = subprocess.run([SYSTEM_PYTHON, '-I', str(Path(__file__).with_name('desktop_hook.py'))],
                              input=json.dumps(payload), capture_output=True, text=True,
                              env={'HOME': str(home), 'PATH': '/usr/bin:/bin'}, timeout=60, check=True)
        return json.loads(done.stdout)

    return call, work


def refusal(result):
    output = result.get('hookSpecificOutput', {})
    return output.get('permissionDecisionReason') if output.get('permissionDecision') == 'deny' else None


@pytest.mark.parametrize('command', BRACKETS)
@pytest.mark.parametrize('prompt', ['帮我做一个汇总表', '{work}/salary.xlsx 放行,按部门汇总',
                                    '先脱敏分析员工表 {work}/salary.xlsx'])
def test_brackets_in_a_command_are_not_a_refusal(run, prompt, command):
    call, work = run
    call('UserPromptSubmit', prompt=prompt.format(work=work))
    result = call('PreToolUse', tool_name='Bash', tool_input={'command': command}, tool_use_id='t1')
    assert refusal(result) is None


def test_a_closed_original_stays_closed_next_to_such_brackets(run):
    call, work = run
    call('UserPromptSubmit', prompt=f'先脱敏分析员工表 {work}/salary.xlsx')
    result = call('PreToolUse', tool_name='Bash', tool_input={'command': '[ -f a-z-d ] ; head salary.xlsx'})
    assert refusal(result)


def test_an_internal_error_says_it_is_one(run):
    call, work = run
    call('UserPromptSubmit', prompt='帮我做一个汇总表')
    marker = next((Path(work).parent / 'home/.local/share/ai-file-privacy').rglob('*.json'))
    marker.write_text('{not json')
    result = call('PreToolUse', tool_name='Bash', tool_input={'command': 'python3 tool.py'})
    assert 'LOCAL_PRIVACY_HOOK_ERROR' in refusal(result)
