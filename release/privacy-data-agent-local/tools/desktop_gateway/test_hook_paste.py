"""False positives seen during gateway maintenance (synthetic data only)."""
import importlib.util
import os

import pytest


@pytest.fixture
def gate():
    spec = importlib.util.spec_from_file_location('paste_gate', os.environ['HOOK_PATH'])
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def pasted(body, close='</pasted_content id="z1">'):
    return '<pasted_content id="z1">\n' + body + '\n' + close


@pytest.mark.parametrize('close', ['</pasted_content>', '</pasted_content id="z1">'])
def test_pasted_log_registers_no_inputs(gate, tmp_path, close):
    log = tmp_path / 'run.txt'; log.write_text('synthetic')
    value = gate.task_scope(pasted(f"E '{tmp_path}/manifest.json'\nE at {tmp_path}/cli.js\n{log}", close), {})
    assert not value['required'] and value['inputs'] == []


@pytest.mark.parametrize('suffix', ['.xlsx', '.csv', '.docx', '.pdf'])
def test_data_file_named_in_a_paste_is_still_masked_by_default(gate, tmp_path, suffix):
    path = tmp_path / ('synthetic' + suffix); path.write_text('synthetic')
    value = gate.task_scope(pasted(f'读取 {path}'), {})
    assert value['required'] and [(i['path'], i['role']) for i in value['inputs']] == [(str(path), 'sensitive')]


def test_release_inside_a_paste_grants_nothing(gate, tmp_path):
    path = tmp_path / 'synthetic.xlsx'; path.write_text('synthetic')
    value = gate.task_scope(pasted(f'{path} 不需要脱敏'), {})
    assert value['inputs'][0]['role'] == 'sensitive'


@pytest.mark.parametrize('tool', ['ToolSearch', 'AskUserQuestion'])
def test_tools_that_read_no_files_are_not_blocked(gate, tmp_path, tool):
    path = tmp_path / 'synthetic.xlsx'; path.write_text('synthetic')
    def call(kind, **args):
        return gate.hook(dict(hook_event_name=kind, session_id='paste-fixture', **args), tmp_path / 'state')
    call('UserPromptSubmit', prompt=f'读取员工数据 {path}')
    assert call('PreToolUse', tool_name=tool, tool_input={}) == {}
    assert call('PreToolUse', tool_name='Read', tool_input={'file_path': str(path)}) != {}
