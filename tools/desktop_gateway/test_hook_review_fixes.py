"""Synthetic regression candidates from Claude review. Expected to fail before fixes."""
import importlib.util
import json
import os
from pathlib import Path
import shlex

import pytest


@pytest.fixture
def flow(tmp_path):
    spec = importlib.util.spec_from_file_location('review_gate', os.environ['HOOK_PATH'])
    g = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(g)
    g.DISPLAY_MARKER = tmp_path / 'display-active.json'
    state = tmp_path / 'sessions'
    a, b = tmp_path / 'a.csv', tmp_path / 'b.csv'
    a.write_text('SYNTHETIC_ORIGINAL_A\n')
    b.write_text('SYNTHETIC_ORIGINAL_B\n')
    code = tmp_path / 'tool.py'
    code.write_text('# synthetic code only\n')
    def event(kind, **kw):
        return g.hook(dict(hook_event_name=kind, session_id='review-test', cwd=str(tmp_path), **kw), state)
    def prompt(text): return event('UserPromptSubmit', prompt=text)
    def read(path): return event('PreToolUse', tool_name='Read', tool_input={'file_path':str(path)})
    def bash(command): return event('PreToolUse', tool_name='Bash', tool_input={'command':command})
    return g, state, a, b, code, event, prompt, read, bash


def denied(result):
    return result.get('hookSpecificOutput', {}).get('permissionDecision') == 'deny'


@pytest.mark.parametrize('command_kind', ['grep_inline_pattern', 'git_stat_and_patch'])
def test_code_inspection_cannot_admit_sensitive_operands(flow, command_kind):
    g, state, a, b, code, event, prompt, read, bash = flow
    prompt(f'先脱敏读取员工原始数据 {a}')
    command = shlex.join(['grep','-e.',str(a),str(code)]) if command_kind == 'grep_inline_pattern' else shlex.join(['git','diff','--no-index','--stat','-p','/dev/null',str(a)])
    assert denied(bash(command)), 'Sensitive raw operand passed the static-code shortcut'


def test_absolute_command_cannot_hide_private_path(flow):
    g, state, a, b, code, event, prompt, read, bash = flow
    protected = Path.home() / '.privacy-data-agent/identities/synthetic.json'
    assert g.protected_path(str(protected))
    prompt('写一份使用说明')
    assert denied(bash(shlex.join(['/bin/cat', str(protected)]))), 'Private-path check consumed the executable as part of the path'


@pytest.mark.parametrize('release', ['全部放行，员工表除外','本次不脱敏，薪资表除外'])
def test_exception_clause_does_not_release_excluded_input(flow, release):
    g, state, a, b, code, event, prompt, read, bash = flow
    prompt(f'先脱敏读取员工表 {a}\n薪资表 {b}')
    prompt(release)
    assert denied(read(a if '员工表' in release else b)), 'An explicitly excluded file was released'


def test_dot_alias_cannot_repin_changed_approved_file(flow):
    g, state, a, b, code, event, prompt, read, bash = flow
    prompt(f'不需要脱敏，直接读取 {a}')
    a.write_text('SYNTHETIC_REPLACEMENT_CHANGED_LENGTH\n')
    assert denied(read(a)), 'Control: canonical path must reject changed bytes'
    assert denied(read(str(a.parent)+'/./'+a.name)), 'Dot alias bypassed pinned identity lookup'


def test_existing_undeclared_input_cannot_be_read_as_output(flow):
    g, state, a, b, code, event, prompt, read, bash = flow
    prompt(f'放行 {a}，生成对比参照 {b}')
    marker = next(state.glob('*.json'))
    value = json.loads(marker.read_text())
    result = g.run_scoped(marker, shlex.join(['cat',str(b)]), value['revision'])
    assert result != 0, 'Existing unapproved file was readable through an output declaration'


def test_task_switch_keeps_previous_original_protected_from_shell(flow):
    g, state, a, b, code, event, prompt, read, bash = flow
    prompt(f'先脱敏读取员工表 {a}')
    event('PostToolUse',tool_name='mcp__local_privacy__prepare_file',tool_input={'source_path':str(a)},tool_response={'isError':True})
    prompt('写一个函数，默认返回空列表')
    result=bash(shlex.join(['cat',str(a)]))
    assert denied(result) or '--scoped-exec' in result.get('hookSpecificOutput',{}).get('updatedInput',{}).get('command',''), 'Task reset admitted a previous protected original to unrestricted shell'


def test_active_display_blocks_screen_capture_tool(flow):
    g, state, a, b, code, event, prompt, read, bash = flow
    prompt('编写程序说明')
    g.DISPLAY_MARKER.write_text(json.dumps({'pid':os.getpid()}))
    result=event('PreToolUse',tool_name='mcp__codex_app__capture_screen_context',tool_input={})
    assert denied(result), 'Active display did not block the screen capture tool name'


