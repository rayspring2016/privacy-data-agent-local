"""Combined "姓名+工号" column: anonymised identifiers must match the unified identity mapping (synthetic only)."""
import csv
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import safe_files as safe
import desktop_privacy as gateway
from privacy_data_agent import identity_store
from privacy_data_agent.mapping_store import load_local_mapping
from privacy_data_agent.restorer import restore_report

TOKEN = re.compile(r'PDA_(?:REVIEW_)?[A-F0-9]{16}')


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    # Real UnifiedIdentityStore, but pointed at a temp file: persistence across files is what is tested.
    store = tmp_path / 'identities' / 'mapping.local.json'
    monkeypatch.setattr(identity_store, 'identity_mapping_path', lambda: store)
    monkeypatch.setattr(safe, 'verify_engine', lambda: None)
    monkeypatch.setattr(safe, 'local_display_settings', lambda path: None)
    return store


def write(tmp_path, name, rows):
    path = tmp_path / name
    with path.open('w', encoding='utf-8-sig', newline='') as stream:
        csv.writer(stream).writerows(rows)
    return path


def prepare(path, tmp_path, rules=None):
    result = safe.prepare(path, tmp_path / 'state', {'salary': 'mask'}, column_rules=rules)
    return list(csv.reader(Path(result['prepared_files'][0]).open(encoding='utf-8-sig', newline='')))


def baseline(tmp_path):
    """File A: separate 工号/姓名 columns establish the identities."""
    table = prepare(write(tmp_path, 'a.csv', [['工号', '姓名'], ['E001', '测试甲'], ['E002', '测试乙']]), tmp_path)
    return {'E001': (table[1][0], table[1][1]), 'E002': (table[2][0], table[2][1])}   # id token, name token


@pytest.mark.parametrize('cell,build', [
    ('测试甲(E001)', lambda n, i: f'{n}({i})'),
    ('测试甲（E001）', lambda n, i: f'{n}（{i}）'),
    ('测试甲 E001', lambda n, i: f'{n} {i}'),
    ('E001 测试甲', lambda n, i: f'{i} {n}'),
    ('E001-测试甲', lambda n, i: f'{i}-{n}'),
    ('测试甲/E001', lambda n, i: f'{n}/{i}'),
])
def test_combined_cell_reuses_existing_tokens_and_keeps_layout(tmp_path, cell, build):
    ids = baseline(tmp_path)
    table = prepare(write(tmp_path, 'b.csv', [['员工信息', '项目'], [cell, 'Alpha']]), tmp_path,
                    {'identity': ['员工信息'], 'keep': ['项目']})
    id_token, name_token = ids['E001']
    assert table[0][0].endswith('_identity')
    assert table[1][0] == build(name_token, id_token)
    assert table[1][1] == 'Alpha'
    assert '测试甲' not in table[1][0] and 'E001' not in table[1][0]


def test_first_file_through_combined_column_is_reused_by_later_separate_columns(tmp_path):
    first = prepare(write(tmp_path, 'b.csv', [['员工信息'], ['测试丙(E003)']]), tmp_path, {'identity': ['员工信息']})
    name_token, id_token = TOKEN.findall(first[1][0])
    later = prepare(write(tmp_path, 'c.csv', [['工号', '姓名'], ['E003', '测试丙']]), tmp_path)
    assert later[1] == [id_token, name_token]


def test_name_only_and_id_only_cells_resolve_through_existing_identities(tmp_path):
    ids = baseline(tmp_path)
    table = prepare(write(tmp_path, 'b.csv', [['员工信息'], ['测试乙'], ['E001']]), tmp_path, {'identity': ['员工信息']})
    assert table[1][0] == ids['E002'][1]          # known name -> same person token
    assert table[2][0] == ids['E001'][0]          # id -> same id token


def test_same_name_different_ids_stay_two_people(tmp_path):
    table = prepare(write(tmp_path, 'b.csv', [['员工信息'], ['测试壬(E031)'], ['测试壬(E032)']]), tmp_path,
                    {'identity': ['员工信息']})
    assert TOKEN.findall(table[1][0])[0] != TOKEN.findall(table[2][0])[0]


def test_restore_returns_the_original_text(tmp_path, isolated):
    baseline(tmp_path)
    table = prepare(write(tmp_path, 'b.csv', [['员工信息'], ['测试甲(E001)']]), tmp_path, {'identity': ['员工信息']})
    assert restore_report(table[1][0], load_local_mapping(isolated)) == '测试甲(E001)'


@pytest.mark.parametrize('cell', ['测试甲 测试乙 E001', '测试甲 E001 E002', '张 三 E001 备注'])
def test_ambiguous_cell_is_rejected_with_the_column_letter_not_guessed(tmp_path, cell):
    with pytest.raises(ValueError) as error:
        prepare(write(tmp_path, 'b.csv', [['项目', '员工信息'], ['A', cell]]), tmp_path, {'identity': ['员工信息']})
    assert error.value.args[0] == 'COLUMN_IDENTITY_UNPARSEABLE' and error.value.columns == ['B']


def test_same_id_with_two_names_in_the_column_is_a_review_conflict(tmp_path):
    with pytest.raises(ValueError) as error:
        prepare(write(tmp_path, 'b.csv', [['员工信息'], ['测试庚(E021)'], ['测试辛(E021)']]), tmp_path,
                {'identity': ['员工信息']})
    assert gateway.error_code(error.value, 'prepare_file') == 'IDENTITY_REVIEW_REQUIRED'


def test_placeholders_and_blanks_pass_through(tmp_path):
    baseline(tmp_path)
    table = prepare(write(tmp_path, 'b.csv', [['员工信息'], [''], ['合计']]), tmp_path, {'identity': ['员工信息']})
    assert table[1][0] == '' and table[2][0] == '合计'


