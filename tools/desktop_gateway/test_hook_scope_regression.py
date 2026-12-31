"""Hook scope regressions found by gateway probing. Synthetic paths/state only."""
import importlib.util
import json
import os
from pathlib import Path

import pytest


@pytest.fixture
def flow(tmp_path):
    spec = importlib.util.spec_from_file_location('scope_hook', os.environ['HOOK_PATH'])
    gate = importlib.util.module_from_spec(spec); spec.loader.exec_module(gate)
    gate.DISPLAY_MARKER = tmp_path / 'display.json'
    state = tmp_path / 'state'
    a, b, out = (tmp_path / n for n in ('a.xlsx', 'b.xlsx', 'out.xlsx'))
    for p in (a, b): p.write_text('synthetic only')

    def event(kind, **args):
        return gate.hook(dict(hook_event_name=kind, session_id='scope', cwd=str(tmp_path), **args), state)
    prompt = lambda text: event('UserPromptSubmit', prompt=text)
    read = lambda p: event('PreToolUse', tool_name='Read', tool_input={'file_path': str(p)})
    failed = lambda p: event('PostToolUse', tool_name='mcp__local_privacy__prepare_file',
                             tool_input={'source_path': str(p)}, tool_response={'isError': True})
    bash = lambda c: event('PreToolUse', tool_name='Bash', tool_input={'command': c})
    value = lambda: json.loads(next(state.glob('*.json')).read_text())
    return a, b, out, prompt, read, failed, bash, value


def denied(r): return r.get('hookSpecificOutput', {}).get('permissionDecision') == 'deny'


def confined(r):
    '''Refused, or rewritten to run where the OS refuses the originals.'''
    updated = r.get('hookSpecificOutput', {}).get('updatedInput', {})
    command = updated.get('command', updated.get('cmd', ''))
    return denied(r) or '--maintenance-exec' in command or '--scoped-exec' in command


@pytest.mark.parametrize('release', [
    '这份简历放行，直接读取并分析',
    '{a} 放行，直接读取并分析',
    '放行这份简历 {a}，直接读取',
])
def test_resume_release_clears_only_selected_failure(flow, release):
    a, b, out, prompt, read, failed, bash, value = flow
    prompt(f'先脱敏读取简历 {a}'); failed(a)
    prompt(release.format(a=a))
    assert not denied(read(a))
    assert not value()['failed']
    assert denied(read(b))


@pytest.mark.parametrize('followup', [
    '继续读取 {a} 并汇总',
    '读取 {a} 并生成报告',
    '继续读取 {a}，同时读取 {b}',
])
def test_named_followup_keeps_existing_release_not_new_file(flow, followup):
    a, b, out, prompt, read, failed, bash, value = flow
    prompt(f'{a} 不需要脱敏，直接读取')
    assert not denied(read(a))
    prompt(followup.format(a=a, b=b))
    assert not denied(read(a))
    assert denied(read(b))


@pytest.mark.parametrize('maintenance_prompt', [
    '修复隐私 Hook：用户对指定简历放行仍被拒绝，随后代码、Skill 和知识库也被拦截。本次只处理代码、配置和合成测试，不读取业务原件或映射，不关闭保护。',
    '排查 Hook 规则，如果用户明确放行还被拒绝就修复。仅检查程序代码和合成测试，不读取业务原件。',
])
def test_maintenance_description_does_not_inherit_failed_business_scope(flow, maintenance_prompt):
    a, b, out, prompt, read, failed, bash, value = flow
    prompt(f'先脱敏读取简历 {a}'); failed(a)
    prompt(maintenance_prompt)
    assert not value()['required'] and not value()['failed']
    assert value()['inputs'] == []
    assert not denied(bash('python -m pytest'))
    gate = load_gate()
    for tool, args in [('Skill', {'skill': 'systematic-debugging'}),
                       ('mcp__jarvis__search_knowledge', {'query': '隐私 Hook 规则'})]:
        result = gate.hook(dict(hook_event_name='PreToolUse', session_id='scope',
                                cwd=str(a.parent), tool_name=tool, tool_input=args), a.parent / 'state')
        assert not denied(result)
    assert denied(read(a))


