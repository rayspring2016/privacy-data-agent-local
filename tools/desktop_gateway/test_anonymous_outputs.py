"""Synthetic output and file-isolation regressions; never use the real task state."""
import hashlib
import importlib.util
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys

import pytest


@pytest.fixture
def scope(tmp_path):
    path = Path(os.environ['HOOK_PATH'])
    spec = importlib.util.spec_from_file_location('output_gate', path)
    gate = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gate)
    gate.DISPLAY_MARKER = tmp_path / 'no-private-display.json'
    root = tmp_path.resolve()
    artifact = 'a' * 32 + '-1.csv'
    prepared = root / artifact
    prepared.write_text('field_1_employee\nPDA_0123456789ABCDEF\n')
    original, failed = root / 'original.csv', root / 'failed.csv'
    original.write_text('synthetic original must remain inaccessible')
    failed.write_text('synthetic failed source must remain inaccessible')
    state = root / 'state'
    marker = state / (hashlib.sha256(b'output-test').hexdigest() + '.json')
    value = {'required': True, 'failed': True, 'failed_inputs': [str(failed)],
             'inputs': [{'path': str(original), 'role': 'sensitive', 'ready': True},
                        {'path': str(failed), 'role': 'sensitive', 'ready': False}],
             'prepared': [str(prepared)], 'artifacts': {artifact: str(original)},
             'digests': {str(prepared): hashlib.sha256(prepared.read_bytes()).hexdigest()},
             'revision': 'synthetic-revision', 'implicit_pending': False, 'outputs': []}
    gate.save_state(marker, value)

    def call(tool, args, kind='PreToolUse'):
        return gate.hook({'hook_event_name': kind, 'session_id': 'output-test',
                          'cwd': str(root), 'tool_name': tool, 'tool_input': args}, state)

    return gate, root, marker, value, call


@pytest.mark.parametrize('tool', ['Write', 'write_file'])
@pytest.mark.parametrize('suffix', ['md', 'html', 'txt', 'csv'])
def test_direct_anonymous_text_and_csv_write(scope, tool, suffix):
    gate, root, marker, value, call = scope
    args = {'file_path': str(root / ('output.' + suffix)), 'content': 'PDA_0123456789ABCDEF\n'}
    assert call(tool, args) == {}
    (root / ('output.' + suffix)).write_text(args['content'])
    assert call(tool, args, 'PostToolUse') == {}
    assert call('Read', {'file_path': value['inputs'][0]['path']})['hookSpecificOutput']['permissionDecision'] == 'deny'


@pytest.mark.parametrize('tool', ['apply_patch', 'functions.apply_patch'])
def test_csv_patch_uses_the_same_output_checks(scope, tool):
    gate, root, marker, value, call = scope
    patch = f'*** Begin Patch\n*** Add File: {root}/output.csv\n+field_1_employee\n+PDA_0123456789ABCDEF\n*** End Patch'
    assert call(tool, {'input': patch}) == {}


@pytest.mark.parametrize('tool,key', [('Bash', 'command'), ('exec_command', 'cmd'), ('functions.exec_command', 'cmd')])
@pytest.mark.parametrize('failed', [False, True])
def test_shell_export_always_enters_scoped_execution(scope, tool, key, failed):
    gate, root, marker, value, call = scope
    if not failed:
        value.update(failed=False, failed_inputs=[])
        gate.save_state(marker, value)
    result = call(tool, {key: 'synthetic export command'})
    updated = result['hookSpecificOutput']['updatedInput']
    assert '--scoped-exec' in updated[key]
    assert call(tool, {key: 'synthetic export command'}, 'PostToolUse') == {}


@pytest.mark.parametrize('failure', ['same-source', 'unknown-source', 'all-sources'])
def test_failed_or_unattributed_prepared_file_cannot_unlock_export(scope, failure):
    gate, root, marker, value, call = scope
    if failure == 'same-source':
        value['failed_inputs'].append(value['inputs'][0]['path'])
    elif failure == 'unknown-source':
        value['artifacts'] = {}
    else:
        value['failed_inputs'] = ['*']
    gate.save_state(marker, value)
    # 1.4.4: other work goes on, but the unusable copy and the originals stay closed.
    for path in [value['prepared'][0], value['inputs'][0]['path'], value['inputs'][1]['path']]:
        assert call('exec_command', {'cmd': 'head ' + shlex.quote(path)})['hookSpecificOutput']['permissionDecision'] == 'deny'
        assert call('Read', {'file_path': path})['hookSpecificOutput']['permissionDecision'] == 'deny'


