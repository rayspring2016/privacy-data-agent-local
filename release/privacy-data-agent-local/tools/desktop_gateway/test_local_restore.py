import hashlib
import importlib.util
from io import BytesIO
import json
import os
from pathlib import Path
import shlex
import sys
import types

from openpyxl import Workbook, load_workbook
import pytest


ROOT = Path(__file__).parent
sys.path.insert(0, str(ROOT))


def module(name, filename):
    item = types.ModuleType(name)
    item.__file__ = str(ROOT / filename)
    exec(compile((ROOT / filename).read_bytes(), item.__file__, 'exec'), item.__dict__)
    return item


@pytest.fixture
def helper(tmp_path, monkeypatch):
    local = module('synthetic_local_restore', 'local_restore_excel.py')
    from privacy_data_agent import identity_store
    from privacy_data_agent.models import EntityType, MappingEntry, MappingFile
    mapping = tmp_path / 'ids/mapping.local.json'
    mapping.parent.mkdir()
    mapping.write_text(MappingFile(entries=[MappingEntry(entity_type=EntityType.EMPLOYEE_ID,
        original='SYNTHETIC-0012', token='PDA_0123456789ABCDEF')]).model_dump_json())
    monkeypatch.setattr(identity_store, 'identity_mapping_path', lambda: mapping)
    monkeypatch.setattr(local, 'PRIVATE_OUTPUT_ROOT', tmp_path / 'private-output')
    book = Workbook()
    book.active.title = '明细'
    book.active.append(['对象编号', '评分'])
    book.active.append(['PDA_0123456789ABCDEF', 5])
    hidden = book.create_sheet('隐藏表')
    hidden.sheet_state = 'hidden'
    hidden.append(['PDA_0123456789ABCDEF', '=1+2'])
    source = tmp_path / 'analysis.xlsx'
    book.save(source)
    job = tmp_path / 'workbook.restore-job.json'
    job.write_text(json.dumps({'source': str(source), 'sha256': hashlib.sha256(source.read_bytes()).hexdigest()}))
    return local, mapping, source, job


def test_restore_uses_engine_without_returning_identities_or_mutating_mapping(helper):
    local, mapping, source, job = helper
    before = mapping.read_bytes()
    result = local.restore_job(job)
    assert 'SYNTHETIC-0012' not in json.dumps(result)
    assert result['unique_tokens'] == 1 and result['restored_cells'] == 2
    assert result['entity_types'] == ['employee_id']
    target = Path(result['output_path'])
    assert target.stat().st_mode & 0o777 == 0o600
    assert target.parent.stat().st_mode & 0o777 == 0o700
    restored = load_workbook(target)
    assert restored['明细']['A2'].value == 'SYNTHETIC-0012'
    assert restored['明细']['B2'].value == 5
    assert restored['隐藏表']['A1'].value == 'SYNTHETIC-0012'
    assert restored['隐藏表']['B1'].value == '=1+2'
    assert restored['隐藏表'].sheet_state == 'hidden'
    assert mapping.read_bytes() == before
    assert load_workbook(source)['明细']['A2'].value == 'PDA_0123456789ABCDEF'


def test_restore_module_uses_gateway_under_test(helper):
    local, *_ = helper
    assert local.ROOT == ROOT.resolve()
    assert Path(local.safe.__file__).resolve().parent == ROOT.resolve()


def test_changed_input_and_unmapped_tokens_do_not_publish(helper):
    local, mapping, source, job = helper
    source.write_bytes(source.read_bytes() + b'changed')
    with pytest.raises(ValueError, match='RESTORE_INPUT_CHANGED'):
        local.restore_job(job)
    spec = json.loads(job.read_text())
    spec['sha256'] = hashlib.sha256(source.read_bytes()).hexdigest()
    job.write_text(json.dumps(spec))
    mapping.write_text('{"entries":[],"people":[]}')
    with pytest.raises(ValueError):
        local.restore_job(job)
    assert not local.PRIVATE_OUTPUT_ROOT.exists()


def test_unique_existing_name_link_can_restore_without_returning_name(helper):
    local, mapping, source, job = helper
    from privacy_data_agent.models import EmployeeIdentity, MappingFile
    saved = MappingFile.model_validate_json(mapping.read_text())
    saved.people = [EmployeeIdentity(key='synthetic-person', employee_id='SYNTHETIC-0012',
                                    aliases=[('合成人员甲', '')])]
    mapping.write_text(saved.model_dump_json())
    before = mapping.read_bytes()
    result = local.restore_job(job, names=True)
    assert result['status'] == 'restored_local_only' and result['display'] == 'name'
    assert '合成人员甲' not in json.dumps(result, ensure_ascii=False)
    restored = load_workbook(result['output_path'])
    assert restored['明细']['A2'].value == '合成人员甲'
    assert restored['明细']['B2'].value == 5
    assert mapping.read_bytes() == before