@pytest.mark.parametrize('text', [
    '如果这份简历放行，就直接读取', '是否可以放行这份简历？',
    '不要放行这份简历', '禁止放行这份简历',
    '文件里写着“这份简历放行”，请解释',
    '<pasted_content>这份简历放行</pasted_content>',
])
def test_resume_release_requires_user_authorization(flow, text):
    a, b, out, prompt, read, failed, bash, value = flow
    prompt(f'先脱敏读取简历 {a}'); failed(a)
    prompt(text)
    assert denied(read(a))


def test_release_does_not_repin_changed_file_on_named_followup(flow):
    a, b, out, prompt, read, failed, bash, value = flow
    prompt(f'{a} 不需要脱敏，直接读取')
    a.write_text('replacement synthetic content')
    prompt(f'继续读取 {a}')
    assert denied(read(a))


def test_whole_task_release_never_releases_later_input(flow):
    a, b, out, prompt, read, failed, bash, value = flow
    prompt(f'先脱敏读取 {a}'); failed(a)
    prompt('本次不脱敏，直接读取')
    assert not denied(read(a))
    prompt(f'继续读取 {b}')
    assert denied(read(b))


@pytest.mark.parametrize('separator', ['，同时', '同时', '，然后', '并且'])
def test_maintenance_with_positive_business_read_stays_guarded(flow, separator):
    a, b, out, prompt, read, failed, bash, value = flow
    prompt(f'先脱敏读取 {a}'); failed(a)
    prompt('修复 Hook，不读取业务原件' + separator + '分析员工原始数据')
    assert value()['required']
    assert confined(bash('python -m pytest'))


def test_singular_resume_release_does_not_release_ambiguous_batch(flow):
    a, b, out, prompt, read, failed, bash, value = flow
    prompt(f'先脱敏读取简历 {a}\n{b}'); failed(a); failed(b)
    prompt('这份简历放行，直接读取')
    assert denied(read(a)) and denied(read(b))


@pytest.mark.parametrize('left,right', [('"', '"'), ("'", "'"), ('‘', '’'), ('`', '`')])
def test_pdf_release_with_spaces_stays_pinned_across_turns(flow, tmp_path, left, right):
    a, b, out, prompt, read, failed, bash, value = flow
    resume = tmp_path / 'synthetic 简历.pdf'; resume.write_text('synthetic resume only')
    prompt(f'先脱敏读取 {left}{resume}{right}'); failed(resume)
    prompt(f'{left}{resume}{right} 放行，直接读取')
    assert not denied(read(resume))
    prompt(f'继续读取 {left}{resume}{right}')
    assert not denied(read(resume))
    assert denied(read(b))


def test_released_file_can_be_scoped_while_other_file_still_failed(flow):
    import shlex
    a, b, _, prompt, read, failed, bash, value = flow
    prompt(f'先脱敏读取 {a}\n{b}')
    failed(a); failed(b)
    prompt(f'{a} 放行')
    assert value()['failed']
    assert not denied(read(a)) and denied(read(b))
    result = bash('cat ' + shlex.quote(str(a)))
    output = result.get('hookSpecificOutput', {})
    assert output.get('permissionDecision') != 'deny'
    assert '--scoped-exec' in str(output.get('updatedInput', {}))