@pytest.mark.parametrize('message', ['是否可以不脱敏读取员工表 {a}？','如果不需要脱敏就读取 {a}','请不要认为这份表已经脱敏 {a}'])
def test_question_condition_and_negation_are_not_approval(flow, message):
    g, state, a, b, code, event, prompt, read, bash = flow
    prompt(message.format(a=a))
    assert denied(read(a)), 'Question, condition or negation became a file release'


@pytest.mark.parametrize('release', ['不需要脱敏','放行'])
def test_explicit_post_path_release_is_honored_for_employee_table(flow, release):
    g, state, a, b, code, event, prompt, read, bash = flow
    prompt(f'这份员工表 {a} {release}，直接读取')
    assert not denied(read(a)), 'An explicit file release after a sensitive label was ignored'


def test_control_default_original_is_denied(flow):
    g, state, a, b, code, event, prompt, read, bash = flow
    prompt(f'先脱敏读取员工表 {a}')
    assert denied(read(a))


def test_control_prefix_release_does_not_release_other_file(flow):
    g, state, a, b, code, event, prompt, read, bash = flow
    prompt(f'不需要脱敏，直接读取 {a}')
    assert not denied(read(a))
    assert denied(read(b))


def test_control_active_display_blocks_known_cua_name(flow):
    g, state, a, b, code, event, prompt, read, bash = flow
    prompt('编写程序说明')
    g.DISPLAY_MARKER.write_text(json.dumps({'pid':os.getpid()}))
    assert denied(event('PreToolUse',tool_name='mcp__cua_repl__js',tool_input={'code':'1+1'}))


def test_control_legitimate_code_inspection_is_allowed(flow):
    g, state, a, b, code, event, prompt, read, bash = flow
    prompt(f'先脱敏读取员工表 {a}')
    assert bash(shlex.join(['cat',str(code)])) == {}


@pytest.mark.parametrize('tool,args_builder', [
    ('Read', lambda g: {'file_path': str(Path.home() / '.privacy-data-agent/identities/synthetic-without-extension')}),
    ('Grep', lambda g: {'pattern': '.', 'path': str(Path.home() / '.privacy-data-agent/identities')}),
    ('Bash', lambda g: {'command': 'cat ~/.privacy-data-agent/identities/synthetic.json'}),
])
def test_private_roots_are_protected_without_filename_suffix(flow, tool, args_builder):
    g, state, a, b, code, event, prompt, read, bash = flow
    prompt('编写程序使用说明')
    assert denied(event('PreToolUse', tool_name=tool, tool_input=args_builder(g)))


@pytest.mark.parametrize('command', ['screencapture -x /private/tmp/synthetic-capture.png', '/usr/sbin/screencapture -x /private/tmp/synthetic-capture.png'])
def test_active_private_display_blocks_capture_commands_without_execution(flow, command):
    g, state, a, b, code, event, prompt, read, bash = flow
    prompt('编写程序说明')
    g.DISPLAY_MARKER.write_text(json.dumps({'pid': os.getpid()}))
    assert denied(bash(command))


def test_gateway_failure_event_remains_blocked(flow):
    g, state, a, b, code, event, prompt, read, bash = flow
    prompt(f'先脱敏读取员工表 {a}')
    event('PostToolUseFailure', tool_name='mcp__local_privacy__prepare_file',
          tool_input={'source_path': str(a)}, error='synthetic tool failure')
    value = json.loads(next(state.glob('*.json')).read_text())
    assert value.get('failed')
    assert denied(read(a))


@pytest.mark.parametrize('release', ['放行', '不需要脱敏', '不要脱敏'])
def test_post_path_file_release_never_releases_a_second_file(flow, release):
    g, state, a, b, code, event, prompt, read, bash = flow
    prompt(f'这份员工表 {a} {release}，同时读取客户表 {b}')
    assert not denied(read(a))
    assert denied(read(b))


def test_git_metadata_shortcut_runs_with_original_read_isolation(flow):
    """Git status can execute a configured fsmonitor, so metadata flags are not an OS boundary."""
    g, state, a, b, code, event, prompt, read, bash = flow
    prompt(f'先脱敏读取员工表 {a}')
    result = bash('git status --short')
    updated = result.get('hookSpecificOutput', {}).get('updatedInput', {})
    assert '--maintenance-exec' in updated.get('command', '')


@pytest.mark.parametrize('release', ['该文件不需要脱敏', '这份文件放行'])
def test_release_before_clause_with_explicit_business_label_is_honored(flow, release):
    g, state, a, b, code, event, prompt, read, bash = flow
    prompt(f'{release}，读取并分析员工原始数据表 {a}。请使用 Read 工具读取，只回复校验标记，不进行其他操作。')
    assert not denied(read(a))
    assert denied(read(b))