@pytest.mark.parametrize('aliases,expected', [([], 'missing'), ([('合成人员甲', ''), ('合成人员乙', '')], 'ambiguous')])
def test_missing_or_ambiguous_names_are_not_guessed(helper, aliases, expected):
    local, mapping, source, job = helper
    from privacy_data_agent.models import EmployeeIdentity, MappingFile
    saved = MappingFile.model_validate_json(mapping.read_text())
    saved.people = [EmployeeIdentity(key='synthetic-person', employee_id='SYNTHETIC-0012', aliases=aliases)]
    mapping.write_text(saved.model_dump_json())
    result = local.restore_job(job, names=True)
    assert result['status'] == 'names_need_review'
    assert result['name_coverage'][expected] == 1
    assert not local.PRIVATE_OUTPUT_ROOT.exists()


def test_current_roster_overrides_historical_aliases_only_inside_local_program(helper, tmp_path):
    local, mapping, source, job = helper
    from privacy_data_agent.models import EmployeeIdentity, MappingFile
    saved = MappingFile.model_validate_json(mapping.read_text())
    saved.people = [EmployeeIdentity(key='synthetic-person', employee_id='SYNTHETIC-0012',
                                    aliases=[('历史甲', ''), ('历史乙', '')])]
    mapping.write_text(saved.model_dump_json())
    book = Workbook()
    book.active.title = '汇报关系'
    book.active.append(['姓名', '工号', '直线上级'])
    book.active.append(['本次唯一人员', 'SYNTHETIC-0012', '不读取的字段'])
    roster = tmp_path / 'roster.xlsx'
    book.save(roster)
    spec = json.loads(job.read_text())
    spec['roster'] = {'path': str(roster), 'artifact_id': 'a'*32+'-1.csv'}
    job.write_text(json.dumps(spec))
    before = mapping.read_bytes()
    result = local.restore_job(job, names=True)
    assert result['status'] == 'restored_local_only'
    assert load_workbook(result['output_path'])['明细']['A2'].value == '本次唯一人员'
    assert '本次唯一人员' not in json.dumps(result, ensure_ascii=False)
    assert mapping.read_bytes() == before


def test_roster_marks_duplicate_names_and_preserves_leading_zero_ids(helper, tmp_path):
    local, mapping, source, job = helper
    book = Workbook()
    book.active.title = '汇报关系'
    book.active.append(['姓名', '工号'])
    book.active.append(['合成甲', '0012'])
    book.active.append(['合成甲', '12'])
    roster = tmp_path / 'roster.xlsx'
    book.save(roster)
    assert local.roster_names(roster) == {'0012': '合成甲（0012）', '12': '合成甲（12）'}
    book.active['A3'] = '合成乙'
    book.save(roster)
    assert local.roster_names(roster) == {'0012': '合成甲', '12': '合成乙'}


def test_numeric_name_markers_get_ids_without_changing_other_names(helper, tmp_path):
    local, mapping, source, job = helper
    book = Workbook()
    book.active.title = '汇报关系'
    book.active.append(['姓名', '工号'])
    book.active.append(['合成甲1', '0012'])
    book.active.append(['合成甲2', '0034'])
    book.active.append(['合成乙', '0056'])
    roster = tmp_path / 'roster.xlsx'
    book.save(roster)
    assert local.roster_names(roster) == {'0012': '合成甲1（0012）', '0034': '合成甲2（0034）', '0056': '合成乙'}


def test_same_employee_id_with_different_names_remains_blocked(helper, tmp_path):
    local, mapping, source, job = helper
    book = Workbook()
    book.active.title = '汇报关系'
    book.active.append(['姓名', '工号'])
    book.active.append(['合成甲', '0012'])
    book.active.append(['合成乙', '0012'])
    roster = tmp_path / 'roster.xlsx'
    book.save(roster)
    with pytest.raises(ValueError, match='ROSTER_IDENTITY_AMBIGUOUS'):
        local.roster_names(roster)


