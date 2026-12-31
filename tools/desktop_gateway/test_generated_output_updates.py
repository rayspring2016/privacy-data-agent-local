"""Synthetic create -> read -> revise checks, with real OS isolation."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys

import pytest


@pytest.fixture
def flow(tmp_path):
    spec = importlib.util.spec_from_file_location('output_update_gate', os.environ['HOOK_PATH'])
    gate = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gate)
    gate.DISPLAY_MARKER = tmp_path / 'no-display.json'
    root = tmp_path.resolve()
    source = root / 'original.csv'
    source.write_text('synthetic original, not approved')
    artifact = 'b' * 32 + '-1.csv'
    prepared = root / artifact
    prepared.write_text('PDA_0123456789ABCDEF\n')
    marker = root / 'state' / (hashlib.sha256(b'update-test').hexdigest() + '.json')
    gate.save_state(marker, {'required': True, 'revision': 'synthetic', 'failed': False,
        'inputs': [{'path': str(source), 'role': 'sensitive', 'ready': True}],
        'outputs': [], 'prepared': [str(prepared)], 'artifacts': {artifact: str(source)},
        'digests': {str(prepared): hashlib.sha256(prepared.read_bytes()).hexdigest()}})

    def call(tool, args, kind='PreToolUse', **extra):
        return gate.hook(dict(hook_event_name=kind, session_id='update-test', cwd=str(root),
                             tool_name=tool, tool_input=args, **extra), marker.parent)

    def create():
        target = root / 'analysis.md'
        args = {'file_path': str(target), 'content': '# Plan\nOld statement\n'}
        assert call('Write', args) == {}
        target.write_text(args['content'])
        assert call('Write', args, 'PostToolUse') == {}
        return target

    return gate, root, marker, call, create


def test_successful_creation_records_provenance_and_survives_next_turn(flow):
    gate, root, marker, call, create = flow
    target = create()
    value = json.loads(marker.read_text())
    assert value.get('generated_outputs', {}).get(str(target)) == hashlib.sha256(target.read_bytes()).hexdigest()
    gate.hook(dict(hook_event_name='UserPromptSubmit', session_id='update-test',
                   prompt='继续'), marker.parent)
    assert json.loads(marker.read_text())['generated_outputs'] == value['generated_outputs']


def test_registered_output_can_be_read_and_patched(flow):
    gate, root, marker, call, create = flow
    target = create()
    read = call('Read', {'file_path': str(target)})
    assert read.get('hookSpecificOutput', {}).get('permissionDecision') != 'deny'
    patch = f'*** Begin Patch\n*** Update File: {target}\n@@\n # Plan\n-Old statement\n+Corrected statement\n*** End Patch'
    args = {'input': patch}
    assert call('apply_patch', args) == {}
    target.write_text('# Plan\nCorrected statement\n')
    assert call('apply_patch', args, 'PostToolUse') == {}
    assert json.loads(marker.read_text())['generated_outputs'][str(target)] == hashlib.sha256(target.read_bytes()).hexdigest()


def test_write_replaces_its_output_but_never_the_original(flow):
    gate, root, marker, call, create = flow
    target = create()
    assert call('Write', {'file_path': str(target), 'content': 'Revised\n'}) == {}
    result = call('Write', {'file_path': str(root / 'original.csv'), 'content': 'Revised\n'})
    assert result['hookSpecificOutput']['permissionDecision'] == 'deny'


def test_output_replaced_by_a_link_to_the_original_cannot_be_written(flow):
    gate, root, marker, call, create = flow
    target = create()
    target.unlink()
    target.symlink_to(root / 'original.csv')
    result = call('Write', {'file_path': str(target), 'content': 'replacement'})
    assert result['hookSpecificOutput']['permissionDecision'] == 'deny'


@pytest.mark.parametrize('tamper', ['content', 'hardlink'])
def test_tampered_output_is_no_longer_treated_as_verified(flow, tamper):
    gate, root, marker, call, create = flow
    target = create()
    if tamper == 'content':
        target.write_text('externally replaced contents')
    else:
        os.link(target, root / 'second-link.md')
    assert not gate.generated_output_matches(target, json.loads(marker.read_text()))


def test_failed_tool_does_not_register_output(flow):
    gate, root, marker, call, create = flow
    target = root / 'failed.md'
    args = {'file_path': str(target), 'content': 'synthetic\n'}
    assert call('Write', args) == {}
    call('Write', args, 'PostToolUse', tool_response={'isError': True})
    assert str(target) not in json.loads(marker.read_text()).get('generated_outputs', {})


def test_post_hook_checks_written_bytes_before_registering(flow):
    gate, root, marker, call, create = flow
    target = root / 'wrong.csv'
    args = {'file_path': str(target), 'content': 'intended anonymous output\n'}
    assert call('Write', args) == {}
    target.write_text('different content')
    assert call('Write', args, 'PostToolUse')['decision'] == 'block'
    assert str(target) not in json.loads(marker.read_text()).get('generated_outputs', {})


def test_pending_creation_is_not_treated_as_trusted_business_output(flow):
    gate, root, marker, call, create = flow
    target = root / 'pending.csv'
    args = {'file_path': str(target), 'content': 'intended output\n'}
    assert call('Write', args) == {}
    target.write_text('not yet verified')
    assert call('Read', {'file_path': str(target)})['hookSpecificOutput']['permissionDecision'] == 'deny'


def test_generated_csv_is_not_reclassified_as_sensitive_input(flow):
    gate, root, marker, call, create = flow
    target = root / 'generated.csv'
    args = {'file_path': str(target), 'content': 'anonymous output\n'}
    assert call('Write', args) == {}
    target.write_text(args['content'])
    assert call('Write', args, 'PostToolUse') == {}
    gate.hook(dict(hook_event_name='UserPromptSubmit', session_id='update-test', prompt='继续'), marker.parent)
    response = call('Read', {'file_path': str(target)})
    assert response['hookSpecificOutput']['permissionDecision'] == 'allow'
    assert str(target) not in [item['path'] for item in json.loads(marker.read_text())['inputs']]


@pytest.mark.parametrize('change', ['missing-context', 'delete', 'move'])
def test_unverifiable_patch_is_an_ordinary_edit_and_registers_nothing(flow, change):
    gate, root, marker, call, create = flow
    target = create()
    if change == 'delete':
        patch = f'*** Begin Patch\n*** Delete File: {target}\n*** End Patch'
    elif change == 'move':
        patch = f'*** Begin Patch\n*** Update File: {target}\n*** Move to: {root}/moved.md\n@@\n-Old statement\n+Revised\n*** End Patch'
    else:
        patch = f'*** Begin Patch\n*** Update File: {target}\n@@\n-absent context\n+Revised\n*** End Patch'
    assert call('apply_patch', {'input': patch}) == {}
    assert not json.loads(marker.read_text()).get('pending_outputs')


@pytest.mark.parametrize('name', ['original.csv', 'unknown.csv'])
def test_patch_cannot_touch_the_original_or_an_unnamed_business_file(flow, name):
    gate, root, marker, call, create = flow
    if name == 'unknown.csv':
        (root / name).write_text('Old statement\n')
    patch = f'*** Begin Patch\n*** Delete File: {root / name}\n*** End Patch'
    assert call('apply_patch', {'input': patch})['hookSpecificOutput']['permissionDecision'] == 'deny'


def test_multiple_outputs_keep_their_separate_provenance(flow):
    gate, root, marker, call, create = flow
    target = create()
    other = root / 'second.csv'
    args = {'file_path': str(other), 'content': 'anonymous output\n'}
    assert call('Write', args) == {}
    other.write_text(args['content'])
    assert call('Write', args, 'PostToolUse') == {}
    assert set(json.loads(marker.read_text())['generated_outputs']) == {str(target), str(other)}


def test_chat_only_authored_output_is_recognized_when_data_task_starts(flow):
    gate, root, marker, call, create = flow
    gate.hook(dict(hook_event_name='UserPromptSubmit', session_id='update-test',
                   prompt='根据我提供的文字撰写方案'), marker.parent)
    target = create()
    assert str(target) in json.loads(marker.read_text()).get('generated_outputs', {})
    gate.hook(dict(hook_event_name='UserPromptSubmit', session_id='update-test',
                   prompt='先脱敏读取员工表格'), marker.parent)
    assert str(target) in json.loads(marker.read_text()).get('generated_outputs', {})
    assert call('Read', {'file_path': str(root / 'original.csv')})['hookSpecificOutput']['permissionDecision'] == 'deny'


def test_scoped_script_updates_registered_output_and_denies_other_files(flow):
    gate, root, marker, call, create = flow
    target = create()
    code = f'''from pathlib import Path
p=Path({str(target)!r})
p.write_text(p.read_text().replace('Old statement','Updated by isolated script'))
for path in [{str(root / 'original.csv')!r}]:
    try:
        Path(path).read_text()
    except PermissionError:
        print('READ_DENIED')
    else:
        raise AssertionError('unapproved read')
try:
    Path({str(root / 'undeclared.csv')!r}).write_text('forbidden')
except PermissionError:
    print('WRITE_DENIED')
else:
    raise AssertionError('undeclared write')
'''
    (root / 'unknown.md').write_text('synthetic unrelated file')
    command = shlex.join(['/usr/bin/python3', '-c', code])
    runner = f'''import importlib.util
from pathlib import Path
s=importlib.util.spec_from_file_location('gate',{os.environ['HOOK_PATH']!r})
g=importlib.util.module_from_spec(s);s.loader.exec_module(g)
raise SystemExit(g.run_scoped(Path({str(marker)!r}),{command!r},'synthetic'))
'''
    result = subprocess.run([sys.executable, '-B', '-I', '-c', runner], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert result.stdout.count('READ_DENIED') == 1
    assert 'WRITE_DENIED' in result.stdout
    value = json.loads(marker.read_text())
    assert value['generated_outputs'][str(target)] == hashlib.sha256(target.read_bytes()).hexdigest()
