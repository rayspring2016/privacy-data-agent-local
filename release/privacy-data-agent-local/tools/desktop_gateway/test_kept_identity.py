"""Keeping identity columns must not break person matching (synthetic data only)."""
import csv
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import safe_files as safe
import desktop_privacy as gateway

HEADERS = ['工号', '姓名', '部门', '邮箱', '身份证号', '基本工资']
ROWS = [['T001', '测试甲', '测试一部', 'a@example.com', '11010519491231002X', '10000'],
        ['T002', '测试乙', '测试二部', 'b@example.com', '110105194912310038', '12000']]


class Store:
    mapping = safe.MappingFile()
    saved = None
    def __enter__(self): return self
    def __exit__(self, *a): pass
    def save(self, mapping): Store.saved = mapping


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.setattr(safe, 'UnifiedIdentityStore', Store)
    monkeypatch.setattr(safe, 'verify_engine', lambda: None)
    monkeypatch.setattr(safe, 'local_display_settings', lambda path: None)


def run(tmp_path, rows, **settings):
    path = tmp_path / 'synthetic.csv'
    with path.open('w', encoding='utf-8-sig', newline='') as stream:
        csv.writer(stream).writerows([HEADERS] + rows)
    state = tmp_path / 'state'
    made = gateway.call('prepare_file', {'source_path': str(path), **settings}, state)
    return gateway.call('read_prepared', {'artifact_id': made['artifact_ids'][0]}, state)['rows']


@pytest.mark.parametrize('column', [0, 3, 4])
def test_one_kept_identity_column(tmp_path, column):
    rows = run(tmp_path, ROWS, column_rules={'keep': [HEADERS[column]]})
    assert [r[column] for r in rows] == [r[column] for r in ROWS]
    for index in {0, 1, 3, 4} - {column}:
        assert all(r[index].startswith('PDA_') for r in rows)
    assert rows[0][1] != rows[1][1]


def test_mask_only_names_and_keep_everything_else(tmp_path):
    rest = [h for h in HEADERS if h != '姓名']
    rows = run(tmp_path, ROWS, column_rules={'mask': ['姓名'], 'keep': rest, 'others': 'keep'})
    assert [r[:1] + r[2:] for r in rows] == [r[:1] + r[2:] for r in ROWS]
    # Matched through the kept id, so names get normal numbers instead of review placeholders.
    assert all(r[1].startswith('PDA_') and not r[1].startswith('PDA_REVIEW_') for r in rows)


def test_placeholder_never_enters_the_identity_store(tmp_path):
    run(tmp_path, ROWS, column_rules={'keep': ['姓名', '部门']})
    assert safe.HIDDEN not in Store.saved.model_dump_json()


def test_a_real_conflict_still_stops(tmp_path):
    rows = [ROWS[0], ['T001', '测试乙', *ROWS[1][2:]]]
    with pytest.raises(ValueError) as error:
        run(tmp_path, rows, column_rules={'keep': ['工号']})
    assert gateway.error_code(error.value, 'prepare_file') == 'IDENTITY_REVIEW_REQUIRED'
