import json
import re
from pathlib import Path
import zipfile
from io import BytesIO

import pytest
from cryptography.fernet import Fernet
from openpyxl import load_workbook

from privacy_data_agent.web_helpers import anonymize_batch, anonymize_upload, decrypt_mapping_json, restore_report_upload


SAMPLE = '姓名,工号,部门\n合成测试甲,TEST001,合成部门\n'.encode()


@pytest.mark.parametrize('encrypted', [False, True])
def test_single_names_match_and_new_mapping_restores(encrypted):
    key = Fernet.generate_key().decode() if encrypted else None
    result = anonymize_upload('2026达成.csv', SAMPLE, encryption_key=key)
    stem = result['export_stem']
    assert re.fullmatch(r'2026达成_\d{8}-\d{6}_[a-f0-9]{8}', stem)
    assert result['download_name'] == stem + '_anonymized.xlsx'
    assert result['mapping_download_name'] == stem + '_mapping.local.json'
    assert result['zip_download_name'] == stem + '_脱敏包.zip'
    with zipfile.ZipFile(BytesIO(result['zip_bundle'])) as archive:
        assert set(archive.namelist()) == {result['download_name'], result['mapping_download_name'], 'README.txt'}
        mapping = archive.read(result['mapping_download_name'])
        assert result['mapping_download_name'] in archive.read('README.txt').decode()
        restored = restore_report_upload(archive.read(result['download_name']), result['download_name'],
                                         result['mapping_download_name'], mapping, decryption_key=key)
    book = load_workbook(BytesIO(restored['content']));assert book.active['A2'].value == '合成测试甲'


def test_repeated_runs_have_distinct_names_without_migrating_prior_results():
    old = anonymize_upload('data.csv', SAMPLE)
    old_bytes = old['zip_bundle']
    new = anonymize_upload('data.csv', SAMPLE)
    assert old['mapping_download_name'] != new['mapping_download_name']
    assert old['zip_bundle'] == old_bytes


@pytest.mark.parametrize('encrypted', [False, True])
def test_batch_names_and_duplicate_inputs_are_consistent(encrypted):
    key = Fernet.generate_key().decode() if encrypted else None
    result = anonymize_batch([('同名.csv', SAMPLE), ('同名.csv', SAMPLE)], encryption_key=key)
    assert result['files_processed'] == 2
    with zipfile.ZipFile(BytesIO(result['consolidated_zip'])) as archive:
        assert 'mapping.local.json' not in archive.namelist()
        assert result['mapping_download_name'] in archive.namelist()
        assert result['zip_download_name'] == result['export_stem'] + '_脱敏数据包.zip'
        payload = archive.read(result['mapping_download_name'])
        mapping = decrypt_mapping_json(payload, key) if key else payload.decode()
        assert json.loads(mapping)['entries']
        assert len({r['download_name'] for r in result['results']}) == 2
        for item in result['results']:
            assert item['download_name'] in archive.namelist()
            with zipfile.ZipFile(BytesIO(item['zip_bundle'])) as one:
                assert item['download_name'] in one.namelist()
                assert item['mapping_download_name'] in one.namelist()


def test_formal_export_excludes_unused_old_test_entries_but_keeps_shared_ids(tmp_path, monkeypatch):
    from privacy_data_agent import identity_store
    monkeypatch.setattr(identity_store, 'identity_mapping_path', lambda: tmp_path / 'registry/mapping.local.json')
    old = anonymize_upload('旧测试.csv', '姓名,工号\n合成旧测试,OLD001\n'.encode(), consistent_ids=True)
    new = anonymize_upload('正式数据.csv', SAMPLE, consistent_ids=True)
    assert '合成旧测试' in new['mapping_json']
    assert '合成旧测试' not in new['export_mapping_json']
    with zipfile.ZipFile(BytesIO(new['zip_bundle'])) as archive:
        assert '合成旧测试' not in archive.read(new['mapping_download_name']).decode()
    again = anonymize_upload('正式数据.csv', SAMPLE, consistent_ids=True)
    assert new['anonymized_csv'] == again['anonymized_csv']
    assert (tmp_path / 'registry/mapping.local.json').is_file()


@pytest.mark.parametrize('batch', [False, True])
@pytest.mark.parametrize('encrypted', [False, True])
def test_web_download_buttons_use_the_same_batch_names(tmp_path, monkeypatch, batch, encrypted):
    import streamlit as st
    from streamlit.testing.v1 import AppTest
    from privacy_data_agent import identity_store
    monkeypatch.setattr(identity_store, 'identity_mapping_path', lambda: tmp_path / 'registry/mapping.local.json')
    key = Fernet.generate_key().decode() if encrypted else None
    if batch:
        result = anonymize_batch([('合成甲.csv', SAMPLE), ('合成乙.csv', SAMPLE)], encryption_key=key)
    else:
        result = anonymize_upload('合成数据.csv', SAMPLE, encryption_key=key)
    captured = {}
    original = st.download_button
    def record(*args, **kwargs):
        captured[kwargs.get('key')] = kwargs
        return original(*args, **kwargs)
    monkeypatch.setattr(st, 'download_button', record)
    app = AppTest.from_file(str(Path(__file__).parents[1] / 'src/privacy_data_agent/web_app.py')).run()
    assert not app.exception
    app.session_state['encryption_key'] = key
    app.session_state['anonymize_batch_result' if batch else 'anonymize_result'] = result
    app.run()
    assert not app.exception
    if batch:
        assert captured['download_batch_zip']['file_name'] == result['zip_download_name']
        assert captured['download_batch_file_0']['file_name'] == result['results'][0]['download_name']
    else:
        assert captured['download_zip']['file_name'] == result['zip_download_name']
        assert captured['download_xlsx']['file_name'] == result['download_name']
        assert captured['download_json']['file_name'] == result['mapping_download_name']
        assert captured['download_json']['data'] == (result['encrypted_mapping_json'] if key else result['export_mapping_json'].encode())
