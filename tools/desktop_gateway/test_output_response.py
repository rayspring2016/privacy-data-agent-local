"""Generic authoring responses are not gateway JSON; only synthetic files."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path

import pytest


@pytest.fixture
def flow(tmp_path):
    spec = importlib.util.spec_from_file_location('output_response_gate', os.environ['HOOK_PATH'])
    gate = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gate)
    gate.DISPLAY_MARKER = tmp_path / 'no-display'
    source = tmp_path / 'original.csv'
    source.write_text('synthetic original')
    artifact = 'a' * 32 + '-1.csv'
    prepared = tmp_path / artifact
    prepared.write_text('PDA_0123456789ABCDEF\n')
    state = tmp_path / 'state'
    marker = state / (hashlib.sha256(b'response-test').hexdigest() + '.json')
    gate.save_state(marker, {'required': True, 'revision': 'test', 'failed': False,
        'inputs': [{'path': str(source), 'role': 'sensitive', 'ready': True}],
        'prepared': [str(prepared)], 'artifacts': {artifact: str(source)}, 'outputs': []})
    target = tmp_path / 'report.md'
    patch = f'*** Begin Patch\n*** Add File: {target}\n+# Synthetic report\n*** End Patch'
    def call(kind, response):
        return gate.hook({'hook_event_name': kind, 'session_id': 'response-test',
            'cwd': str(tmp_path), 'tool_name': 'apply_patch', 'tool_input': {'input': patch},
            'tool_response': response}, state)
    return gate, target, marker, call


@pytest.mark.parametrize('response', [
    'Success. Updated the following files:\nA report.md\n',
    {'content': [{'type': 'text', 'text': 'Success. Updated the following files:\nA report.md\n'}]},
    {'output': 'Success. Updated the following files:\nA report.md\n', 'exit_code': 0},
])
def test_successful_patch_text_is_registered(flow, response):
    gate, target, marker, call = flow
    assert call('PreToolUse', {}) == {}
    target.write_text('# Synthetic report\n')
    assert call('PostToolUse', response) == {}
    assert str(target) in json.loads(marker.read_text())['generated_outputs']


@pytest.mark.parametrize('response', [
    {'isError': True},
    json.dumps({'isError': True}),
    {'exit_code': 1},
    {'status': 'failed'},
])
def test_failed_patch_is_never_registered(flow, response):
    gate, target, marker, call = flow
    assert call('PreToolUse', {}) == {}
    target.write_text('# Synthetic report\n')
    assert call('PostToolUse', response)['decision'] == 'block'
    assert str(target) not in json.loads(marker.read_text()).get('generated_outputs', {})


def test_success_text_cannot_register_wrong_bytes(flow):
    gate, target, marker, call = flow
    assert call('PreToolUse', {}) == {}
    target.write_text('unexpected contents\n')
    assert call('PostToolUse', 'Success. Updated the following files:')['decision'] == 'block'
    assert str(target) not in json.loads(marker.read_text()).get('generated_outputs', {})
