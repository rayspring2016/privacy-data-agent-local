"""Gateway 1.4.6: files the assistant generated stay its own, and can be written where the command says.

Synthetic files under tmp_path only; HOME and state are redirected there."""
import hashlib
import importlib.util
import json
from pathlib import Path
import shlex
import subprocess

import pytest


@pytest.fixture
def gate(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location('gateway_146_gate', Path(__file__).with_name('desktop_hook.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    root = tmp_path.resolve()
    work, home, outside = root / 'work', root / 'home', root / 'desktop'
    for folder in (work, home, outside):
        folder.mkdir()
    monkeypatch.setenv('HOME', str(home))
    monkeypatch.setattr(module, 'STATE', root / 'private' / 'hook-sessions')
    monkeypatch.setattr(module, 'DISPLAY_MARKER', root / 'private' / 'display.json')
    (work / 'salary.xlsx').write_bytes(b'synthetic original')
    (work / 'neighbour.xlsx').write_bytes(b'synthetic neighbour')
    return module, work, outside


def send(gate, kind, **kwargs):
    module, work, _ = gate
    return module.hook({'hook_event_name': kind, 'session_id': 's', 'cwd': str(work), **kwargs}, module.STATE)


def say(gate, text):
    return send(gate, 'UserPromptSubmit', prompt=text)


def shell(gate, command):
    return send(gate, 'PreToolUse', tool_name='Bash', tool_input={'command': command})


def state_of(gate):
    return json.loads((gate[0].STATE / (hashlib.sha256(b's').hexdigest() + '.json')).read_text())


def denied(result):
    return result.get('hookSpecificOutput', {}).get('permissionDecision') == 'deny'


def executed(gate, command, *created, call='t1', content=b'generated'):
    """PreToolUse, the command's effect, PostToolUse — as a client would drive one shell call."""
    before = send(gate, 'PreToolUse', tool_name='Bash', tool_input={'command': command}, tool_use_id=call)
    assert not denied(before), before
    for path in created:
        path.write_bytes(content)
    send(gate, 'PostToolUse', tool_name='Bash', tool_input={'command': command}, tool_use_id=call,
         tool_response={'exit_code': 0})


SETUPS = {'ordinary': lambda gate: say(gate, '帮我做一个汇总表'),
          'released': lambda gate: say(gate, f'{gate[1] / "salary.xlsx"} 放行,按部门汇总')}


@pytest.mark.parametrize('setup', SETUPS)
@pytest.mark.parametrize('followup', ['把 {r} 的标题改一下', '继续,把 {r} 的标题改一下', '帮我写个通知\x00把 {r} 再排一下版'])
def test_naming_a_generated_file_later_does_not_turn_it_into_an_original(gate, setup, followup):
    module, work, _ = gate
    SETUPS[setup](gate)
    report = work / 'report.xlsx'
    executed(gate, 'python3 make_report.py', report)
    for index, words in enumerate(followup.split('\x00')):
        say(gate, words.format(r=report))
    assert not state_of(gate)['required']
    assert not denied(shell(gate, f'python3 restyle.py {report}'))


def test_revising_a_generated_file_keeps_it_recognised(gate):
    module, work, _ = gate
    say(gate, '帮我做一个汇总表')
    report = work / 'report.xlsx'
    executed(gate, 'python3 make_report.py', report)
    executed(gate, f'python3 restyle.py {report}', report, call='t2', content=b'restyled by the assistant')
    say(gate, f'把 {report} 的标题改一下')
    assert not state_of(gate)['required']


def test_a_generated_file_the_user_then_changed_is_treated_as_new(gate):
    module, work, _ = gate
    say(gate, '帮我做一个汇总表')
    report = work / 'report.xlsx'
    executed(gate, 'python3 make_report.py', report)
    report.write_bytes(b'the user pasted raw data into it')
    executed(gate, f'python3 restyle.py {report.name}', call='t2')      # an assistant call must not adopt the edit
    say(gate, f'分析 {report}')
    assert state_of(gate)['required']


def test_asking_for_protection_still_protects_a_generated_file(gate):
    module, work, _ = gate
    say(gate, '帮我做一个汇总表')
    report = work / 'report.xlsx'
    executed(gate, 'python3 make_report.py', report)
    say(gate, f'这是员工薪酬原始数据,请先脱敏 {report}')
    assert state_of(gate)['required']


@pytest.mark.parametrize('command', [
    'cp {src} copy.xlsx', 'mv {src} copy.xlsx', 'curl -o copy.xlsx https://example.invalid/x',
    'unzip bundle.zip', 'python3 -c "import shutil; shutil.copy({src!r}, \'copy.xlsx\')"',
    'python3 convert.py {src} copy.xlsx'])
def test_copies_downloads_and_conversions_of_other_files_are_not_adopted(gate, command):
    module, work, outside = gate
    say(gate, '帮我整理一下目录')
    source = outside / 'raw.xlsx'
    source.write_bytes(b'never approved')
    executed(gate, command.format(src=str(source)), work / 'copy.xlsx')
    say(gate, f'分析 {work / "copy.xlsx"}')
    assert state_of(gate)['required']


def test_a_file_nobody_generated_is_still_a_new_original(gate):
    module, work, _ = gate
    say(gate, '帮我做一个汇总表')
    executed(gate, 'python3 make_report.py')
    exported = work / 'export.xlsx'
    exported.write_bytes(b'saved by the user afterwards')
    send(gate, 'PostToolUse', tool_name='Bash', tool_input={'command': 'python3 make_report.py'}, tool_use_id='t1',
         tool_response={'exit_code': 0})
    say(gate, f'分析 {exported}')
    assert state_of(gate)['required']


def test_a_document_written_with_the_write_tool_is_recognised(gate):
    module, work, _ = gate
    say(gate, f'{work / "salary.xlsx"} 放行,按部门汇总')
    target = work / 'summary.csv'
    args = {'file_path': str(target), 'content': 'a,b\n'}
    assert send(gate, 'PreToolUse', tool_name='Write', tool_input=args, tool_use_id='w1') == {}
    target.write_text(args['content'])
    send(gate, 'PostToolUse', tool_name='Write', tool_input=args, tool_use_id='w1', tool_response={})
    say(gate, f'把 {target} 加一列')
    assert not state_of(gate)['required']


def test_refusal_says_how_to_still_produce_the_result(gate):
    module, work, _ = gate
    say(gate, f'{work / "salary.xlsx"} 放行,按部门汇总')
    result = shell(gate, 'python3 make_report.py neighbour.xlsx')
    assert denied(result) and '换一个新文件名' in result['hookSpecificOutput']['permissionDecisionReason']


@pytest.mark.parametrize('script,expected', [
    ('/usr/bin/touch {out}/new.xlsx', True),
    ('/usr/bin/python3 -c "from pathlib import Path\nclass B:\n    def save(self, p): Path(p).write_bytes(b\'x\')\nB().save(\'{out}/new.xlsx\')"', True),
    ('/usr/bin/touch {out}/existing.xlsx', False),
    ('/usr/bin/python3 -c "open(\'{out}/hidden\' + \'.xlsx\', \'w\')"', False)])
def test_isolated_run_may_write_the_new_file_the_command_names(gate, capfd, script, expected):
    """Needs the real sandbox runtime."""
    module, work, outside = gate
    say(gate, f'先脱敏读取员工表 {work / "salary.xlsx"}')
    say(gate, '帮我写一个 Python 函数')
    (outside / 'existing.xlsx').write_bytes(b'somebody else\'s file')
    before = (outside / 'existing.xlsx').stat().st_mtime_ns
    revision = state_of(gate)['revision']
    marker = module.STATE / (hashlib.sha256(b's').hexdigest() + '.json')
    code = module.run_maintenance(marker, script.format(out=outside), revision, str(work))
    assert (code == 0) is expected, capfd.readouterr().err
    assert (outside / 'existing.xlsx').stat().st_mtime_ns == before


@pytest.mark.parametrize('words', ['分析 {x}', '读取 {x}', '等我导出到 {x} 后帮我分析', '我把表放到 {x} 了,看一下',
                                   '请先脱敏 {x}', '导出到 {x} 之后读取汇总',
                                   '把汇总写成 {x}', '结果导出到 {x}', '汇总后存为 {x}', '帮我做个表 {x}', '写入 {x}',
                                   '把员工数据整理成 {x}'])
def test_naming_a_file_the_user_will_supply_still_protects_it(gate, words):
    module, work, outside = gate
    target = outside / 'supplied.xlsx'
    say(gate, words.format(x=target))
    target.write_bytes(b'raw data the user put there')
    assert denied(shell(gate, f'head {target}'))


PRODUCING = ['把汇总写成 {x}', '结果导出到 {x}', '汇总后存为 {x}', '做一个汇总表放到 {x}', '按部门汇总,文件名用 {x}',
             '帮我做个表 {x}', '写入 {x}', '导出 Excel:{x}', '把员工数据整理成 {x}', '生成到 {x} ,然后检查 {x}']


@pytest.mark.parametrize('words', PRODUCING)
def test_naming_the_file_to_be_produced_does_not_lock_it(gate, words):
    module, work, outside = gate
    target = outside / 'summary.xlsx'
    say(gate, words.format(x=target))
    assert not denied(shell(gate, f'python3 make_report.py {target}'))


@pytest.mark.parametrize('folder', ['work', 'outside'])
@pytest.mark.parametrize('words', ['把汇总写成 {x}', '把员工数据整理成 {x}'])
def test_the_requested_result_the_assistant_wrote_is_its_own(gate, words, folder):
    module, work, outside = gate
    target = (work if folder == 'work' else outside) / 'summary.xlsx'
    say(gate, words.format(x=target))
    executed(gate, f'python3 make_report.py {target}', target)
    assert not denied(shell(gate, f'head {target}'))
    say(gate, f'把 {target} 的标题改一下')
    assert not denied(shell(gate, f'python3 restyle.py {target}'))


@pytest.mark.parametrize('words', ['把汇总写成 {x}', '结果导出到 {x}'])
def test_a_file_someone_else_put_at_the_requested_path_stays_closed_on_continue(gate, words):
    module, work, outside = gate
    target = outside / 'summary.xlsx'
    say(gate, words.format(x=target))
    target.write_bytes(b'raw data the user exported there')
    say(gate, '继续,文件放好了')
    assert denied(shell(gate, f'head {target}'))
    assert denied(send(gate, 'PreToolUse', tool_name='Read', tool_input={'file_path': str(target)}))


def test_a_copy_onto_the_requested_path_is_not_the_assistants_own(gate):
    module, work, outside = gate
    raw = outside / 'raw.xlsx'
    raw.write_bytes(b'never approved')
    target = work / 'summary.xlsx'
    say(gate, f'把汇总写成 {target}')
    executed(gate, f'cp {raw} {target}', target)
    assert denied(shell(gate, f'head {target}'))