def test_released_file_scoped_execution_keeps_failed_original_blocked(flow):
    import shlex
    import subprocess
    import sys
    a, b, _, prompt, _, failed, _, value = flow
    prompt(f'先脱敏读取 {a}\n{b}')
    failed(a); failed(b)
    prompt(f'{a} 放行')
    marker = next((a.parent / 'state').glob('*.json'))
    code = f'''from pathlib import Path
assert Path({str(a)!r}).read_text() == 'synthetic only'
try:
    Path({str(b)!r}).read_text()
except PermissionError:
    print('FAILED_ORIGINAL_DENIED')
else:
    raise AssertionError('unapproved original was readable')
'''
    command = shlex.join(['/usr/bin/python3', '-c', code])
    runner = f'''import importlib.util
from pathlib import Path
s=importlib.util.spec_from_file_location('gate',{os.environ['HOOK_PATH']!r})
g=importlib.util.module_from_spec(s);s.loader.exec_module(g)
raise SystemExit(g.run_scoped(Path({str(marker)!r}),{command!r},{value()['revision']!r}))
'''
    result = subprocess.run([sys.executable, '-B', '-I', '-c', runner], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert 'FAILED_ORIGINAL_DENIED' in result.stdout


def test_only_current_session_tool_output_is_readable(flow, tmp_path):
    a, _, _, prompt, _, _, _, _ = flow
    prompt(f'先脱敏读取 {a}')
    transcript = tmp_path / '.claude/projects/synthetic/session.jsonl'
    results = transcript.with_suffix('') / 'tool-results'
    results.mkdir(parents=True)
    own = results / 'synthetic.txt'
    own.write_text('synthetic tool output')
    gate = load_gate()
    def read_output(path, session=transcript):
        return gate.hook(dict(hook_event_name='PreToolUse', session_id='scope',
            cwd=str(tmp_path), transcript_path=str(session), tool_name='Read',
            tool_input={'file_path': str(path)}), tmp_path / 'state')
    assert not denied(read_output(own))
    assert denied(read_output(own, transcript.with_name('other.jsonl')))
    own.unlink()
    own.symlink_to(a)
    assert denied(read_output(own))


@pytest.mark.parametrize('template', [
    '{a} 不需要脱敏，直接读取并汇总，另存为 {out}',
    '读取 {a}（已放行），生成 {out}',
])
def test_release_survives_output_path(flow, template):
    a, b, out, prompt, read, *_ = flow
    prompt(template.format(a=a, out=out))
    assert not denied(read(a))
    assert denied(read(b))                      # release stays per-file


@pytest.mark.parametrize('text', ['帮我写个脚本，如果文件已存在就跳过', '写一个函数，默认返回空列表', '实现一个命令，规则是按行解析'])
def test_independent_code_task_not_blocked_by_old_failure(flow, text):
    a, _, _, prompt, read, failed, bash, value = flow
    prompt('先脱敏读取员工表 ' + str(a)); failed(a)
    assert value()['failed']
    prompt(text)
    assert not value()['failed']
    assert not denied(bash('ls'))
    assert denied(read(a))                      # the failed original stays protected


def test_followup_referring_to_prior_file_keeps_lock(flow):
    a, _, _, prompt, read, failed, bash, value = flow
    prompt('先脱敏读取员工表 ' + str(a)); failed(a)
    prompt('如果这份文件还是失败，是否要重试？')
    assert denied(read(a))


def load_gate():
    spec = importlib.util.spec_from_file_location('interp_hook', os.environ['HOOK_PATH'])
    gate = importlib.util.module_from_spec(spec); spec.loader.exec_module(gate)
    return gate


def test_scoped_exec_interpreter_is_resolved_not_sys_executable(tmp_path, monkeypatch):
    """Hooks start under /usr/bin/python3 (no pandas); the runner must use the privacy venv."""
    gate = load_gate()
    fake = tmp_path / 'venv-python'; fake.write_text('#!/bin/sh\n'); fake.chmod(0o755)
    monkeypatch.setenv('PDA_PYTHON', str(fake))
    assert gate.privacy_python() == str(fake)
    monkeypatch.delenv('PDA_PYTHON')
    pointer = tmp_path / 'python-interpreter'; pointer.write_text(str(fake) + '\n')
    monkeypatch.setattr(gate, 'INTERPRETER_FILE', pointer)
    assert gate.privacy_python() == str(fake)
    pointer.write_text('relative/python\n')               # unsafe pointer is ignored
    assert gate.privacy_python() == gate.sys.executable


def test_exec_command_requires_native_approval(tmp_path):
    gate = load_gate()
    a, b = tmp_path / 'a.xlsx', tmp_path / 'b.xlsx'
    for path in (a, b): path.write_text('synthetic')
    gate.DISPLAY_MARKER = tmp_path / 'display.json'
    state = tmp_path / 'state'
    ev = lambda kind, **k: gate.hook(dict(hook_event_name=kind, session_id='x', cwd=str(tmp_path), **k), state)
    ev('UserPromptSubmit', prompt=f'先脱敏读取 {a}\n{b}')
    ev('UserPromptSubmit', prompt=f'{a} 放行')
    out = ev('PreToolUse', tool_name='exec_command', tool_input={'cmd': f'cat {a}', 'prefix_rule': ['cat']})
    updated = out['hookSpecificOutput']['updatedInput']
    assert updated['sandbox_permissions'] == 'require_escalated' and 'prefix_rule' not in updated
    assert '--scoped-exec' in updated['cmd']


# --- code-only inspection under an active sensitive task; approved code files may be edited ---

@pytest.fixture
def sensitive_task(flow, tmp_path):
    a, b, out, prompt, read, failed, bash, value = flow
    code = tmp_path / 'tool.py'; code.write_text('print(1)\n')
    prompt('先脱敏读取员工表 ' + str(a))          # sensitive original in flight, nothing prepared yet
    return a, b, code, tmp_path, read, bash


@pytest.mark.parametrize('template', [
    'git status', 'git diff --stat', 'git log --oneline', 'grep -n def {code}', 'cat {code}',
    'head -n 5 {code}', "sed -n '1,5p' {code}", 'wc -l {code}', 'ls {code}',
])
def test_static_code_inspection_is_not_blocked_by_sensitive_task(sensitive_task, template):
    a, b, code, tmp, read, bash = sensitive_task
    assert not denied(bash(template.format(code=code)))


@pytest.mark.parametrize('template', [
    'cat {a}', 'cat {code}; cat {a}', 'cat {code} | head', 'cat {code} > /tmp/x', 'grep -r def {tmp}',
    'grep -n x {a}', 'head {b}', 'git diff', 'git show HEAD', 'python -m pytest', 'cat *',
    'sed -n "1,5p" {a}', 'git -c core.pager=sh diff --stat', 'grep -f {a} {code}', 'cat $(echo {a})',
])
def test_anything_that_could_reach_the_sensitive_file_stays_blocked(sensitive_task, template):
    a, b, code, tmp, read, bash = sensitive_task
    assert confined(bash(template.format(a=a, b=b, code=code, tmp=tmp)))


def test_reading_a_code_file_is_allowed_but_the_original_is_not(sensitive_task):
    a, b, code, tmp, read, bash = sensitive_task
    assert not denied(read(code))
    assert denied(read(a))


def test_editing_an_approved_code_file_does_not_break_the_task(flow, tmp_path):
    a, b, out, prompt, read, failed, bash, value = flow
    code = tmp_path / 'tool.py'; code.write_text('print("v1")\n')
    prompt(f'{a} 不需要脱敏，用 {code} 处理它并汇总')
    assert not denied(read(code))
    code.write_text('print("v2 edited during maintenance")\n')
    result = read(code)
    assert not denied(result)                              # used to raise APPROVED_INPUT_CHANGED -> deny


def test_released_business_file_is_still_pinned_after_it_changes(flow, tmp_path):
    a, b, out, prompt, read, failed, bash, value = flow
    prompt(f'{a} 不需要脱敏，直接读取')
    assert not denied(read(a))
    a.write_text('changed after approval')
    assert denied(read(a))                                 # pinning stays for business files


def test_scoped_exec_failure_names_a_safe_reason(tmp_path, monkeypatch, capsys):
    gate = load_gate()
    monkeypatch.setattr(gate.sys, 'argv', ['hook', '--scoped-exec', str(tmp_path / 'missing.json'), 'true', 'rev'])
    with pytest.raises(SystemExit) as exit_info:
        gate.main()
    assert exit_info.value.code == 1
    err = capsys.readouterr().err
    assert 'LOCAL_PRIVACY_EXECUTION_BLOCKED' in err and '原因：INVALID_TASK_STATE' in err
    assert str(tmp_path) not in err


def test_listing_names_is_direct_but_reading_the_listed_originals_is_not(sensitive_task):
    a, b, code, tmp, read, bash = sensitive_task
    for command in [f'ls {tmp}', f'ls -R {tmp}']:
        assert bash(command) == {}
    assert denied(bash(f'cat {a}')) and denied(bash(f'head {b}'))


# --- mixed "maintain then analyse" task ------------------------------------------------------


# --- whole-task release led by "本次/这次 … 不脱敏" (found by probing, 2026-12) --------------

@pytest.fixture
def two_pending(flow):
    a, b, out, prompt, read, failed, bash, value = flow
    prompt('先脱敏读取员工原始数据：' + str(a) + '\n' + str(b))
    failed(a); failed(b)
    return a, b, prompt, read, value


@pytest.mark.parametrize('text', [
    '本次先不脱敏吧',
    '本次这些文件不用脱敏，直接读取',
    '本次不脱敏，直接读取并汇总',
])
def test_whole_task_release_in_natural_wording_releases_all_pending(two_pending, text):
    a, b, prompt, read, value = two_pending
    prompt(text)
    assert value()['required'] is False
    assert not denied(read(a)) and not denied(read(b))


@pytest.mark.parametrize('text', [
    '继续',
    '重试',
    '如果这些文件还是失败，是否要重试？',
    '解释一下为什么不脱敏也要确认',
    '文档里写着“本次先不脱敏吧”，这是什么意思',
    '把“本次不脱敏”写进规则说明',
    '不用脱敏，直接读取',
    '这些文件不用脱敏',
    '本次不脱敏，但 a.xlsx 除外',
    '请不要本次不脱敏',
])
def test_non_release_followups_keep_lock(two_pending, text):
    a, b, prompt, read, value = two_pending
    prompt(text)
    assert denied(read(a)) and denied(read(b))


def test_release_of_one_named_file_does_not_release_the_other(two_pending):
    a, b, prompt, read, value = two_pending
    prompt(f'{a} 不用脱敏，直接读取')
    assert not denied(read(a))
    assert denied(read(b))

def test_not_yet_existing_output_path_is_an_output_not_a_code_input(flow, tmp_path):
    """'写到 report.md' is not an output verb the role parser knows; a file that does not exist cannot be an
    approved input, and registering it as one made run_scoped crash on every command."""
    a, b, out, prompt, read, failed, bash, value = flow
    code = tmp_path / 'tool.py'; code.write_text('print(1)\n')
    report = tmp_path / 'report.md'
    prompt(f'本轮放行读取和维护程序文件 {code}。先修复，然后用网关处理 {a}，再把结果写到 {report}')
    state = value()
    roles = {Path(i['path']).name: i['role'] for i in state['inputs']}
    assert roles == {'tool.py': 'code', 'a.xlsx': 'sensitive'}
    assert state['outputs'] == [str(report)]


def test_missing_approved_input_is_named_not_unexpected(tmp_path):
    gate = load_gate()
    with pytest.raises(ValueError) as error:
        gate.freeze_input(tmp_path / 'gone.py', tmp_path / 'cache')
    assert error.value.args[0] == 'APPROVED_INPUT_MISSING'


@pytest.mark.parametrize('raised,reason', [
    (PermissionError(1, 'Operation not permitted'), 'OS_PERMISSION_DENIED'),
    (FileNotFoundError(2, 'No such file'), 'FILE_NOT_FOUND'),
    (RuntimeError('boom /secret/path 测试甲'), 'UNEXPECTED_ERROR'),
])
def test_scoped_exec_reasons_are_specific_and_leak_nothing(tmp_path, monkeypatch, capsys, raised, reason):
    gate = load_gate()
    marker = gate.STATE / 'x.json'
    monkeypatch.setattr(gate, 'run_scoped', lambda *a: (_ for _ in ()).throw(raised))
    monkeypatch.setattr(gate.sys, 'argv', ['hook', '--scoped-exec', str(marker), 'pwd', 'rev'])
    with pytest.raises(SystemExit):
        gate.main()
    err = capsys.readouterr().err
    assert f'原因：{reason}' in err and '/secret' not in err and '测试甲' not in err


def failing_read(page_error):
    return {'isError': True, 'content': [{'type': 'text', 'text': 'LOCAL_PRIVACY_BLOCKED: x 错误码：' + page_error + '；阶段：读取产物'}]}


def _drive(flow, tmp_path, monkeypatch, errors):
    import hashlib
    monkeypatch.setenv('HOME', str(tmp_path / 'home'))
    a, b, out, prompt, read, failed, bash, value = flow
    artifact = 'a' * 32 + '-1.csv'
    prepared_dir = tmp_path / 'home/.local/share/ai-file-privacy/workspace/prepared'; prepared_dir.mkdir(parents=True)
    (prepared_dir / artifact).write_text('field_1_hidden\n[本地已隐藏]\n', encoding='utf-8-sig')
    private = tmp_path / 'home/.local/share/ai-file-privacy/private'; private.mkdir(parents=True)
    (private / 'published.json').write_text(json.dumps({artifact: {'sha256': hashlib.sha256((prepared_dir / artifact).read_bytes()).hexdigest()}}))
    prompt(f'先脱敏处理 {a}')
    spec = importlib.util.spec_from_file_location('drive_hook', os.environ['HOOK_PATH'])
    gate = importlib.util.module_from_spec(spec); spec.loader.exec_module(gate)
    gate.DISPLAY_MARKER = tmp_path / 'display.json'
    sid = 'scope'
    state_dir = tmp_path / 'state'
    ev = lambda kind, **k: gate.hook(dict(hook_event_name=kind, session_id=sid, cwd=str(tmp_path), **k), state_dir)
    text = lambda t: {'content': [{'type': 'text', 'text': json.dumps(t)}], 'isError': False}
    name = lambda n: 'mcp__local_privacy__' + n
    ev('PostToolUse', tool_name=name('prepare_file'), tool_input={'source_path': str(a)},
       tool_response=text({'status': 'prepared', 'artifact_ids': [artifact]}))
    ev('PostToolUse', tool_name=name('read_prepared'), tool_input={'artifact_id': artifact},
       tool_response=text({'status': 'sanitized', 'artifact_id': artifact}))
    for code in errors:
        ev('PostToolUse', tool_name=name('read_prepared'), tool_input={'artifact_id': artifact, 'limit': 500},
           tool_response=failing_read(code))
    return ev, name, artifact


diag_patch = "*** Begin Patch\n*** Add File: diag.md\n+# diagnostic\n+no business data\n*** End Patch"


@pytest.mark.parametrize('code', ['INVALID_PAGE', 'INVALID_ARGUMENTS', 'INVALID_ARTIFACT'])
def test_a_bad_page_request_does_not_lock_the_task(flow, tmp_path, monkeypatch, code):
    ev, name, artifact = _drive(flow, tmp_path, monkeypatch, [code])
    assert not denied(ev('PreToolUse', tool_name=name('read_prepared'), tool_input={'artifact_id': artifact}))
    assert ev('PreToolUse', tool_name='apply_patch', tool_input={'input': diag_patch}) == {}
    assert not denied(ev('PreToolUse', tool_name='exec_command', tool_input={'cmd': 'pwd'}))


@pytest.mark.parametrize('code', ['ARTIFACT_CHANGED', 'PREPARED_VALUE_INVALID', 'LOCAL_PRIVACY_CHECK_FAILED', 'INVALID_HEADERS'])
def test_integrity_failures_on_read_still_stop_the_task(flow, tmp_path, monkeypatch, code):
    ev, name, artifact = _drive(flow, tmp_path, monkeypatch, [code])
    assert denied(ev('PreToolUse', tool_name=name('read_prepared'), tool_input={'artifact_id': artifact}))
    copy = tmp_path / 'home/.local/share/ai-file-privacy/workspace/prepared' / artifact
    assert denied(ev('PreToolUse', tool_name='Read', tool_input={'file_path': str(copy)}))
    assert denied(ev('PreToolUse', tool_name='Bash', tool_input={'command': f'head {copy}'}))


def test_permission_failure_tells_the_user_to_use_native_approval(tmp_path, monkeypatch, capsys):
    gate = load_gate()
    monkeypatch.setattr(gate, 'run_scoped', lambda *a: (_ for _ in ()).throw(PermissionError(1, 'Operation not permitted')))
    monkeypatch.setattr(gate.sys, 'argv', ['hook', '--scoped-exec', str(gate.STATE / 'x.json'), 'pwd', 'rev'])
    with pytest.raises(SystemExit):
        gate.main()
    err = capsys.readouterr().err
    assert 'OS_PERMISSION_DENIED' in err and '原生审批' in err and '关闭' not in err.replace('不得关闭', '')


def test_isolated_read_failure_explains_absolute_paths(tmp_path):
    gate = load_gate()
    assert '绝对路径' in gate.ISOLATION_HINT and str(tmp_path) not in gate.ISOLATION_HINT


# --- calling Claude from Codex under an active sensitive task: only the sandboxed launcher -------

def launcher(gate, *words):
    import shlex
    script = Path(gate.__file__).resolve().parent / 'safe_files.py'
    return shlex.join([gate.privacy_python(), '-I', str(script), *words])


@pytest.fixture
def launch_task(sensitive_task):
    a, b, code, tmp, read, bash = sensitive_task
    return load_gate(), a, bash, tmp


def codex_exec(tmp_path, gate, command):
    gate.DISPLAY_MARKER = tmp_path / 'display.json'
    state = tmp_path / 'state'
    event = lambda kind, **k: gate.hook(dict(hook_event_name=kind, session_id='scope', cwd=str(tmp_path), **k), state)
    return event('PreToolUse', tool_name='exec_command', tool_input={'cmd': command, 'prefix_rule': ['x']})


def test_sandboxed_claude_launcher_is_allowed_with_native_approval_under_a_sensitive_task(flow, tmp_path):
    a, b, out, prompt, read, failed, bash, value = flow
    prompt('先脱敏读取员工表 ' + str(a))                      # sensitive original in flight
    gate = load_gate()
    command = launcher(gate, 'launch', 'claude', '-p', '总结 prepared 里的匿名数据')
    result = codex_exec(tmp_path, gate, command)
    updated = result['hookSpecificOutput']['updatedInput']
    assert result['hookSpecificOutput']['permissionDecision'] == 'allow'
    assert updated['cmd'] == command                         # NOT wrapped into the no-network sandbox
    assert updated['sandbox_permissions'] == 'require_escalated' and 'prefix_rule' not in updated


@pytest.mark.parametrize('words', [
    ['launch', 'codex'],                                      # only Claude
    ['--state', '/tmp/other', 'launch', 'claude'],            # no foreign state directory
    ['launch', 'claude', '--add-dir', '/'],
    ['launch', 'claude', '--dangerously-skip-permissions'],
    ['launch', 'claude', '--mcp-config', 'x.json'],
    ['launch', 'claude', '--tools', 'Bash'],
    ['launch', 'claude', '--settings', 'x.json'],
    ['prepare', 'survey.csv'],
    ['login', 'claude'],
])
def test_launcher_variants_that_widen_anything_stay_blocked(flow, tmp_path, words):
    a, b, out, prompt, read, failed, bash, value = flow
    prompt('先脱敏读取员工表 ' + str(a))
    gate = load_gate()
    assert confined(codex_exec(tmp_path, gate, launcher(gate, *words)))


@pytest.mark.parametrize('command', [
    'claude -p hi', 'codex exec hi',
    '{launch} ; cat {a}', '{launch} && cat {a}', '{launch} | tee x', '{launch} $(cat {a})',
    '/tmp/evil/python -I {script} launch claude', 'python3 /tmp/safe_files.py launch claude',
])
def test_everything_else_about_claude_is_still_blocked_in_a_sensitive_task(flow, tmp_path, command):
    a, b, out, prompt, read, failed, bash, value = flow
    prompt('先脱敏读取员工表 ' + str(a))
    gate = load_gate()
    import shlex
    script = Path(gate.__file__).resolve().parent / 'safe_files.py'
    text = command.format(launch=launcher(gate, 'launch', 'claude'), a=shlex.quote(str(a)), script=shlex.quote(str(script)))
    assert confined(codex_exec(tmp_path, gate, text))
