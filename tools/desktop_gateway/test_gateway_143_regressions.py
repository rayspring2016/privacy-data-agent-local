"""Gateway 1.4.3 regressions. Synthetic files under tmp_path only; HOME and state are redirected there."""
import hashlib
import importlib.util
import json
from pathlib import Path

import pytest

CODEX = '/synthetic/.codex/sessions/rollout.jsonl'
CLEAN_LOG = ('子智能体\nprivacy_client_verify\n22:18\n当前无法补跑。functions.exec、rtk bypass 均被隐私 Hook 拦截：\n'
             'listen EPERM: operation not permitted /private/tmp/aim-x/srt-mux-1.sock\n'
             'LOCAL_PRIVACY_MAINTENANCE_FAILED\n未读取业务原件、映射或实名输出；\n'
             'def total(rows):\n\treturn sum(rows)\n650 passed, 5 warnings in 11.96s\n版本号是 1.4.3\n'
             'policy={"salary":"mask"}\n')
TABLES = {
    'tab_header': '姓名\t部门\t月薪\t绩效\n张三\t人力\t18000\tB\n李四\t财务\t22000\tA\n',
    'tab_headerless': '张三\t人力\t18000\n李四\t财务\t22000\n',
    'space_header': '姓名 部门 绩效等级\n张三 人力 B\n',
    'comma_header': '工号,姓名,岗位\nA01,张三,招聘\n',
    'markdown': '| 姓名 | 岗位 |\n| --- | --- |\n| 张三 | 招聘 |\n',
    'space_headerless': '张三 人力 18000\n李四 财务 22000\n',
    'salary_sentence': '张三本次调薪后月薪 18000，李四维持不变。\n',
}


