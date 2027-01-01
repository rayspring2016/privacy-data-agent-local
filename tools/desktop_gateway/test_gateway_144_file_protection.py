"""Gateway 1.4.4: protection applies to files, not to the whole conversation. Synthetic files only."""
import hashlib
import importlib.util
import json
from pathlib import Path
import shlex

import pytest

TOOLS_WITHOUT_FILES = ['update_plan', 'TodoWrite', 'Skill', 'Agent', 'mcp__jarvis__search_knowledge',
                       'mcp__codex_app__codex_apps_client_time_context', 'spawn_agent',
                       'collaborationwait_agent', 'collaborationlist_agents', 'TaskOutput']


@pytest.fixture
def gate(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location('gateway_144_gate', Path(__file__).with_name('desktop_hook.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    root = tmp_path.resolve()
    work, home = root / 'work', root / 'home'
    for folder in (work, home):
        folder.mkdir()
    monkeypatch.setenv('HOME', str(home))
    monkeypatch.setattr(module, 'STATE', root / 'private' / 'gateway' / 'hook-sessions')
    monkeypatch.setattr(module, 'DISPLAY_MARKER', root / 'private' / 'display.json')
    (work / 'tool.py').write_text('VALUE = 1\n')
    for name in ['salary.xlsx', 'neighbour.xlsx']:
        (work / name).write_bytes(b'synthetic ' + name.encode())
    return module, work


def send(gate, kind, session='s', **kwargs):
    module, work = gate
    return module.hook({'hook_event_name': kind, 'session_id': session, 'cwd': str(work), **kwargs}, module.STATE)


def say(gate, text):
    return send(gate, 'UserPromptSubmit', prompt=text)


def use(gate, tool, **tool_input):
    return send(gate, 'PreToolUse', tool_name=tool, tool_input=tool_input)


def shell(gate, command):
    return use(gate, 'Bash', command=command)


def state_of(gate):
    module, _ = gate
    return json.loads((module.STATE / (hashlib.sha256(b's').hexdigest() + '.json')).read_text())


def denied(result):
    return result.get('hookSpecificOutput', {}).get('permissionDecision') == 'deny'


def runner(result):
    command = result.get('hookSpecificOutput', {}).get('updatedInput', {}).get('command', '')
    return 'scoped' if '--scoped-exec' in command else 'maintenance' if '--maintenance-exec' in command else ''


def desensitised(gate):
    module, work = gate
    original = work / 'salary.xlsx'
    say(gate, f'先脱敏分析员工表 {original}')
    artifact = '0' * 32 + '-1.csv'
    store = Path.home() / '.local/share/ai-file-privacy'
    (store / 'private').mkdir(parents=True)
    (store / 'workspace' / 'prepared').mkdir(parents=True)
    copy = store / 'workspace' / 'prepared' / artifact
    copy.write_text('name,value\nPDA_1,1\n')
    (store / 'private' / 'published.json').write_text(json.dumps({artifact: hashlib.sha256(copy.read_bytes()).hexdigest()}))
    text = lambda value: {'content': [{'type': 'text', 'text': json.dumps(value)}]}
    send(gate, 'PostToolUse', tool_name='mcp__local_privacy__prepare_file', tool_input={'source_path': str(original)},
         tool_response=text({'status': 'prepared', 'artifact_ids': [artifact]}))
    send(gate, 'PostToolUse', tool_name='mcp__local_privacy__read_prepared', tool_input={'artifact_id': artifact},
         tool_response=text({'status': 'sanitized'}))
    return original, copy


@pytest.mark.parametrize('words', ['看看员工绩效数据应该怎么分析', '处理一下薪资表的问题,hook 总拦我',
                                   '读取一下项目里的员工数据处理代码'])
def test_wording_without_a_file_locks_no_tools(gate, words):
    module, work = gate
    say(gate, words)
    assert state_of(gate)['required']
    assert shell(gate, 'python3 tool.py') == {}
    for name in TOOLS_WITHOUT_FILES + ['WebSearch']:
        assert use(gate, name, query='synthetic') == {}, name
    # ...yet a spreadsheet nobody named stays closed, however it is asked for.
    assert denied(shell(gate, 'head salary.xlsx'))
    assert denied(shell(gate, 'python3 -c "open(\'salary.xlsx\').read()"'))
    assert denied(shell(gate, 'cat *.xlsx'))
    assert denied(use(gate, 'mcp__markitdown__convert_to_markdown', uri=f'file://{work}/salary.xlsx'))
    # Screen and REPL tools could show data that has not been anonymised yet.
    assert denied(use(gate, 'mcp__node_repl__js', code='1 + 1'))


def test_released_file_leaves_the_conversation_normal(gate):
    module, work = gate
    original = work / 'salary.xlsx'
    say(gate, f'{original} 放行')
    for name in TOOLS_WITHOUT_FILES:
        assert use(gate, name, query='synthetic') == {}, name
    assert shell(gate, f'head {original}') == {} and shell(gate, 'git status') == {}   # prints names only
    for command in ['python3 tool.py', 'echo done > note.md']:
        assert runner(shell(gate, command)) == 'scoped', command     # neighbour.xlsx was never named
    assert use(gate, 'Write', file_path=str(work / 'note.md'), content='x') == {}
    assert use(gate, 'mcp__node_repl__js', code='1 + 1') == {}
    assert denied(shell(gate, 'head neighbour.xlsx'))
    assert denied(use(gate, 'Write', file_path=str(original), content='x'))
    assert denied(use(gate, 'WebSearch', query='synthetic'))
    original.write_bytes(b'replaced after the release')
    assert denied(shell(gate, f'head {original}'))


def test_after_desensitising_only_the_originals_stay_closed(gate):
    module, work = gate
    original, copy = desensitised(gate)
    for name in TOOLS_WITHOUT_FILES + ['collaborationsend_message']:
        assert use(gate, name, query='synthetic') == {}, name
    for command in ['ls', 'cat tool.py', 'git log --oneline -3', 'find . -name "*.py"', 'date']:
        assert shell(gate, command) == {}, command
    assert runner(shell(gate, 'python3 tool.py')) == 'scoped'
    assert runner(shell(gate, 'git status')) == 'scoped'
    assert denied(shell(gate, f'head {original}'))
    assert denied(use(gate, 'Read', file_path=str(original)))
    assert denied(use(gate, 'mcp__markitdown__convert_to_markdown', uri=str(original)))
    assert denied(use(gate, 'mcp__node_repl__js', code='1 + 1'))
    assert denied(use(gate, 'WebSearch', query='synthetic'))


def test_new_task_files_are_readable_but_a_named_original_never_counts_as_output(gate):
    module, work = gate
    say(gate, '帮我整理员工数据清单')
    (work / 'report.xlsx').write_bytes(b'written by this task')
    assert shell(gate, 'head report.xlsx') == {}
    late = work / 'late.xlsx'
    late.write_bytes(b'named after the task began')
    say(gate, f'继续，先脱敏读取 {late}')
    assert denied(shell(gate, 'head late.xlsx'))


@pytest.mark.parametrize('command', ['ls -la', 'pwd', 'date +%F', 'which python3', 'echo "a; b"',
                                     'find . -name "*.py"', 'git log --oneline -5', 'git branch --show-current',
                                     'git rev-parse HEAD'])
def test_commands_that_open_no_content_are_harmless(gate, command):
    assert gate[0].harmless_command(command)


@pytest.mark.parametrize('command', ['find . -exec cat {} +', 'find . -delete', 'git status', 'git diff', 'git log -p',
                                     'git branch -D main', 'echo "$(cat x)"', 'ls; cat x', 'echo x > y',
                                     'date -s 2020-01-01', 'python3 tool.py', 'rg value'])
def test_commands_that_read_run_or_change_are_not_harmless(gate, command):
    assert not gate[0].harmless_command(command)


def test_mentioning_the_private_folder_is_not_opening_it(gate):
    module, work = gate
    private = str(module.private_roots()[2])
    say(gate, '帮我改一下网关代码和说明')
    assert use(gate, 'Write', file_path=str(work / 'doc.md'), content=f'私密文件在 {private}') == {}
    assert shell(gate, f'grep -n {private} tool.py') == {}
    assert use(gate, 'Grep', pattern=private, path=str(work)) == {}
    assert denied(shell(gate, f'ls {private}'))
    assert denied(shell(gate, f'grep -n x {private}/mapping.json'))
    assert denied(use(gate, 'Read', file_path=f'{private}/mapping.json'))
    # A script that is about to run is still refused.
    assert denied(use(gate, 'Write', file_path=str(work / 'peek.py'), content=f'open("{private}/mapping.json")'))


def test_isolated_run_works_in_the_project_and_the_os_refuses_closed_files(gate, capfd):
    """Needs the real sandbox runtime."""
    module, work = gate
    original, copy = desensitised(gate)
    script = '\n'.join([
        'from pathlib import Path',
        "assert Path('tool.py').read_text()",
        f'assert Path({str(copy)!r}).read_text()',
        "Path('result.xlsx').write_bytes(b'new')",
        "assert Path('result.xlsx').read_bytes() == b'new'",
        'import glob',
        "for name in glob.glob('*.xlsx'):",
        "    if name == 'result.xlsx': continue",
        '    try:',
        '        Path(name).read_bytes()',
        '    except PermissionError:',
        "        print('DENIED', name)",
    ])
    command = shlex.join(['/usr/bin/python3', '-c', script])
    revision = state_of(gate)['revision']
    marker = module.STATE / (hashlib.sha256(b's').hexdigest() + '.json')
    assert module.run_scoped(marker, command, revision, str(work)) == 0, capfd.readouterr().err
    output = capfd.readouterr().out
    assert 'DENIED salary.xlsx' in output and 'DENIED neighbour.xlsx' in output


def test_a_folder_full_of_documents_cannot_stop_the_sandbox_from_starting(gate, capfd):
    """Needs the real sandbox runtime."""
    module, work = gate
    for i in range(3000):
        (work / f'历史员工花名册-第{i:04d}期-人力资源部.xlsx').write_bytes(b'x')
    original, _ = desensitised(gate)
    marker = module.STATE / (hashlib.sha256(b's').hexdigest() + '.json')
    listed = module.nearby_unopened_files(state_of(gate), str(work))
    assert 500 < len(listed) and sum(len(path.encode()) for path in listed) <= module.DENIED_PATH_BYTES
    assert module.run_scoped(marker, 'echo started', state_of(gate)['revision'], str(work)) == 0, capfd.readouterr().err


@pytest.mark.parametrize('tool,args', [
    ('mcp__files__open', {'input_file': 'salary.xlsx'}),
    ('mcp__files__open', {'target': '{work}/salary.xlsx'}),
    ('mcp__files__open', {'files': [{'uri': 'file://{work}/salary.xlsx'}]}),
    ('Monitor', {'command': 'tail -f tool.py'}),
    ('write_stdin', {'chars': 'print(1)'}),
    ('mcp__terminal__run', {'command': 'python3 tool.py'}),
    ('Grep', {'pattern': 'x'}),
])
def test_other_routes_to_a_closed_original_stay_closed(gate, tool, args):
    module, work = gate
    original = work / 'staff.csv'
    original.write_text('synthetic')
    say(gate, f'先脱敏分析员工表 {original} 和 {work / "salary.xlsx"}')
    filled = json.loads(json.dumps(args).replace('{work}', str(work)))
    assert denied(use(gate, tool, **filled))


@pytest.mark.parametrize('command', ['head SALARY.XLSX', 'head ./salary.xlsx', 'cp salary.xlsx copy.txt',
                                     'zip -r all.zip .', 'head link.dat'])
def test_shell_spellings_of_a_closed_original_stay_closed(gate, command):
    module, work = gate
    (work / 'link.dat').symlink_to(work / 'salary.xlsx')
    say(gate, f'先脱敏分析员工表 {work / "salary.xlsx"}')
    assert denied(shell(gate, command))


def test_a_release_sentence_that_names_a_file_does_not_cover_later_ones(gate):
    module, work = gate
    first, second = work / 'salary.xlsx', work / 'neighbour.xlsx'
    say(gate, f'{first} 放行。然后依次读取 {first}、再看 {second}')
    assert runner(shell(gate, f'head {first}')) == 'scoped'   # released; isolated because the other is not
    assert denied(shell(gate, f'head {second}'))


def test_a_release_meant_for_several_files_still_covers_them(gate):
    module, work = gate
    a, b = work / 'salary.xlsx', work / 'neighbour.xlsx'
    say(gate, f'这两个文件放行。直接读取 {a} 和 {b}')
    assert shell(gate, f'head {a}') == {} and shell(gate, f'head {b}') == {}


@pytest.mark.parametrize('command', ['head -n 1 *.{csv,tsv,xls,xlsx}', 'head sal{a,}ry.xlsx',
                                     'head {tool.py,neighbour.xlsx}', 'head **/*.xlsx'])
def test_shell_expansions_do_not_reach_unnamed_or_closed_files(gate, command):
    module, work = gate
    say(gate, '处理一下薪资表的问题')
    assert denied(shell(gate, command))
    say(gate, f'先脱敏分析员工表 {work / "salary.xlsx"}')
    assert denied(shell(gate, command))


def two_pending(gate):
    module, work = gate
    a, b = work / 'salary.xlsx', work / 'neighbour.xlsx'
    say(gate, f'先脱敏分析员工表 {a} 和 {b}')
    return a, b


@pytest.mark.parametrize('words', [
    '这两个文件放行', '这两个文件放行', '两个都放行,直接读', '都放行', '这两份放行',
    '{a} {b} 放行', '{a}、{b} 这两份放行', '{a} 和 {b} 都放行', '{a} 和 {b} 放行'])
def test_natural_release_wording_lifts_the_refusal(gate, words):
    a, b = two_pending(gate)
    say(gate, words.format(a=a, b=b))
    assert shell(gate, f'head {a}') == {} and shell(gate, f'head {b}') == {}


@pytest.mark.parametrize('words', [
    '这两个文件能放行吗', '不要放行这两个文件', '如果两个都放行会怎样', '三个文件放行', '这两个月的数据怎么看',
    '先放行一个'])
def test_doubtful_wording_releases_nothing(gate, words):
    a, b = two_pending(gate)
    say(gate, words)
    assert denied(shell(gate, f'head {a}')) and denied(shell(gate, f'head {b}'))


@pytest.mark.parametrize('words,closed', [('{a} 按原格式整理，{b} 放行', 'a'), ('脱敏 {a} 和 {b} 放行', 'a')])
def test_a_release_does_not_spread_beyond_a_plain_list(gate, words, closed):
    a, b = two_pending(gate)
    say(gate, words.format(a=a, b=b))
    assert denied(shell(gate, f'head {a}'))


OUTWARD = ['mcp__dingtalk_docs__create_document', 'mcp__dingtalk_aitable__add_records',
           'mcp__dingtalk__sendMessage', 'mcp__codex_apps__gmail__send_email', 'mcp__drive__upload_file',
           'mcp__ccd_session_mgmt__send_message', 'Artifact', 'mcp__tavily__tavily_search']
INWARD = ['mcp__dingtalk_docs__search_documents', 'mcp__jarvis__search_knowledge', 'mcp__codex_app__automation_update',
          'mcp__markitdown__convert_to_markdown', 'collaborationsend_message', 'send_message_to_user_async']


def test_sending_and_searching_outward_waits_while_data_is_in_hand(gate):
    module, work = gate
    say(gate, f'{work / "salary.xlsx"} 放行')
    for name in OUTWARD:
        assert denied(use(gate, name, query='synthetic')), name
    for name in INWARD:
        assert use(gate, name, query='synthetic') == {}, name
    say(gate, '把 tool.py 发到钉钉文档')
    for name in OUTWARD:
        assert use(gate, name, query='synthetic') == {}, name


def test_sending_is_not_held_back_by_wording_alone(gate):
    say(gate, '处理一下薪资表的问题')
    assert use(gate, 'mcp__dingtalk_docs__create_document', title='synthetic') == {}


@pytest.mark.parametrize('command', [
    'echo x > data.csv', 'echo x >> data.csv', 'rm data.csv', 'rm -f ./data.csv', 'mv data.csv moved.csv',
    'cp tool.py data.csv', 'tee data.csv', "sed -i '' s/a/b/ data.csv", 'truncate -s 0 data.csv',
    'cd . && rm data.csv', 'bash -lc "rm data.csv"', 'python3 -c "open(\'data.csv\', \'w\').write(1)"',
    'python3 -c "frame.to_csv(\'data.csv\')"', 'python3 -c "import os; os.remove(\'data.csv\')"'])
def test_a_released_original_stays_read_only(gate, command):
    module, work = gate
    (work / 'data.csv').write_text('a,b\n')
    say(gate, f'{work / "data.csv"} 放行')
    assert denied(shell(gate, command))


@pytest.mark.parametrize('command', [
    'head data.csv > summary.txt', 'cp data.csv copy.csv', 'grep a data.csv', 'python3 -c "open(\'data.csv\').read()"',
    'python3 tool.py data.csv', "sed -n 1p data.csv", 'sort data.csv | tee sorted.txt'])
def test_reading_and_copying_a_released_original_still_works(gate, command):
    module, work = gate
    (work / 'data.csv').write_text('a,b\n')
    say(gate, f'{work / "data.csv"} 放行')
    result = shell(gate, command)
    assert not denied(result) and (result == {} or runner(result) == 'scoped')
    marker = module.STATE / (hashlib.sha256(b's').hexdigest() + '.json')
    assert module.run_scoped(marker, command, state_of(gate)['revision'], str(work)) == 0     # real sandbox


def test_files_on_separate_lines_are_released_together_only_when_the_words_say_so(gate):
    a, b = two_pending(gate)
    say(gate, f'{a}\n{b} 放行')
    assert denied(shell(gate, f'head {a}'))
    say(gate, f'{a}\n{b} 这两个都放行')
    assert shell(gate, f'head {a}') == {} and shell(gate, f'head {b}') == {}