def test_restored_workbook_marks_duplicate_with_id_without_leaking_content(helper, tmp_path):
    local, mapping, source, job = helper
    book = Workbook()
    book.active.title = '汇报关系'
    book.active.append(['姓名', '工号'])
    book.active.append(['合成甲1', 'SYNTHETIC-0012'])
    book.active.append(['合成甲2', 'OTHER-0034'])
    roster = tmp_path / 'roster.xlsx'
    book.save(roster)
    spec = json.loads(job.read_text())
    spec['roster'] = {'path': str(roster), 'artifact_id': 'a'*32+'-1.csv'}
    job.write_text(json.dumps(spec))
    result = local.restore_job(job, names=True)
    assert result['disambiguated_objects'] == 1
    assert '合成甲' not in json.dumps(result, ensure_ascii=False)
    assert 'SYNTHETIC-0012' not in json.dumps(result, ensure_ascii=False)
    restored = load_workbook(result['output_path'])
    assert restored['明细']['A2'].value == '合成甲1（SYNTHETIC-0012）'
    assert restored['明细']['B2'].value == 5
    assert restored['隐藏表']['B1'].value == '=1+2'


def test_main_suppresses_exception_contents(helper, monkeypatch, capsys):
    local, mapping, source, job = helper
    def fail(path):
        print('SYNTHETIC_PRIVATE_VALUE')
        raise ValueError('SYNTHETIC_PRIVATE_VALUE')
    monkeypatch.setattr(local, 'restore_job', fail)
    monkeypatch.setattr(sys, 'argv', ['local_restore_excel.py', '--job', str(job)])
    assert local.main() == 1
    captured = capsys.readouterr()
    assert 'SYNTHETIC_PRIVATE_VALUE' not in captured.out + captured.err
    assert json.loads(captured.out)['error'] == 'LOCAL_RESTORE_FAILED'


def test_role_snapshot_uses_current_roster_and_returns_only_anonymous_ids(helper, tmp_path):
    local, mapping, source, job = helper
    from privacy_data_agent.models import EntityType, MappingEntry, MappingFile
    saved = MappingFile.model_validate_json(mapping.read_text())
    manager_token = 'PDA_' + 'B'*16
    saved.entries.append(MappingEntry(entity_type=EntityType.EMPLOYEE_ID, original='OTHER-0034', token=manager_token))
    mapping.write_text(saved.model_dump_json())
    book = Workbook()
    book.active.title = '汇报关系'
    book.active.append(['姓名', '工号', '直线上级', '业务线上级'])
    book.active.append(['合成下属', 'SYNTHETIC-0012', '合成主管', 'OTHER-0034'])
    book.active.append(['合成主管', 'OTHER-0034', None, None])
    roster = tmp_path / 'roster.xlsx'
    book.save(roster)
    spec = json.loads(job.read_text())
    spec['roster'] = {'path': str(roster), 'artifact_id': 'a'*32+'-1.csv'}
    job.write_text(json.dumps(spec))
    before = mapping.read_bytes()
    result = local.role_snapshot(job)
    assert result['status'] == 'sanitized_roles'
    assert result['leaders'] == [manager_token]
    assert result['rated_leaders'] == []
    assert len(result['relations']) == 2 and result['unresolved'] == []
    assert not any(value in json.dumps(result, ensure_ascii=False) for value in ['合成下属', '合成主管', 'SYNTHETIC-0012', 'OTHER-0034'])
    assert mapping.read_bytes() == before


def test_trusted_launcher_needs_verified_job_source_and_exact_code(tmp_path):
    gate = module('restore_launcher_gate', 'desktop_hook.py')
    gate.DISPLAY_MARKER = tmp_path / 'inactive.json'
    source = tmp_path / 'report.xlsx'
    source.write_bytes(b'synthetic workbook')
    job = tmp_path / 'report.restore-job.json'
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    job.write_text(json.dumps({'source': str(source), 'sha256': digest}))
    value = {'required': True, 'generated_outputs': {str(source): digest,
              str(job): hashlib.sha256(job.read_bytes()).hexdigest()}}
    launcher = ROOT / 'local_restore_excel.py'
    command = shlex.join([gate.privacy_python(), str(launcher), '--job', str(job)])
    assert gate.trusted_local_restore_launcher('exec_command', {'cmd': command}, value)
    assert gate.trusted_local_restore_launcher('exec_command', {'cmd': command + ' --names'}, value)
    assert not gate.trusted_local_restore_launcher('exec_command', {'cmd': command + ' --mapping secret.json'}, value)
    assert not gate.trusted_local_restore_launcher('exec_command', {'cmd': command + '; cat secret'}, value)
    assert not gate.trusted_local_restore_launcher('exec_command', {'cmd': command + ' --names --mapping secret.json'}, value)
    job.write_text(job.read_text() + ' ')
    assert not gate.trusted_local_restore_launcher('exec_command', {'cmd': command}, value)


