"""Restore must never report success with residual tokens or ambiguous mappings (synthetic only)."""
import codecs
from pathlib import Path

import pytest

from privacy_data_agent.models import EntityType, MappingEntry, MappingFile
from privacy_data_agent.restorer import restore_bytes

T1, T2, T3 = 'PDA_' + 'A' * 16, 'PDA_' + 'B' * 16, 'PDA_' + 'C' * 16


def mapping(*entries):
    return MappingFile(entries=[MappingEntry(entity_type=t, original=o, token=k) for t, o, k in entries])


def test_unmapped_token_is_not_a_successful_restore():
    m = mapping((EntityType.EMPLOYEE, '测试甲', T1))
    with pytest.raises(ValueError) as error:
        restore_bytes(f'{T1},{T2}\n'.encode(), 'a.csv', m)
    assert error.value.args[0] == 'RESTORE_RESIDUAL_TOKENS'
    assert T2 not in str(error.value)            # the message never echoes tokens or originals


def test_review_token_residual_detected():
    m = mapping((EntityType.EMPLOYEE, '测试甲', T1))
    with pytest.raises(ValueError):
        restore_bytes(f'{T1},PDA_REVIEW_{"D" * 16}\n'.encode(), 'a.csv', m)


def test_original_containing_a_token_is_not_replaced_twice():
    m = mapping((EntityType.CUSTOMER, f'客户{T2}样例', T1), (EntityType.EMPLOYEE, '测试乙', T2))
    out = restore_bytes(f'{T1}\n'.encode(), 'a.csv', m).decode('utf-8-sig')
    assert out.strip() == f'客户{T2}样例'


def test_same_token_across_entity_types_is_a_conflict():
    m = mapping((EntityType.EMPLOYEE, '测试甲', T1), (EntityType.CUSTOMER, '甲公司', T1))
    with pytest.raises(ValueError) as error:
        restore_bytes(f'{T1}\n'.encode(), 'a.csv', m)
    assert error.value.args[0] == 'RESTORE_MAPPING_CONFLICT'


def test_alias_entries_of_one_entity_type_still_restore():
    m = mapping((EntityType.EMPLOYEE, '测试甲', T1), (EntityType.EMPLOYEE, '旧名甲', T1))
    assert restore_bytes(f'{T1}\n'.encode(), 'a.csv', m).decode().strip() == '测试甲'


def test_csv_bom_is_preserved_and_plain_stays_plain():
    m = mapping((EntityType.EMPLOYEE, '测试甲', T1))
    with_bom = restore_bytes(codecs.BOM_UTF8 + f'{T1}\n'.encode(), 'a.csv', m)
    assert with_bom.startswith(codecs.BOM_UTF8)
    assert not restore_bytes(f'{T1}\n'.encode(), 'a.csv', m).startswith(codecs.BOM_UTF8)


def test_non_utf8_input_gets_a_clear_error():
    m = mapping((EntityType.EMPLOYEE, '测试甲', T1))
    with pytest.raises(ValueError) as error:
        restore_bytes('姓名\n测试'.encode('gb18030'), 'a.csv', m)
    assert error.value.args[0] == 'RESTORE_INPUT_ENCODING'


def test_upload_restore_leaves_no_plaintext_mapping_behind(tmp_path, monkeypatch):
    import tempfile
    from privacy_data_agent.web_helpers import restore_report_upload
    monkeypatch.setattr(tempfile, 'tempdir', str(tmp_path))
    plain = mapping((EntityType.EMPLOYEE, '测试甲', T1)).model_dump_json().encode()
    restore_report_upload(f'{T1}\n'.encode(), 'a.csv', 'map.json', plain)
    with pytest.raises(ValueError):                       # failure path must clean up too
        restore_report_upload(f'{T2}\n'.encode(), 'a.csv', 'map.json', plain)
    assert list(tmp_path.iterdir()) == []


def test_cli_restore_refuses_to_overwrite_and_leaves_no_partial_file(tmp_path):
    from privacy_data_agent.local_pipeline import restore_report_file
    mapping_path = tmp_path / 'm.json'
    mapping_path.write_text(mapping((EntityType.EMPLOYEE, '测试甲', T1)).model_dump_json(), encoding='utf-8')
    report = tmp_path / 'r.md'; report.write_text(f'{T1}', encoding='utf-8')
    out = tmp_path / 'r.restored.md'; out.write_text('keep me', encoding='utf-8')
    with pytest.raises(FileExistsError):
        restore_report_file(report, mapping_path, out)
    assert out.read_text(encoding='utf-8') == 'keep me'
    report.write_text(f'{T2}', encoding='utf-8')          # residual -> failure, no output created
    fresh = tmp_path / 'fresh.md'
    with pytest.raises(ValueError):
        restore_report_file(report, mapping_path, fresh)
    assert not fresh.exists() and not list(tmp_path.glob('.*tmp*'))
