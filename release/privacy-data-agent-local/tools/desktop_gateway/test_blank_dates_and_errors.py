"""Kept columns with blank dates, and errors that say what is wrong (synthetic data only)."""
import datetime
import json
from pathlib import Path
import sys

from openpyxl import Workbook
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import safe_files as safe
import desktop_privacy as gateway


class Store:
    mapping = safe.MappingFile()
    def __enter__(self): return self
    def __exit__(self, *a): pass
    def save(self, mapping): pass


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.setattr(safe, 'UnifiedIdentityStore', Store)
    monkeypatch.setattr(safe, 'verify_engine', lambda: None)
    monkeypatch.setattr(safe, 'local_display_settings', lambda path: None)


def book(tmp_path, value):
    path = tmp_path / 'synthetic.xlsx'
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = 'S1'
    for row in [['姓名', '登记', '备注'], ['测试甲', value, 'x'], ['测试乙', None, None]]:
        sheet.append(row)
    workbook.save(path)
    return path


def failure(monkeypatch, state, arguments):
    real = gateway.call
    monkeypatch.setattr(gateway, 'call', lambda name, args: real(name, args, state))
    result = gateway.rpc({'id': 1, 'method': 'tools/call', 'params': {'name': 'prepare_file', 'arguments': arguments}})['result']
    assert result['isError']
    return result['content'][0]['text']


@pytest.mark.parametrize('value', [datetime.datetime(2026, 1, 2), datetime.time(9, 0), datetime.timedelta(hours=1), 1.5, True, 'text'])
@pytest.mark.parametrize('others', ['auto', 'mask'])
def test_kept_column_with_blank_cells(tmp_path, value, others):
    state = tmp_path / 'state'
    made = gateway.call('prepare_file', {'source_path': str(book(tmp_path, value)),
                                         'column_rules': {'keep': ['登记'], 'others': others}}, state)
    page = gateway.call('read_prepared', {'artifact_id': made['artifact_ids'][0]}, state)
    assert page['rows'][0][1] not in {'', safe.HIDDEN} and page['rows'][1][1] == ''
    assert '测试甲' not in json.dumps(page, ensure_ascii=False)


def test_read_prepared_default_page_is_bounded(tmp_path):
    path = tmp_path / 'many-rows.csv'
    path.write_text('月薪\n' + ''.join('1000\n' for _ in range(60)), encoding='utf-8')
    state = tmp_path / 'state'
    made = gateway.call('prepare_file', {'source_path': str(path), 'policy': {'salary': 'mask'}}, state)
    page = gateway.call('read_prepared', {'artifact_id': made['artifact_ids'][0]}, state)
    assert len(page['rows']) == 50 and page['data_rows'] == 60 and page['next_offset'] == 50


@pytest.mark.parametrize('sheet', ['', ' ', 1])
def test_bad_sheet_is_refused_with_an_explanation(tmp_path, monkeypatch, sheet):
    text = failure(monkeypatch, tmp_path / 'state', {
        'source_path': str(book(tmp_path, 'x')), 'column_rules': {'keep': [{'header': '登记', 'sheet': sheet}]}})
    assert 'INVALID_COLUMN_RULES' in text and 'sheet 可省略' in text


def test_missing_column_is_explained(tmp_path, monkeypatch):
    text = failure(monkeypatch, tmp_path / 'state', {
        'source_path': str(book(tmp_path, 'x')), 'column_rules': {'keep': [{'header': '登记', 'sheet': '不存在'}]}})
    assert 'COLUMN_NOT_FOUND' in text and '工作表名' in text


@pytest.mark.parametrize('kind', [TypeError, KeyError])
def test_program_error_is_not_reported_as_a_bad_file(tmp_path, monkeypatch, kind):
    def broken(*args, **kwargs): raise kind('测试甲 secret')
    monkeypatch.setattr(safe, 'anonymize_dataframe', broken)
    text = failure(monkeypatch, tmp_path / 'state', {'source_path': str(book(tmp_path, 'x')), 'policy': {'salary': 'mask'}})
    assert 'GATEWAY_INTERNAL_ERROR' in text and '.py:' in text
    assert 'secret' not in text and '测试甲' not in text and str(tmp_path) not in text


def test_zip_that_is_not_a_workbook_is_still_a_parse_failure(tmp_path, monkeypatch):
    import zipfile
    path = tmp_path / 'fake.xlsx'
    with zipfile.ZipFile(path, 'w') as archive: archive.writestr('a.txt', 'x')
    text = failure(monkeypatch, tmp_path / 'state', {'source_path': str(path), 'policy': {'salary': 'mask'}})
    assert 'INPUT_PARSE_FAILED' in text
