"""1.4.11: pasted pay records, personal content in other formats, data rows posing as headers (synthetic)."""
import importlib.util
import os

import openpyxl
import pytest

import excel_headers


def load():
    spec = importlib.util.spec_from_file_location('gate_1411', os.environ['HOOK_PATH'])
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    return module


@pytest.fixture
def chat(tmp_path):
    gate = load()
    def send(kind, **event):
        return gate.hook(dict(hook_event_name=kind, session_id='s', cwd=str(tmp_path),
                              transcript_path='/x/.claude/projects/a.jsonl', **event), tmp_path / 'state')
    def say(prompt):
        return send('UserPromptSubmit', prompt=prompt)
    def held(tool, **args):
        result = send('PreToolUse', tool_name=tool, tool_input=args, tool_use_id='t')
        return result.get('hookSpecificOutput', {}).get('permissionDecision') == 'deny'
    return gate, say, held


@pytest.mark.parametrize('text', [
    '张伟 月薪25000 绩效A\n王芳 月薪18000 绩效C', '姓名\t部门\t月薪\n张伟\t研发部\t25000',
    '张伟现在底薪2万8，帮我写审批理由', '把王芳的年薪80万写进offer', '姓名：刘洋\n薪资：30k',
    '赵磊 研发部 32000\n孙丽 财务部 15000', '| 姓名 | 绩效 | 奖金 |\n|---|---|---|\n| 周杰 | B | 8000 |'])
def test_pasted_pay_records_are_stopped(chat, text):
    result = chat[1](text)
    assert result.get('decision') == 'block' and '个人薪酬/考核记录' in result['reason']
    assert '张伟' not in result['reason'] and '25000' not in result['reason']


@pytest.mark.parametrize('text', [
    '苏州月薪8000的社保怎么算', 'P6的底薪中位数25000，够不够有竞争力', '最低工资标准2490元，四城分别是多少',
    '高级工程师月薪30000，销售总监年薪80万', '部门\t人数\t平均薪资\n研发部\t120\t28000', '今年工资总额2.3亿，人均产能多少',
    '任职资格对应的薪资区间 15000-22000', '王总让我把调薪预算控制在8%以内', '张伟 月薪25000，放行'.replace('，放行', '\n放行')])
def test_general_questions_and_released_pastes_pass(chat, text):
    assert chat[1](text).get('decision') != 'block'


@pytest.mark.parametrize('name,body', [
    ('a.md', '张伟 月薪25000\n王芳 月薪18000'), ('b.json', '{"id":"11010519491231002X"}'),
    ('c.html', '<p>姓名：刘洋</p><p>薪资：30000</p>')])
def test_personal_content_waits_for_a_release(chat, tmp_path, name, body):
    _, say, held = chat
    path = tmp_path / name; path.write_text(body)
    say('看一下当前目录')
    assert held('Read', file_path=str(path)) and held('Bash', command=f'cat {path}')
    say('不放行')
    assert held('Read', file_path=str(path))
    say('放行')
    assert not held('Read', file_path=str(path))
    path.write_text(body + '\n王强 月薪9000')
    assert held('Read', file_path=str(path))                     # a release covers the bytes shown


def test_ordinary_documents_stay_readable(chat, tmp_path):
    _, say, held = chat
    note = tmp_path / 'policy.md'; note.write_text('苏州月薪8000的社保基数，最低工资标准2490元。')
    say('看一下当前目录')
    assert not held('Read', file_path=str(note))


@pytest.mark.parametrize('screen,expected', [
    ('姓名\n部门\n月薪\n张伟\n研发部\n25000\n王芳\n18000\n李娜\n15500', True),
    ('系统设置\n版本\n1.4.11', False), ('部门\n人数\n平均薪资\n研发部\n120\n28000', False)])
def test_screenshots_are_judged_by_what_they_show(chat, tmp_path, monkeypatch, screen, expected):
    gate, say, held = chat
    monkeypatch.setattr(gate, 'image_text', lambda path: screen)
    shot = tmp_path / '截图.png'; shot.write_bytes(b'synthetic')
    say('看一下当前目录')
    assert held('Read', file_path=str(shot)) is expected
    say(f'"{shot}" 放行')
    assert not held('Read', file_path=str(shot))


def test_a_picture_that_cannot_be_checked_is_held(chat, tmp_path, monkeypatch):
    gate, say, held = chat
    def broken(path): raise ValueError('CONTENT_CHECK_FAILED')
    monkeypatch.setattr(gate, 'image_text', broken)
    shot = tmp_path / 'x.png'; shot.write_bytes(b'synthetic')
    say('看一下当前目录')
    assert held('view_image', path=str(shot))


def headers_of(rows, monkeypatch):
    monkeypatch.setattr(excel_headers, 'choose_header_locally', lambda *a: None)
    book = openpyxl.Workbook()
    for row in rows: book.active.append(row)
    known = lambda h: h in {'姓名', '部门', '工号', '绩效奖金', '项目提成', '岗位补贴', '提成'}
    return [headers for headers, _, _ in excel_headers.workbook_tables(book, known)]


def test_a_later_row_of_figures_does_not_rival_the_header(monkeypatch):
    header = ['姓名', '部门', '基数', '比例', '合计']
    data = ['甲', '研发', 100, 0.2, 300]
    trap = ['提成', '绩效奖金', '项目提成', 100, 200]       # three "field names", two figures
    assert headers_of([header, data, data, trap], monkeypatch) == [header]


def test_a_header_with_years_under_a_title_is_still_offered(monkeypatch):
    title = ['部门', '基本信息', '历年数据', None]
    with pytest.raises(ValueError):                         # still asked locally rather than silently skipped
        headers_of([title, ['姓名', '工号', 2025, 2026], ['甲', 'A1', 1, 2]], monkeypatch)


def personal_note(tmp_path):
    path = tmp_path / 'a.md'; path.write_text('张伟 月薪25000\n王芳 月薪18000')
    return path


@pytest.mark.parametrize('command', [
    "cat > x.py <<'EOF'\nrows = [r for r in data if r]\nprint(x * 2, d['a'], '?')\nEOF\npython3 x.py",
    "mkdir -p out && cat > out/run.sh <<EOF\necho *\nEOF",
    'python3 -c "print([1][0] * 2)" | head -3', 'grep -rn "a.*b" src | head', 'echo a.md && cat other.txt.missing',
    'ls *.md | head -5', 'rm a.md', 'cat other.md > a.md'])
def test_code_and_patterns_are_not_mistaken_for_files_being_printed(chat, tmp_path, command):
    _, say, held = chat
    personal_note(tmp_path)
    say('看一下当前目录')
    assert not held('Bash', command=command)


@pytest.mark.parametrize('command', [
    'cat a.md', 'cat *.md', 'echo ok && cat a.md', 'head -n 5 a.md | wc -l', 'grep -n 月薪 a.md', "sed -n '1,5p' a.md",
    'rtk read a.md', 'cd . && cat ./a.md', 'cat <a.md', "cat a.md <<EOF\nx\nEOF"])
def test_printing_a_personal_file_is_still_held(chat, tmp_path, command):
    _, say, held = chat
    personal_note(tmp_path)
    say('看一下当前目录')
    assert held('Bash', command=command)