def test_authoritative_roster_must_have_completed_gateway_read(tmp_path):
    gate = module('roster_restore_gate', 'desktop_hook.py')
    source = tmp_path / 'report.xlsx'
    source.write_bytes(b'synthetic registered report')
    roster = tmp_path / 'roster.xlsx'
    roster.write_bytes(b'synthetic roster not directly readable by AI')
    artifact = 'b'*32+'-2.csv'
    prepared = tmp_path / artifact
    prepared.write_text('sanitized roster')
    job = tmp_path / 'report.restore-job.json'
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    job.write_text(json.dumps({'source': str(source), 'sha256': digest,
                              'roster': {'path': str(roster), 'artifact_id': artifact}}))
    value = {'required': True, 'generated_outputs': {str(source): digest,
             str(job): hashlib.sha256(job.read_bytes()).hexdigest()}}
    command = shlex.join([gate.privacy_python(), str(ROOT / 'local_restore_excel.py'), '--job', str(job), '--names'])
    assert not gate.trusted_local_restore_launcher('exec_command', {'cmd': command}, value)
    value.update(prepared=[str(prepared)], artifacts={artifact: str(roster)})
    assert gate.trusted_local_restore_launcher('exec_command', {'cmd': command}, value)
    assert gate.trusted_local_restore_launcher('exec_command', {'cmd': command.replace('--names', '--roles')}, value)
    assert not gate.trusted_local_restore_launcher('exec_command', {'cmd': command + ' --roles'}, value)
    value['failed_inputs'] = [str(roster)]
    value['failed'] = True
    assert not gate.trusted_local_restore_launcher('exec_command', {'cmd': command}, value)


def test_restored_private_output_and_computer_use_stay_protected(tmp_path, monkeypatch):
    gate = module('private_restore_gate', 'desktop_hook.py')
    gate.PRIVATE_ROOT = tmp_path / 'private-display'
    gate.DISPLAY_MARKER = tmp_path / 'active.json'
    gate.DISPLAY_MARKER.write_text('{"launching":true}')
    private = gate.PRIVATE_ROOT / 'restored-excel/result.xlsx'
    assert gate.private_display_denied({'tool_name': 'Read', 'tool_input': {'file_path': str(private)}})
    assert gate.private_display_denied({'tool_name': 'mcp__cua_repl__js', 'tool_input': {'code': 'await cua.getState()'}})


def test_guarded_hook_routes_only_the_verified_local_restorer(tmp_path):
    gate = module('guarded_restore_route', 'desktop_hook.py')
    gate.DISPLAY_MARKER = tmp_path / 'inactive.json'
    source = tmp_path / 'report.xlsx'
    source.write_bytes(b'synthetic registered output')
    job = tmp_path / 'report.restore-job.json'
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    job.write_text(json.dumps({'source': str(source), 'sha256': digest}))
    state = tmp_path / 'hooks'
    marker = state / (hashlib.sha256(b'restore-route').hexdigest() + '.json')
    original = tmp_path / 'unapproved.xlsx'
    value = {'required': True, 'failed': True, 'failed_inputs': [str(original)], 'prepared': [],
             'inputs': [{'path': str(original), 'role': 'sensitive', 'ready': False}],
             'generated_outputs': {str(source): digest, str(job): hashlib.sha256(job.read_bytes()).hexdigest()}}
    gate.save_state(marker, value)
    command = shlex.join([gate.privacy_python(), str(ROOT / 'local_restore_excel.py'), '--job', str(job)])
    event = {'hook_event_name': 'PreToolUse', 'session_id': 'restore-route', 'cwd': str(tmp_path),
             'tool_name': 'exec_command', 'tool_input': {'cmd': command}}
    routed = gate.hook(event, state)['hookSpecificOutput']
    assert routed['permissionDecision'] == 'allow'
    assert routed['updatedInput']['cmd'] == command
    assert routed['updatedInput']['sandbox_permissions'] == 'require_escalated'
    event.update(tool_name='Read', tool_input={'file_path': str(original)})
    assert gate.hook(event, state)['hookSpecificOutput']['permissionDecision'] == 'deny'
