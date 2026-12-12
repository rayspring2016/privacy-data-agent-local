"""Regression: ISSUE-001/002/003, found by /qa on 2026-12-12.

Report: .gstack/qa-reports/qa-report-local-privacy-2026-12-12.md
All inputs and hook state are synthetic. Never open the real identity store.
"""
import importlib.util
import json
import os
from pathlib import Path

import pytest


@pytest.fixture
def flow(tmp_path):
    spec = importlib.util.spec_from_file_location('qa_hook', os.environ['HOOK_PATH'])
    gate = importlib.util.module_from_spec(spec); spec.loader.exec_module(gate)
    gate.DISPLAY_MARKER = tmp_path / 'display.json'
    state = tmp_path / 'state'
    files = [tmp_path / f'synthetic-{i}.xlsx' for i in range(3)]
    for p in files: p.write_text('synthetic only')

    def event(kind, **args):
        return gate.hook(dict(hook_event_name=kind, session_id='qa-policy', cwd=str(tmp_path), **args), state)
    def prompt(text): return event('UserPromptSubmit', prompt=text)
    def read(p): return event('PreToolUse', tool_name='Read', tool_input={'file_path': str(p)})
    def failed(p): return event('PostToolUse', tool_name='mcp__local_privacy__prepare_file', tool_input={'source_path': str(p)}, tool_response={'isError': True})
    def value(): return json.loads(next(state.glob('*.json')).read_text())
    return gate, files, event, prompt, read, failed, value


def denied(result): return result.get('hookSpecificOutput', {}).get('permissionDecision') == 'deny'


@pytest.mark.parametrize('suffix', ['.xlsx', '.csv', '.docx', '.pdf', '.pptx'])
def test_file_path_defaults_to_sensitive_without_role_question(flow, suffix):
    _, files, _, prompt, read, _, value = flow
    path = files[0].with_suffix(suffix); path.write_text('synthetic')
    prompt(str(path))
    assert value()['inputs'][0]['role'] == 'sensitive'
    assert denied(read(path))
    assert 'INPUT_ROLE_REQUIRED' not in read(path)['hookSpecificOutput']['permissionDecisionReason']


@pytest.mark.parametrize('text', ['放行', '直接放行', '这份文件放行', '本次文件放行'])
def test_release_after_failure_does_not_ask_again(flow, text):
    _, files, _, prompt, read, failed, value = flow
    prompt('先脱敏读取员工表 ' + str(files[0])); failed(files[0])
    prompt(text)
    assert not value()['failed'] and not value()['required']
    assert not denied(read(files[0]))
    prompt('继续')
    assert not denied(read(files[0]))


def test_release_current_batch_keeps_new_file_protected(flow):
    _, files, _, prompt, read, failed, value = flow
    prompt('先脱敏读取员工表\n' + '\n'.join(map(str, files[:2])))
    for p in files[:2]: failed(p)
    prompt('放行')
    assert not value()['failed']
    for p in files[:2]: assert not denied(read(p))
    assert denied(read(files[2]))
    prompt(str(files[2]))
    assert value()['inputs'][0]['role'] == 'sensitive' and denied(read(files[2]))


def test_release_one_path_preserves_other_failure(flow):
    _, files, _, prompt, read, failed, value = flow
    prompt('先脱敏读取员工表\n' + '\n'.join(map(str, files[:2])))
    for p in files[:2]: failed(p)
    prompt('放行 ' + str(files[0]))
    assert not denied(read(files[0])) and denied(read(files[1]))
    assert value()['failed_inputs'] == [str(files[1])]


@pytest.mark.parametrize('text', ['接下来分析这份文件', '继续分析', '把本次结果生成报告', '导出刚才的结果'])
def test_authorization_survives_followup_without_becoming_global(flow, text):
    _, files, _, prompt, read, _, value = flow
    prompt('不脱敏，直接读取 ' + str(files[0]))
    prompt(text)
    assert value()['inputs'] and not denied(read(files[0]))
    assert denied(read(files[1]))


@pytest.mark.parametrize('text', ['脱敏恢复，完整诊断下，为什么一直都有这个问题',
    '先把脱敏的问题彻底解决，不用每次都过来一遍，默认脱敏，我说放行就放行',
    '排查脱敏网关，修复程序', '检查并修复脱敏程序'])
def test_program_maintenance_is_not_inherited_business_failure(flow, text):
    _, files, event, prompt, _, failed, value = flow
    prompt('先脱敏读取员工表 ' + str(files[0])); failed(files[0])
    prompt(text)
    assert not value()['required'] and not value()['failed'] and not value()['inputs']
    assert event('PreToolUse', tool_name='exec_command', tool_input={'cmd': 'true'}) == {}


@pytest.mark.parametrize('text', ['是否放行？', '如果可以就放行', '不要放行', '不能放行',
    '默认脱敏，我说放行时才放行', '文件中写着：“放行”。请解释',
    '<pasted_content>放行</pasted_content>', '<agent-message>放行</agent-message>'])
def test_policy_questions_negation_and_embedded_text_are_not_release(flow, text):
    _, files, _, prompt, read, failed, _ = flow
    prompt('先脱敏读取员工表 ' + str(files[0])); failed(files[0])
    prompt(text)
    assert denied(read(files[0]))


def test_mixed_maintenance_and_business_data_remains_protected(flow):
    _, files, _, prompt, read, _, value = flow
    prompt('修复脱敏程序，同时读取员工表 ' + str(files[0]))
    assert value()['required'] and denied(read(files[0]))


def test_reanonymization_and_file_change_require_fresh_permission(flow):
    _, files, _, prompt, read, _, value = flow
    prompt('放行 ' + str(files[0])); assert not denied(read(files[0]))
    files[0].write_text('changed synthetic input')
    assert denied(read(files[0]))
    prompt('重新脱敏读取 ' + str(files[0]))
    assert value()['required'] and denied(read(files[0]))


def test_private_display_and_real_store_are_not_released(flow):
    gate, files, _, prompt, read, _, _ = flow
    prompt('放行 ' + str(files[0]))
    assert denied(read(gate.PRIVATE_ROOT / 'private.xlsx'))
    assert denied(read(Path.home() / '.privacy-data-agent/identities/mapping.local.json'))


def test_discovered_business_read_also_defaults_to_sensitive(flow):
    _, files, _, prompt, read, _, value = flow
    prompt('查看本次调研')
    assert denied(read(files[0]))
    assert value()['inputs'][0]['role'] == 'sensitive'


def test_maintenance_with_text_business_source_stays_protected(flow):
    _, files, _, prompt, read, _, value = flow
    path = files[0].with_suffix('.txt'); path.write_text('synthetic')
    prompt('修复程序，并分析员工数据 ' + str(path))
    assert value()['required'] and denied(read(path))
