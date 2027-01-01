"""Default masking, per-file release and per-column keeps, for Codex and Claude (synthetic data only)."""
import importlib.util
import json
import os

import pytest


@pytest.fixture
def gate(monkeypatch):
    monkeypatch.delenv('CLAUDE_CODE_DISABLE_FILE_MENTIONS', raising=False)
    spec = importlib.util.spec_from_file_location('column_gate', os.environ['HOOK_PATH'])
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def source(tmp_path):
    path = tmp_path / 'a b.xlsx'
    path.write_text('synthetic')
    return path


def submit(gate, tmp_path, prompt, client='claude'):
    return gate.hook({'hook_event_name': 'UserPromptSubmit', 'session_id': 's', 'prompt': prompt, 'cwd': str(tmp_path),
                      'transcript_path': f'/synthetic/.{client}/t.jsonl'}, tmp_path / 'state')


def saved(tmp_path):
    return json.loads(next((tmp_path / 'state').glob('*.json')).read_text())


def read_allowed(gate, tmp_path, path):
    result = gate.hook({'hook_event_name': 'PreToolUse', 'session_id': 's', 'cwd': str(tmp_path),
                        'tool_name': 'Read', 'tool_input': {'file_path': str(path)}}, tmp_path / 'state')
    return result.get('hookSpecificOutput', {}).get('permissionDecision') != 'deny'


@pytest.mark.parametrize('client', ['claude', 'codex'])
@pytest.mark.parametrize('words', [
    '汇总一下', '姓名不脱敏，其余脱敏', '部门不需要脱敏', '“部门”不脱敏', '“花名册号”列不脱敏', '花色不脱敏',
    '不脱敏部门列', '不脱敏姓名', '姓名、部门都不用脱敏', '薪资数据不脱敏', '这份表的部门不脱敏', '保留部门列'])
def test_file_stays_masked(gate, tmp_path, source, words, client):
    submit(gate, tmp_path, f'{source} {words}', client)
    assert saved(tmp_path)['required'] and not read_allowed(gate, tmp_path, source)


@pytest.mark.parametrize('client', ['claude', 'codex'])
@pytest.mark.parametrize('words', ['放行', '放行，汇总', '这个文件放行，按部门汇总', '放行，直接读取', '全部放行', '放行直接分析部门'])
def test_file_release_still_works(gate, tmp_path, source, words, client):
    submit(gate, tmp_path, f'{source} {words}', client)
    assert read_allowed(gate, tmp_path, source)


def test_release_covers_only_the_named_file(gate, tmp_path, source):
    other = tmp_path / 'other.xlsx'; other.write_text('synthetic')
    submit(gate, tmp_path, f'{source} 放行，{other} 部门不脱敏')
    assert read_allowed(gate, tmp_path, source) and not read_allowed(gate, tmp_path, other)


def test_column_follow_up_keeps_the_file_protected(gate, tmp_path, source):
    submit(gate, tmp_path, f'{source} 汇总')
    submit(gate, tmp_path, '部门不脱敏')
    assert saved(tmp_path)['required'] and not read_allowed(gate, tmp_path, source)


@pytest.mark.parametrize('spelling', ['{escaped}', '"{path}"', '"a b.xlsx"', 'a\\ b.xlsx', './a\\ b.xlsx', '读取a\\ b.xlsx'])
def test_path_spellings_reach_the_same_file(gate, tmp_path, source, spelling):
    text = spelling.format(path=source, escaped=str(source).replace(' ', '\\ '))
    submit(gate, tmp_path, text + ' 汇总')
    assert [(i['path'], i['role']) for i in saved(tmp_path)['inputs']] == [(str(source), 'sensitive')]
    submit(gate, tmp_path, text + ' 放行')
    assert read_allowed(gate, tmp_path, source)


@pytest.mark.parametrize('suffix', ['.xlsm', '.ods', '.wps', '.ppt'])
def test_other_office_formats_are_protected(gate, tmp_path, suffix):
    path = tmp_path / ('x' + suffix); path.write_text('synthetic')
    submit(gate, tmp_path, f'{path} 汇总')
    assert not read_allowed(gate, tmp_path, path)


def test_claude_mention_of_an_original_is_blocked(gate, tmp_path, source, monkeypatch):
    assert submit(gate, tmp_path, '@"a b.xlsx" 汇总').get('decision') == 'block'
    assert submit(gate, tmp_path, '@"a b.xlsx" 汇总', 'codex').get('decision') != 'block'
    monkeypatch.setenv('CLAUDE_CODE_DISABLE_FILE_MENTIONS', '1')
    assert submit(gate, tmp_path, '@"a b.xlsx" 汇总').get('decision') != 'block'
    assert not read_allowed(gate, tmp_path, source)


