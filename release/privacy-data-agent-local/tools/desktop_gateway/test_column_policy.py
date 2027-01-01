"""Column-level policy regressions (synthetic data only; never the real identity store).

Defect: prepare_file could only express category keep/mask. Any unrecognised column was
unconditionally replaced by '[本地已隐藏]' (field_N_hidden), so "mask only these columns,
keep the rest" could not be requested. These tests pin the contract for `column_rules`.
"""
import csv
import json
import sys
from pathlib import Path

import pytest
from openpyxl import Workbook

sys.path.insert(0, str(Path(__file__).resolve().parent))
import safe_files as safe
import desktop_privacy as gateway

HIDDEN = '[本地已隐藏]'


class SyntheticStore:
    mapping = safe.MappingFile()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def save(self, mapping):
        self.mapping = mapping


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.setattr(safe, 'UnifiedIdentityStore', SyntheticStore)
    monkeypatch.setattr(safe, 'verify_engine', lambda: None)
    monkeypatch.setattr(safe, 'local_display_settings', lambda path: None)


ROWS = [['姓名', '备注', '项目', '金额'],
        ['测试甲', '加班 3 小时', 'Alpha', '100'],
        ['测试乙', '按期交付', 'Beta', '200']]


def make_csv(tmp_path, rows=ROWS, name='synthetic.csv'):
    path = tmp_path / name
    with path.open('w', encoding='utf-8-sig', newline='') as stream:
        csv.writer(stream).writerows(rows)
    return path


def run(path, tmp_path, rules=None, **kw):
    state = tmp_path / 'state'
    result = safe.prepare(path, state, {'salary': 'mask'}, column_rules=rules, **kw)
    out = Path(result['prepared_files'][0])
    table = list(csv.reader(out.open(encoding='utf-8-sig', newline='')))
    return result, table, state


def test_mask_listed_keep_rest_exact(tmp_path):
    _, table, _ = run(make_csv(tmp_path), tmp_path, {'mask': ['备注'], 'others': 'keep', 'keep': ['姓名']})
    headers, data = table[0], table[1:]
    assert [r[1] for r in data] == [HIDDEN, HIDDEN]
    assert [r[2] for r in data] == ['Alpha', 'Beta']          # kept cell-for-cell
    assert [r[0] for r in data] == ['测试甲', '测试乙']        # explicitly kept name column
    assert headers[2].endswith('_kept') and headers[1].endswith('_hidden')


def test_keep_listed_rest_default(tmp_path):
    _, table, _ = run(make_csv(tmp_path), tmp_path, {'keep': ['项目']})
    data = table[1:]
    assert [r[2] for r in data] == ['Alpha', 'Beta']
    assert all(r[1] == HIDDEN for r in data)                  # unknown column stays masked (auto)
    assert all(r[0].startswith('PDA_') for r in data)         # name column still tokenised


def test_unresolved_sensitive_column_blocks_when_others_keep(tmp_path):
    with pytest.raises(ValueError) as error:
        run(make_csv(tmp_path), tmp_path, {'mask': ['备注'], 'others': 'keep'})
    assert error.value.args[0] == 'COLUMN_RULES_UNRESOLVED_SENSITIVE'


def test_selectors_by_letter_and_index_equal_header(tmp_path):
    by_header = run(make_csv(tmp_path), tmp_path, {'keep': ['项目']})[1]
    by_letter = run(make_csv(tmp_path, name='b.csv'), tmp_path, {'keep': [{'letter': 'C'}]})[1]
    by_index = run(make_csv(tmp_path, name='c.csv'), tmp_path, {'keep': [{'index': 3}]})[1]
    assert [r[2] for r in by_header[1:]] == [r[2] for r in by_letter[1:]] == [r[2] for r in by_index[1:]]


def test_header_normalisation(tmp_path):
    rows = [['姓名', ' 备 注\n', '项目'], ['测试甲', 'x', 'Alpha']]
    _, table, _ = run(make_csv(tmp_path, rows), tmp_path, {'mask': ['备注'], 'others': 'keep', 'keep': ['姓名']})
    assert table[1][1] == HIDDEN and table[1][2] == 'Alpha'


