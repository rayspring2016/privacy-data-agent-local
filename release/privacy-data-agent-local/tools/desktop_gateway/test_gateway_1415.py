"""1.4.15: repeated column names are told apart by position instead of stopping the file. Synthetic only."""
import json
import sys
from pathlib import Path

import pytest
from openpyxl import Workbook

sys.path.insert(0, str(Path(__file__).resolve().parent))
import safe_files as safe
import desktop_privacy as gateway

HEADER = ['姓名', '部门', '金额', '姓名', '部门', '金额', '身份证号', '身份证号', '负责人', '负责人']
ROWS = [['张测甲', '合成研发部', 111, '王测乙', '合成销售部', 222, '11010519491231002X', '11010519491231002X', '李测丙', '赵测丁']]
PRIVATE = ('张测甲', '王测乙', '李测丙', '赵测丁', '合成研发部', '合成销售部', '11010519491231002X', '110105194912310021')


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
    import importlib
    monkeypatch.setattr(importlib, 'reload', lambda module: module)


def run(tmp_path, header, rows, suffix='.xlsx', **arguments):
    path = tmp_path.resolve() / ('repeated' + suffix)
    if suffix == '.csv':
        path.write_text('\n'.join(','.join(map(str, line)) for line in [header, *rows]), encoding='utf-8')
    else:
        book = Workbook()
        for values in [header, *rows]:
            book.active.append(values)
        book.save(path)
    state = tmp_path / 'state'
    made = gateway.call('prepare_file', {'source_path': str(path), **arguments}, state)
    page = gateway.call('read_prepared', {'artifact_id': made['artifact_ids'][0]}, state)
    return made, page, json.dumps(page['rows'], ensure_ascii=False)


@pytest.mark.parametrize('suffix', ['.xlsx', '.csv'])
@pytest.mark.parametrize('arguments', [
    {'policy': {'salary': 'keep'}}, {'policy': {'salary': 'mask'}}, {'policy': {'department': 'keep'}},
    {'column_rules': {'mask': ['姓名', '负责人'], 'others': 'auto'}}])
def test_repeated_identity_columns_stay_hidden(tmp_path, suffix, arguments):
    _, page, shown = run(tmp_path, HEADER, ROWS, suffix, **arguments)
    hidden = PRIVATE if arguments.get('policy', {}).get('department') != 'keep' else tuple(
        value for value in PRIVATE if '部' not in value)
    assert not any(value in shown for value in hidden)
    assert len(page['columns']) == len(HEADER)
    assert not any(value in json.dumps(page['columns'], ensure_ascii=False) for value in PRIVATE)


def test_repeated_figures_are_kept_and_told_apart(tmp_path):
    _, page, shown = run(tmp_path, HEADER, ROWS, policy={'salary': 'keep'})
    assert '111' in shown and '222' in shown
    assert {'金额（C列）', '金额（F列）'} <= {column['label'] for column in page['columns']}


def test_masking_a_repeated_name_covers_every_column_of_it(tmp_path):
    _, _, shown = run(tmp_path, HEADER, ROWS, column_rules={'mask': ['金额'], 'others': 'auto'})
    assert '111' not in shown and '222' not in shown


def test_keeping_one_of_them_by_letter_works_and_by_name_asks(tmp_path):
    with pytest.raises(ValueError, match='COLUMN_AMBIGUOUS'):
        run(tmp_path, HEADER, ROWS, column_rules={'keep': ['部门'], 'others': 'auto'})
    _, _, shown = run(tmp_path, HEADER, ROWS, column_rules={'keep': [{'letter': 'B'}], 'others': 'auto'})
    assert '合成研发部' in shown and '合成销售部' not in shown


def test_keeping_the_other_columns_still_asks_about_repeated_identity_columns(tmp_path):
    with pytest.raises(ValueError, match='COLUMN_RULES_UNRESOLVED_SENSITIVE'):
        run(tmp_path, HEADER, ROWS, column_rules={'mask': ['金额'], 'others': 'keep'})