def test_read_prepared_validates_identity_column_and_rejects_dropped_rules(tmp_path):
    import json
    baseline(tmp_path)
    state = tmp_path / 'state'
    path = write(tmp_path, 'b.csv', [['员工信息'], ['测试甲(E001)']])
    result = gateway.call('prepare_file', {'source_path': str(path), 'column_rules': {'identity': ['员工信息']}}, state)
    artifact = result['artifact_ids'][0]
    assert gateway.call('read_prepared', {'artifact_id': artifact}, state)['status'] == 'sanitized'
    index = state / 'private/published.json'
    manifest = json.loads(index.read_text()); manifest[artifact].pop('column_rules'); index.write_text(json.dumps(manifest))
    with pytest.raises(ValueError):
        gateway.call('read_prepared', {'artifact_id': artifact}, state)


def test_tampered_identity_cell_with_leftover_text_is_rejected_on_read(tmp_path):
    import hashlib, json
    baseline(tmp_path)
    state = tmp_path / 'state'
    result = gateway.call('prepare_file', {'source_path': str(write(tmp_path, 'b.csv', [['员工信息'], ['测试甲(E001)']])),
                                           'column_rules': {'identity': ['员工信息']}}, state)
    artifact = result['artifact_ids'][0]
    target = state / 'workspace/prepared' / artifact
    raw = target.read_text(encoding='utf-8-sig').replace('\n', '\n测试甲 ', 1).replace('\n测试甲 ', '\n测试甲 ', 1)
    target.write_text(raw, encoding='utf-8-sig')
    manifest = json.loads((state / 'private/published.json').read_text())
    manifest[artifact]['sha256'] = hashlib.sha256(target.read_bytes()).hexdigest()
    (state / 'private/published.json').write_text(json.dumps(manifest))
    with pytest.raises(ValueError):
        gateway.call('read_prepared', {'artifact_id': artifact}, state)


def test_identity_selector_conflicts_with_other_actions(tmp_path):
    with pytest.raises(ValueError) as error:
        prepare(write(tmp_path, 'b.csv', [['员工信息'], ['测试甲(E001)']]), tmp_path,
                {'identity': ['员工信息'], 'keep': ['员工信息']})
    assert error.value.args[0] == 'INVALID_COLUMN_RULES'


def test_table_with_both_separate_and_combined_columns_gets_one_set_of_tokens(tmp_path):
    table = prepare(write(tmp_path, 'b.csv', [['工号', '姓名', '员工信息'], ['E001', '测试甲', '测试甲(E001)']]), tmp_path,
                    {'identity': ['员工信息']})
    id_token, name_token, combined = table[1]
    assert combined == f'{name_token}({id_token})'


# --- "姓名（工号）" with several people in one cell -------------------------------------------

def baseline_people(tmp_path):
    table = prepare(write(tmp_path, 'a.csv', [['工号', '姓名'], ['1177', '张晨诚'], ['1178', '李测试']]), tmp_path)
    return {'1177': (table[1][0], table[1][1]), '1178': (table[2][0], table[2][1])}


def test_user_format_single_person_with_fullwidth_brackets_and_four_digit_id(tmp_path):
    ids = baseline_people(tmp_path)
    table = prepare(write(tmp_path, 'b.csv', [['负责人'], ['张晨诚（1177）']]), tmp_path, {'identity': ['负责人']})
    assert table[1][0] == f'{ids["1177"][1]}（{ids["1177"][0]}）'


@pytest.mark.parametrize('separator', ['', '、', '，', ' ', '；', '/'])
def test_several_people_in_one_cell_each_get_their_own_consistent_tokens(tmp_path, separator):
    ids = baseline_people(tmp_path)
    cell = f'张晨诚（1177）{separator}李测试（1178）{separator}张晨诚（1177）'
    table = prepare(write(tmp_path, 'b.csv', [['负责人'], [cell]]), tmp_path, {'identity': ['负责人']})
    a, b = ids['1177'], ids['1178']
    assert table[1][0] == f'{a[1]}（{a[0]}）{separator}{b[1]}（{b[0]}）{separator}{a[1]}（{a[0]}）'
    assert '张晨诚' not in table[1][0] and '1177' not in table[1][0]


def test_repeated_same_person_restores_to_the_original_text(tmp_path, isolated):
    baseline_people(tmp_path)
    cell = '张晨诚（1177）张晨诚（1177）'
    table = prepare(write(tmp_path, 'b.csv', [['负责人'], [cell]]), tmp_path, {'identity': ['负责人']})
    assert restore_report(table[1][0], load_local_mapping(isolated)) == cell


@pytest.mark.parametrize('cell', [
    '张晨诚（1177）李测试',            # second person has no id: incomplete group
    '张晨诚 李测试（1178）',            # first person has no id
    '张晨诚（1177）（1178）',           # two ids for one name
    '1177张晨诚（1178）李测试',          # mixed order: id-first then name-first
])
def test_incomplete_or_mixed_groups_are_still_rejected(tmp_path, cell):
    with pytest.raises(ValueError) as error:
        prepare(write(tmp_path, 'b.csv', [['负责人'], [cell]]), tmp_path, {'identity': ['负责人']})
    assert error.value.args[0] == 'COLUMN_IDENTITY_UNPARSEABLE'


def test_id_first_groups_are_supported_when_every_group_is_complete(tmp_path):
    ids = baseline_people(tmp_path)
    table = prepare(write(tmp_path, 'b.csv', [['负责人'], ['1177 张晨诚、1178 李测试']]), tmp_path, {'identity': ['负责人']})
    a, b = ids['1177'], ids['1178']
    assert table[1][0] == f'{a[0]} {a[1]}、{b[0]} {b[1]}'