@pytest.mark.parametrize('rules,code', [
    ({'keep': ['不存在']}, 'COLUMN_NOT_FOUND'),
    ({'keep': [{'index': 9}]}, 'COLUMN_NOT_FOUND'),
    ({'keep': [{'letter': 'ZZ'}]}, 'COLUMN_NOT_FOUND'),
    ({'keep': ['项目'], 'mask': ['项目']}, 'INVALID_COLUMN_RULES'),
    ({'keep': ['项目', {'letter': 'C'}]}, 'INVALID_COLUMN_RULES'),
    ({'bogus': ['项目']}, 'INVALID_COLUMN_RULES'),
    ({'others': 'maybe'}, 'INVALID_COLUMN_RULES'),
    ({'keep': [{'index': 0}]}, 'INVALID_COLUMN_RULES'),
    ({'keep': []}, 'INVALID_COLUMN_RULES'),
])
def test_bad_selectors_never_pick_silently(tmp_path, rules, code):
    with pytest.raises(ValueError) as error:
        run(make_csv(tmp_path), tmp_path, rules)
    assert error.value.args[0] == code


def test_keeping_one_of_two_same_named_columns_is_still_a_question(tmp_path):
    with pytest.raises(ValueError) as error:
        run(make_csv(tmp_path, [['项目', '项目'], ['a', 'b']]), tmp_path, {'keep': ['项目']})
    assert error.value.args[0] == 'COLUMN_AMBIGUOUS'


def test_category_keep_still_works_without_column_rules(tmp_path):
    _, table, _ = run(make_csv(tmp_path), tmp_path, None)
    assert all(r[1] == HIDDEN and r[2] == HIDDEN for r in table[1:])


def test_read_prepared_carries_rules_and_rejects_tamper(tmp_path):
    result, _, state = run(make_csv(tmp_path), tmp_path, {'keep': ['项目']})
    artifact = Path(result['prepared_files'][0]).name
    page = gateway.call('read_prepared', {'artifact_id': artifact}, state)
    assert page['status'] == 'sanitized'
    assert any(c['kind'] == 'kept' and c['label'] == '项目' for c in page['columns'])
    assert page['applied_column_rules']['keep'] == ['项目']
    # Drop the rules from the manifest: 'kept' columns must no longer pass the audit.
    index = state / 'private/published.json'
    manifest = json.loads(index.read_text())
    manifest[artifact].pop('column_rules')
    index.write_text(json.dumps(manifest))
    with pytest.raises(ValueError):
        gateway.call('read_prepared', {'artifact_id': artifact}, state)


def test_gateway_schema_exposes_column_rules():
    schema = next(t for t in gateway.TOOLS if t['name'] == 'prepare_file')['inputSchema']['properties']
    assert 'column_rules' in schema


def xlsx(tmp_path, sheets):
    path = tmp_path / 'synthetic.xlsx'
    book = Workbook()
    book.remove(book.active)
    for title, rows in sheets.items():
        sheet = book.create_sheet(title)
        for row in rows:
            sheet.append(row)
    book.save(path)
    return path


def test_xlsx_sheet_qualified_and_leading_blank_columns(tmp_path):
    rows = [[None, '姓名', '备注', '项目'], [None, '测试甲', 'x', 'Alpha']]    # column A empty
    path = xlsx(tmp_path, {'S1': rows, 'S2': [['姓名', '项目'], ['测试乙', 'Beta']]})
    state = tmp_path / 'state'
    out = safe.prepare(path, state, None, column_rules={'keep': [{'sheet': 'S1', 'letter': 'D'}]})
    first = list(csv.reader(Path(out['prepared_files'][0]).open(encoding='utf-8-sig', newline='')))
    assert first[1][-1] == 'Alpha'                       # letter D = sheet column D, not compressed index
    second = list(csv.reader(Path(out['prepared_files'][1]).open(encoding='utf-8-sig', newline='')))
    assert all(not cell == 'Beta' for cell in second[1])  # other sheet untouched by sheet-qualified rule


def test_xlsx_unqualified_selector_missing_everywhere_fails(tmp_path):
    path = xlsx(tmp_path, {'S1': [['姓名', '项目'], ['测试甲', 'A']], 'S2': [['姓名', '项目'], ['测试乙', 'B']]})
    with pytest.raises(ValueError) as error:
        safe.prepare(path, tmp_path / 'state', None, column_rules={'keep': ['不存在']})
    assert error.value.args[0] == 'COLUMN_NOT_FOUND'
