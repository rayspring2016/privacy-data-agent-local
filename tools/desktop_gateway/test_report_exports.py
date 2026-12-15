import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import zipfile

import pytest


@pytest.fixture
def flow(tmp_path):
    spec = importlib.util.spec_from_file_location('report_hook', os.environ.get('HOOK_PATH', str(Path(__file__).with_name('desktop_hook.py'))))
    gate = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gate)
    gate.DISPLAY_MARKER = tmp_path / 'not-active.json'
    source = tmp_path / 'original.csv'
    source.write_text('SYNTHETIC_SECRET')
    artifact = 'a' * 32 + '-1.csv'
    prepared = tmp_path / artifact
    prepared.write_text('PDA_0123456789ABCDEF,5\n')
    marker = tmp_path / 'state/session.json'
    gate.save_state(marker, {'required': True, 'revision': 'test', 'failed': False,
        'inputs': [{'path': str(source), 'role': 'sensitive', 'ready': True}],
        'outputs': [], 'prepared': [str(prepared)], 'artifacts': {artifact: str(source)},
        'digests': {str(prepared): hashlib.sha256(prepared.read_bytes()).hexdigest()}})
    def call(tool, args, kind='PreToolUse'):
        return gate.hook({'hook_event_name': kind, 'session_id': 'report-test',
                          'cwd': str(tmp_path), 'tool_name': tool, 'tool_input': args}, tmp_path / 'hooks')
    actual_marker = tmp_path / 'hooks' / (hashlib.sha256(b'report-test').hexdigest() + '.json')
    gate.save_state(actual_marker, json.loads(marker.read_text()))
    def create(filename, content):
        target = tmp_path / filename
        args = {'input': f'*** Begin Patch\n*** Add File: {target}\n' + ''.join('+' + line + '\n' for line in content.splitlines()) + '*** End Patch'}
        assert call('apply_patch', args) == {}
        target.write_text(content)
        assert call('apply_patch', args, 'PostToolUse') == {}
        return target
    return gate, tmp_path, actual_marker, call, create


@pytest.mark.parametrize('filename', ['builder.py', 'builder.mjs', 'builder.js', 'analysis.json'])
def test_generated_authoring_files_are_registered(flow, filename):
    gate, root, marker, call, create = flow
    path = create(filename, 'synthetic output\n')
    assert gate.generated_output_matches(path, json.loads(marker.read_text()))


def test_manifest_allows_only_new_explicit_export_files(flow):
    gate, root, marker, call, create = flow
    create('report.outputs.json', '{"outputs":["报告.xlsx","报告.pptx","预览.png"]}\n')
    assert set(gate.declared_generated_outputs(json.loads(marker.read_text()))) == {
        str(root / '报告.xlsx'), str(root / '报告.pptx'), str(root / '预览.png')}


@pytest.mark.parametrize('filename', ['../original.xlsx', '/tmp/elsewhere.pptx', 'sub/report.xlsx', 'sub\\report.xlsx', 'report.txt', 'original.csv'])
def test_manifest_rejects_escape_and_unapproved_types(flow, filename):
    gate, root, marker, call, create = flow
    create('report.outputs.json', json.dumps({'outputs': [filename]}) + '\n')
    with pytest.raises(ValueError):
        gate.declared_generated_outputs(json.loads(marker.read_text()))


@pytest.mark.parametrize('kind', ['untracked', 'symlink', 'hardlink'])
def test_manifest_cannot_overwrite_unverified_files(flow, kind):
    gate, root, marker, call, create = flow
    path = root / 'report.xlsx'
    if kind == 'symlink':
        path.symlink_to(root / 'original.csv')
    elif kind == 'hardlink':
        os.link(root / 'original.csv', path)
    else:
        path.write_text('existing unapproved file')
    create('report.outputs.json', '{"outputs":["report.xlsx"]}\n')
    with pytest.raises(ValueError):
        gate.declared_generated_outputs(json.loads(marker.read_text()))


def test_missing_prepared_or_failed_input_does_not_enable_authoring(flow):
    gate, root, marker, call, create = flow
    value = json.loads(marker.read_text())
    value.update(failed=True, failed_inputs=['*'])
    gate.save_state(marker, value)
    args = {'input': f'*** Begin Patch\n*** Add File: {root}/builder.py\n+print(1)\n*** End Patch'}
    assert call('apply_patch', args)['hookSpecificOutput']['permissionDecision'] == 'deny'


def test_export_validates_format(flow):
    gate, root, marker, call, create = flow
    target = root / 'report.xlsx'
    target.write_text('not a workbook')
    with pytest.raises(ValueError, match='INVALID_EXPORT_FORMAT'):
        gate.validate_export(target)
    with zipfile.ZipFile(target, 'w') as archive:
        archive.writestr('[Content_Types].xml', '<Types/>')
        archive.writestr('xl/workbook.xml', '<workbook/>')
    gate.validate_export(target)


def test_real_scoped_export_keeps_original_and_undeclared_paths_blocked(flow):
    gate, root, marker, call, create = flow
    create('report.outputs.json', '{"outputs":["report.xlsx"]}\n')
    code = f'''from pathlib import Path
import zipfile
with zipfile.ZipFile({str(root / 'report.xlsx')!r}, 'w') as archive:
    archive.writestr('[Content_Types].xml', '<Types/>')
    archive.writestr('xl/workbook.xml', '<workbook/>')
for filename in [{str(root / 'original.csv')!r}, {str(root / 'unrelated.json')!r}]:
    try:
        Path(filename).read_text()
    except PermissionError:
        print('READ_DENIED')
    else:
        raise AssertionError('unapproved input readable')
try:
    Path({str(root / 'undeclared.xlsx')!r}).write_bytes(b'bad')
except PermissionError:
    print('WRITE_DENIED')
else:
    raise AssertionError('undeclared output writable')
'''
    (root / 'unrelated.json').write_text('synthetic unapproved')
    command = shlex.join(['/usr/bin/python3', '-c', code])
    runner = f'''import importlib.util
from pathlib import Path
spec=importlib.util.spec_from_file_location('gate',{os.environ.get('HOOK_PATH', str(Path(__file__).with_name('desktop_hook.py')))!r})
gate=importlib.util.module_from_spec(spec);spec.loader.exec_module(gate)
raise SystemExit(gate.run_scoped(Path({str(marker)!r}),{command!r},'test'))
'''
    result = subprocess.run([sys.executable, '-B', '-I', '-c', runner], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert result.stdout.count('READ_DENIED') == 2
    assert 'WRITE_DENIED' in result.stdout
    assert gate.generated_output_matches(root / 'report.xlsx', json.loads(marker.read_text()))
