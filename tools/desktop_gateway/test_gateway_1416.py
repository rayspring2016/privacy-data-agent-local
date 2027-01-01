"""1.4.16: during a data task, documents nobody named stay closed to scripts too. Synthetic files only."""
import hashlib
import shlex

import pytest

from test_gateway_144_file_protection import denied, gate, runner, say, shell, state_of, use  # noqa: F401

UNNAMED = ['帮我统计一下各部门平均工资，数据在当前文件夹', '打开桌面上的工资表看看', '这个目录里的表合并成一张',
           '先脱敏再分析当前目录的工资表', '写个脚本汇总一下台账']


@pytest.mark.parametrize('words', UNNAMED)
def test_a_data_request_naming_no_file_keeps_documents_closed(gate, words):
    say(gate, words)
    assert denied(shell(gate, 'cat salary.xlsx'))
    assert denied(shell(gate, 'python3 -c "open(\'salary.xlsx\').read()"'))
    assert runner(shell(gate, 'python3 tool.py')) == 'maintenance'
    assert shell(gate, 'ls') == {}
    assert denied(use(gate, 'mcp__markitdown__convert_to_markdown', uri=str(gate[1] / 'salary.xlsx')))


def test_the_data_task_lasts_through_other_talk_until_code_work(gate):
    say(gate, UNNAMED[0])
    for words in ['今天天气怎么样', '继续']:
        say(gate, words)
        assert runner(shell(gate, 'python3 tool.py')) == 'maintenance', words
    say(gate, '帮我修复一下代码里的报错')
    assert shell(gate, 'python3 tool.py') == {}


@pytest.mark.parametrize('words', ['帮我看看这个客户端为什么打不开', '看看员工绩效数据应该怎么分析',
                                   '分析一下代码里员工表的解析逻辑', '帮我写一段自我介绍'])
def test_talk_without_a_data_task_runs_commands_as_written(gate, words):
    say(gate, words)
    assert shell(gate, 'python3 tool.py') == {}


def test_releasing_one_file_does_not_open_its_neighbours_to_scripts(gate):
    original = gate[1] / 'salary.xlsx'
    say(gate, f'{original} 放行')
    assert shell(gate, f'head {original}') == {}
    assert runner(shell(gate, 'python3 tool.py')) == 'scoped'
    assert runner(shell(gate, 'ls | grep xlsx | xargs cat')) == 'scoped'
    assert denied(shell(gate, 'cat neighbour.xlsx'))


@pytest.mark.parametrize('command', [
    'cat neighbour.xlsx', 'cat link', 'cat salary.xlsx link', 'head -n 2 salary.xlsx neighbour.xlsx',
    'cat salary.xlsx; cat neighbour.xlsx', 'cat *.xlsx', 'grep -r a .'])
def test_the_plain_reader_exception_cannot_reach_a_neighbour(gate, command):
    (gate[1] / 'link').symlink_to(gate[1] / 'neighbour.xlsx')
    say(gate, f'{gate[1] / "salary.xlsx"} 放行')
    result = shell(gate, command)
    assert denied(result) or runner(result) == 'scoped'


def test_results_written_during_the_task_stay_readable(gate):
    say(gate, UNNAMED[0])
    (gate[1] / 'result.xlsx').write_bytes(b'written by this task')
    assert shell(gate, 'head result.xlsx') == {}
    assert denied(shell(gate, 'head salary.xlsx'))


def test_a_document_deep_in_a_large_folder_is_still_listed(gate):
    module, work = gate
    (work / 'bulk').mkdir()
    for i in range(6000):
        (work / 'bulk' / f'{i}.py').write_text('')
    deep = work / 'bulk' / 'zz' / 'late'
    deep.mkdir(parents=True)
    (deep / 'roster.xlsx').write_bytes(b'x')
    say(gate, UNNAMED[0])
    assert str(deep / 'roster.xlsx') in module.nearby_unopened_files(state_of(gate), str(work))


def test_a_folder_without_documents_is_left_alone(gate):
    for name in ['salary.xlsx', 'neighbour.xlsx']:
        (gate[1] / name).unlink()
    say(gate, UNNAMED[0])
    assert shell(gate, 'python3 tool.py') == {}


def test_the_os_refuses_unnamed_documents_to_a_script(gate, capfd):
    """Needs the real sandbox runtime."""
    module, work = gate
    original = work / 'staff.csv'
    original.write_text('synthetic')
    say(gate, f'先脱敏分析员工表 {original}')
    script = '\n'.join(['from pathlib import Path', "assert Path('tool.py').read_text()",
                        "for name in ['salary.xlsx', 'neighbour.xlsx', 'staff.csv']:",
                        '    try:', '        Path(name).read_bytes()', '    except PermissionError:',
                        "        print('DENIED', name)"])
    marker = module.STATE / (hashlib.sha256(b's').hexdigest() + '.json')
    command = shlex.join(['/usr/bin/python3', '-c', script])
    assert module.run_maintenance(marker, command, state_of(gate)['revision'], str(work)) == 0, capfd.readouterr().err
    output = capfd.readouterr().out
    assert all(f'DENIED {name}' in output for name in ['salary.xlsx', 'neighbour.xlsx', 'staff.csv'])
