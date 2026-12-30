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
@pytest.mark.parametrize('words', ['不脱敏', '不脱敏，汇总', '这个文件不脱敏，按部门汇总', '无需脱敏，直接读取', '全部不脱敏', '不脱敏直接分析部门'])
def test_file_release_still_works(gate, tmp_path, source, words, client):
    submit(gate, tmp_path, f'{source} {words}', client)
    assert read_allowed(gate, tmp_path, source)


def test_release_covers_only_the_named_file(gate, tmp_path, source):
    other = tmp_path / 'other.xlsx'; other.write_text('synthetic')
    submit(gate, tmp_path, f'{source} 不脱敏，{other} 部门不脱敏')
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
    submit(gate, tmp_path, text + ' 不脱敏')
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
    assert submit(gate, tmp_path, '@"a b.xlsx" 不脱敏').get('decision') != 'block'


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