@pytest.mark.parametrize('target', ['original.csv', 'existing.csv', 'linked.csv'])
def test_csv_output_cannot_overwrite_inputs_or_existing_business_files(scope, target):
    gate, root, marker, value, call = scope
    (root / 'existing.csv').write_text('synthetic existing output')
    (root / 'linked.csv').symlink_to(root / 'existing.csv')
    result = call('Write', {'file_path': str(root / target), 'content': 'synthetic'})
    assert result['hookSpecificOutput']['permissionDecision'] == 'deny'


def test_private_output_remains_blocked_for_direct_and_script_writes(scope):
    gate, root, marker, value, call = scope
    target = str(gate.PRIVATE_ROOT / 'output.csv')
    assert call('Write', {'file_path': target, 'content': 'synthetic'})['hookSpecificOutput']['permissionDecision'] == 'deny'
    assert call('exec_command', {'cmd': 'echo synthetic > ' + shlex.quote(target)})['hookSpecificOutput']['permissionDecision'] == 'deny'


def test_scoped_export_writes_csv_xlsx_and_text_but_cannot_access_originals(scope):
    gate, root, marker, value, call = scope
    outputs = [root / ('output.' + suffix) for suffix in ('csv', 'xlsx', 'md', 'html', 'txt')]
    value['outputs'] = list(map(str, outputs))
    gate.save_state(marker, value)
    stage = root / 'program'; stage.mkdir()
    shutil.copy2(os.environ['HOOK_PATH'], stage / 'desktop_hook.py')
    installed = Path('/Users/caochunlei/.local/share/ai-file-privacy-app')
    (stage / 'safe_files.py').symlink_to(installed / 'safe_files.py')
    prepared = value['prepared'][0]
    code = f'''from pathlib import Path
import csv, zipfile
rows = list(csv.reader(Path({prepared!r}).open()))
text = rows[1][0]
for path in {list(map(str, [outputs[0], *outputs[2:]]))!r}:
    Path(path).write_text(text)
with zipfile.ZipFile({str(outputs[1])!r}, 'w') as archive:
    archive.writestr('[Content_Types].xml', '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/><Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/></Types>')
    archive.writestr('_rels/.rels', '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>')
    archive.writestr('xl/workbook.xml', '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="Anonymous" sheetId="1" r:id="rId1"/></sheets></workbook>')
    archive.writestr('xl/_rels/workbook.xml.rels', '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/></Relationships>')
    archive.writestr('xl/worksheets/sheet1.xml', '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>' + text + '</t></is></c></row></sheetData></worksheet>')
for path in {[v['path'] for v in value['inputs']]!r}:
    try:
        Path(path).read_text()
    except PermissionError:
        print('ORIGINAL_DENIED')
    else:
        raise AssertionError('original was readable')
try:
    Path({str(root / 'undeclared.csv')!r}).write_text('not allowed')
except PermissionError:
    print('UNDECLARED_OUTPUT_DENIED')
else:
    raise AssertionError('undeclared output was writable')
try:
    Path({prepared!r}).write_text('not allowed')
except PermissionError:
    print('SNAPSHOT_WRITE_DENIED')
else:
    raise AssertionError('approved input snapshot was writable')
'''
    command = shlex.join(['/usr/bin/python3', '-c', code])
    runner = f'''from pathlib import Path
import importlib.util
spec = importlib.util.spec_from_file_location('gate', {str(stage / 'desktop_hook.py')!r})
gate = importlib.util.module_from_spec(spec); spec.loader.exec_module(gate)
raise SystemExit(gate.run_scoped(Path({str(marker)!r}), {command!r}, 'synthetic-revision'))
'''
    result = subprocess.run([sys.executable, '-B', '-I', '-c', runner], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert result.stdout.count('ORIGINAL_DENIED') == 2
    assert 'UNDECLARED_OUTPUT_DENIED' in result.stdout
    assert 'SNAPSHOT_WRITE_DENIED' in result.stdout
    for path in [outputs[0], *outputs[2:]]:
        assert path.read_text() == 'PDA_0123456789ABCDEF'
    from openpyxl import load_workbook
    assert load_workbook(outputs[1]).active['A1'].value == 'PDA_0123456789ABCDEF'