@pytest.fixture
def gate(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location('gateway_143_gate', Path(__file__).with_name('desktop_hook.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    root = tmp_path.resolve()
    (root / 'work').mkdir()
    monkeypatch.setenv('HOME', str(root / 'home'))
    monkeypatch.setattr(module, 'STATE', root / 'private' / 'hook-sessions')
    monkeypatch.setattr(module, 'DISPLAY_MARKER', root / 'private' / 'display.json')
    return module, root


def send(module, root, kind, session='s', **kwargs):
    return module.hook({'hook_event_name': kind, 'session_id': session, 'cwd': str(root / 'work'), **kwargs},
                       module.STATE)


def prompt(module, root, text, turn='p1', session='s'):
    return send(module, root, 'UserPromptSubmit', session, turn_id=turn, transcript_path=CODEX, prompt=text)


def shell(module, root, command, turn='p1', **kwargs):
    return send(module, root, 'PreToolUse', turn_id=turn, tool_name='Bash', tool_input={'command': command}, **kwargs)


def marker(module, session='s'):
    return module.STATE / (hashlib.sha256(session.encode()).hexdigest() + '.json')


def state_of(module, session='s'):
    return json.loads(marker(module, session).read_text())


def denied(result):
    return result.get('hookSpecificOutput', {}).get('permissionDecision') == 'deny'


def isolated(result):
    return '--maintenance-exec' in result.get('hookSpecificOutput', {}).get('updatedInput', {}).get('command', '')


def original_file(root):
    path = root / 'work' / 'synthetic.csv'
    path.write_text('name,value\nsynthetic,1\n')
    return path


def paste(root, content, name='orca-paste-a.txt'):
    folder = root / 'home' / 'Library' / 'Application Support' / 'orca' / 'agent-session-attachments' / 's1'
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_text(content)
    return path


def protected(module, path, session='s'):
    value = state_of(module, session)
    return str(path) in set(value.get('protected_inputs', [])) | {v['path'] for v in value.get('inputs', [])}


def history_session(module, root):
    """The incident: an original from an earlier task, then an ordinary maintenance turn."""
    original = original_file(root)
    prompt(module, root, f'先脱敏读取员工表 {original}')
    prompt(module, root, '帮我写一个 Python 函数计算平均值', turn='p2')
    assert not state_of(module)['required'] and state_of(module)['protected_inputs'] == [str(original)]
    return original


@pytest.mark.parametrize('extra', [{}, {'turn_id': 'child', 'agent_id': 'c1'}])
def test_incident_session_runs_harmless_inspection_directly(gate, extra):
    module, root = gate
    history_session(module, root)
    (root / 'work' / 'tool.py').write_text('VALUE = 1\n')
    for command in ['pwd', 'cat tool.py', 'grep -n VALUE tool.py']:
        assert send(module, root, 'PreToolUse', tool_name='Bash', tool_input={'command': command},
                    **{'turn_id': 'p2', **extra}) == {}, command


def test_incident_session_still_isolates_or_refuses_everything_else(gate):
    module, root = gate
    original = history_session(module, root)
    assert denied(shell(module, root, f'cat {original}', turn='p2'))
    for command in ['git status', 'python3 tool.py', 'cat synthetic.*', 'pwd; python3 tool.py']:
        result = shell(module, root, command, turn='p2')
        assert isolated(result) or denied(result), command


def test_child_agent_can_report_back_but_not_read_the_original(gate):
    module, root = gate
    original = original_file(root)
    prompt(module, root, f'先脱敏读取员工表 {original}')
    child = dict(turn_id='child', agent_id='c1')
    assert send(module, root, 'PreToolUse', tool_name='collaborationsend_message',
                tool_input={'message': 'synthetic'}, **child) == {}
    assert denied(send(module, root, 'PreToolUse', tool_name='Read', tool_input={'file_path': str(original)}, **child))


@pytest.mark.parametrize('name', TABLES)
def test_pasted_personnel_table_stays_protected(gate, name):
    module, root = gate
    attachment = paste(root, TABLES[name])
    prompt(module, root, f'{attachment} 帮我分析一下')
    assert state_of(module)['required'] and protected(module, attachment)


@pytest.mark.parametrize('words', ['请先脱敏再分析', '帮我脱敏一下', '分析这份员工薪酬数据', '这是工资表，看一下',
                                   '这里面是敏感信息'])
def test_prompt_asking_for_protection_beats_a_clean_paste_and_persists(gate, words):
    module, root = gate
    attachment = paste(root, CLEAN_LOG)
    prompt(module, root, f'{words} {attachment}')
    assert protected(module, attachment)
    prompt(module, root, '帮我写一个 Python 函数计算平均值', turn='p2')
    assert str(attachment) in state_of(module)['protected_inputs']


@pytest.mark.parametrize('words', ['帮我看一下', '修复脱敏网关的这个 hook 报错'])
def test_pasted_log_is_not_an_original(gate, words):
    module, root = gate
    attachment = paste(root, CLEAN_LOG)
    prompt(module, root, f'{words} {attachment}')
    assert not state_of(module)['required'] and not protected(module, attachment)


def test_reading_a_pasted_log_does_not_lock_the_session(gate):
    module, root = gate
    attachment = paste(root, CLEAN_LOG)
    prompt(module, root, f'帮我看一下 {attachment}')
    assert send(module, root, 'PreToolUse', turn_id='p1', tool_name='Read',
                tool_input={'file_path': str(attachment)}) == {}
    assert not state_of(module)['required']


@pytest.mark.parametrize('content,kept', [(CLEAN_LOG, False), ('联系人：张三，电话 13800000001\n', True),
                                          (TABLES['tab_header'], True)])
def test_session_already_locked_by_a_paste_is_re_evaluated(gate, content, kept):
    module, root = gate
    attachment = paste(root, content)
    module.save_state(marker(module), {'version': 2, 'required': False, 'inputs': [], 'outputs': [],
                                       'prepared': [], 'failed': False, 'protected_inputs': [str(attachment)]})
    prompt(module, root, '帮我写一个 Python 函数计算平均值')
    assert (str(attachment) in state_of(module)['protected_inputs']) is kept


def test_codex_is_told_once_to_request_native_approval(gate):
    module, root = gate
    original = original_file(root)
    first = prompt(module, root, f'先脱敏读取员工表 {original}')
    assert 'require_escalated' in json.dumps(first)
    assert 'require_escalated' not in json.dumps(prompt(module, root, '帮我写一个 Python 函数', turn='p2'))
    claude = send(module, root, 'UserPromptSubmit', 'claude', prompt=f'先脱敏读取员工表 {original}',
                  transcript_path='/synthetic/.claude/projects/x/y.jsonl')
    assert 'require_escalated' not in json.dumps(claude)


def test_sandbox_that_never_started_asks_for_native_approval(gate, monkeypatch, capsys):
    module, root = gate
    history_session(module, root)

    class Failed:
        returncode = 1

    monkeypatch.setattr(module.subprocess, 'run', lambda *args, **kwargs: Failed())
    revision = state_of(module)['revision']
    assert module.run_maintenance(marker(module), 'true', revision, str(root / 'work')) == 1
    assert 'LOCAL_PRIVACY_SANDBOX_START_FAILED' in capsys.readouterr().err


def test_command_exit_code_is_not_reported_as_a_privacy_failure(gate, capsys):
    """Needs the real sandbox runtime."""
    module, root = gate
    history_session(module, root)
    revision = state_of(module)['revision']
    assert module.run_maintenance(marker(module), 'echo ran > out.md; exit 3', revision, str(root / 'work')) == 3
    assert (root / 'work' / 'out.md').read_text() == 'ran\n'
    error = capsys.readouterr().err
    assert 'FAILED' not in error and '3' in error