def test_released_or_code_mentions_are_not_blocked(gate, tmp_path, source):
    (tmp_path / 'x.py').write_text('pass')
    assert submit(gate, tmp_path, '@x.py 解释').get('decision') != 'block'
    assert submit(gate, tmp_path, '@"a b.xlsx" 放行').get('decision') != 'block'


def test_model_is_told_which_settings_to_send(gate, tmp_path, source):
    context = submit(gate, tmp_path, f'{source} 汇总')['hookSpecificOutput']['additionalContext']
    assert '"salary":"mask"' in context and '"keep":["列名"]' in context


def test_privacy_context_is_not_reinjected_when_scope_is_unchanged(gate, tmp_path, source):
    first = submit(gate, tmp_path, f'{source} 汇总')
    assert first['hookSpecificOutput']['additionalContext']
    second = submit(gate, tmp_path, '继续汇总')
    assert second == {}
    other = tmp_path / 'other.xlsx'; other.write_text('synthetic')
    changed = submit(gate, tmp_path, f'{other} 汇总')
    assert changed['hookSpecificOutput']['additionalContext']


@pytest.mark.parametrize('words', ['不脱敏', '无需脱敏，直接读取', '已脱敏', '空白模板', '这不是空白模板', '是不是空白模板？',
                                   '不是空白模板，是真实工资表', '同事说不脱敏，我不同意', '放行吗', '不放行', '他说放行'])
def test_only_a_release_opens_the_file(gate, tmp_path, source, words):
    submit(gate, tmp_path, f'{source} 汇总')
    submit(gate, tmp_path, words)
    assert not read_allowed(gate, tmp_path, source)
    submit(gate, tmp_path, f'{source} {words}')
    assert not read_allowed(gate, tmp_path, source)


@pytest.mark.parametrize('words', ['放行', '放行吧', '我放行', '可以放行', '确认放行', '本次放行', '（放行）', '放行这个文件',
                                   '已经放行了', '放行后汇总'])
def test_a_release_after_the_upload_opens_the_file(gate, tmp_path, source, words):
    submit(gate, tmp_path, f'"{source}" 汇总')
    assert not read_allowed(gate, tmp_path, source)
    submit(gate, tmp_path, words)
    assert read_allowed(gate, tmp_path, source)


def test_attachment_heading_does_not_count_the_file_twice(gate, tmp_path, source):
    submit(gate, tmp_path, f'# Files mentioned by the user:\n\n## {source.name}: {source}\n\n## My request for Codex:\n放行', 'codex')
    assert read_allowed(gate, tmp_path, source)


def second_file(tmp_path):
    other = tmp_path / 'other.xlsx'; other.write_text('synthetic')
    return other


@pytest.mark.parametrize('words', ['{a} 先脱敏。放行', '{a} 帮我脱敏。放行', '放行。{a} 请脱敏后分析'])
def test_a_file_asked_to_be_anonymized_stays_closed(gate, tmp_path, source, words):
    submit(gate, tmp_path, words.format(a=f'"{source}"'))
    assert not read_allowed(gate, tmp_path, source)


def test_release_beside_one_file_survives_anonymizing_another(gate, tmp_path, source):
    other = second_file(tmp_path)
    submit(gate, tmp_path, f'"{source}" 放行，{other} 帮我脱敏')
    assert read_allowed(gate, tmp_path, source) and not read_allowed(gate, tmp_path, other)


@pytest.mark.parametrize('words', ['放行。另外看下 {b}', '放行，顺便分析 {b}', '放行。还有这个 {b}'])
def test_release_does_not_reach_a_newly_introduced_file(gate, tmp_path, source, words):
    other = second_file(tmp_path)
    submit(gate, tmp_path, f'"{source}" 汇总')
    submit(gate, tmp_path, words.format(b=other))
    assert read_allowed(gate, tmp_path, source)
    assert not read_allowed(gate, tmp_path, other)


def test_a_newly_introduced_file_opens_on_its_own_release(gate, tmp_path, source):
    other = second_file(tmp_path)
    submit(gate, tmp_path, f'"{source}" 汇总')
    submit(gate, tmp_path, f'放行。另外看下 {other}')
    submit(gate, tmp_path, '放行')
    assert read_allowed(gate, tmp_path, other) and read_allowed(gate, tmp_path, source)
