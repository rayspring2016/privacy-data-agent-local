"""1.4.12: two tables stacked in one sheet. Synthetic data only.

Defect: one header was chosen per sheet, so a lower table was processed under the upper table's column
names. Keeping an upper column then showed the lower table's names, with no warning.
"""
import json
import sys
from pathlib import Path

import pytest
from openpyxl import Workbook

sys.path.insert(0, str(Path(__file__).resolve().parent))
import safe_files as safe
import desktop_privacy as gateway
import excel_headers

POLICY = {'salary': 'mask'}
NAMES = ('张测甲', '王测乙')
UPPER = [['项目', '部门', '预算', '备注'], ['招聘', '研发部', 100, '无'], ['培训', '销售部', 200, '无'], []]
LOWER = [['姓名', '部门', '绩效', '月薪'], ['张测甲', '研发部', 'A', 25000], ['王测乙', '销售部', 'B', 18000]]
VAGUE = [['经办', '归口', '结论', '说明'], ['张测甲', '研发部', 'A', 25000], ['王测乙', '销售部', 'B', 18000]]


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


@pytest.fixture(autouse=True)
def no_window(monkeypatch):
    def refuse(*a):
        raise AssertionError('a stacked sheet with a clear upper header must not open a window')
    monkeypatch.setattr(excel_headers, 'choose_header_locally', refuse)
    import importlib
    monkeypatch.setattr(importlib, 'reload', lambda module: module)


def run(tmp_path, rows, **arguments):
    book = Workbook()
    for values in rows:
        book.active.append(values)
    path = tmp_path.resolve() / 'stacked.xlsx'
    book.save(path)
    state = tmp_path / 'state'
    made = gateway.call('prepare_file', {'source_path': str(path), 'policy': POLICY, **arguments}, state)
    pages = [gateway.call('read_prepared', {'artifact_id': item}, state) for item in made['artifact_ids']]
    return made, json.dumps([page['rows'] for page in pages], ensure_ascii=False)


def codes(made):
    return {item['code']: item.get('count') for item in made['warnings']}


@pytest.mark.parametrize('keep', [['项目'], [{'letter': 'A'}], [{'index': 1}]])
def test_a_kept_upper_column_never_shows_names_from_the_lower_table(tmp_path, keep):
    made, shown = run(tmp_path, UPPER + LOWER, column_rules={'keep': keep, 'others': 'auto'})
    assert not any(name in shown for name in NAMES) and '招聘' in shown
    assert codes(made)['LOWER_TABLE_FOUND'] == 1 and len(made['artifact_ids']) == 2


def test_an_unclear_lower_table_is_hidden_and_reported(tmp_path):
    made, shown = run(tmp_path, UPPER + VAGUE, column_rules={'keep': ['项目', {'letter': 'D'}], 'others': 'auto'})
    assert not any(value in shown for value in (*NAMES, '25000', '经办')) and '招聘' in shown
    assert codes(made)['LOWER_TABLE_HIDDEN'] == 1


def test_a_footer_after_a_blank_line_is_not_read_under_the_upper_columns(tmp_path):
    footer = [['经办', '张测甲'], ['复核', '王测乙']]
    made, shown = run(tmp_path, UPPER + footer, column_rules={'keep': ['项目', '部门'], 'others': 'auto'})
    assert not any(name in shown for name in NAMES)


def test_blank_lines_inside_one_list_do_not_split_it(tmp_path):
    rows = [['姓名', '部门', '岗位'], ['测试甲', '研发部', '工程师'], ['测试乙', '研发部', '工程师'], [],
            ['测试丙', '研发部', '工程师'], ['测试丁', '研发部', '工程师']]
    made, shown = run(tmp_path, rows)
    assert len(made['artifact_ids']) == 1 and not codes(made)
    assert made['data_rows'] == 4


def test_a_title_block_above_the_header_is_not_a_table(tmp_path):
    rows = [['合成薪酬汇总'], ['编制口径说明'], [], ['姓名', '部门', '绩效'], ['测试甲', '研发部', 'A']]
    made, _ = run(tmp_path, rows)
    assert len(made['artifact_ids']) == 1 and made['data_rows'] == 1


def test_repeated_names_in_the_upper_table_are_hidden_not_fatal(tmp_path):
    upper = [['项目', '部门', '预算', '预算'], ['招聘', '研发部', 12345, 54321], ['培训', '销售部', 23456, 65432], []]
    made, shown = run(tmp_path, upper + LOWER, column_rules={'keep': ['项目'], 'others': 'auto'})
    assert '招聘' in shown and not any(value in shown for value in ('12345', '54321', *NAMES))
    assert len(made['artifact_ids']) == 2


def test_keeping_the_other_columns_never_opens_an_unclear_lower_table(tmp_path):
    made, shown = run(tmp_path, UPPER + VAGUE, column_rules={'mask': ['部门'], 'others': 'keep'})
    assert not any(value in shown for value in (*NAMES, '25000', '经办')) and '招聘' in shown
    assert codes(made)['LOWER_TABLE_HIDDEN'] == 1


def test_a_lower_header_with_years_is_still_a_second_table(tmp_path):
    lower = [['姓名', '部门', 2025, 2026], ['张测甲', '研发部', 'A', 'B'], ['王测乙', '销售部', 'B', 'A']]
    made, shown = run(tmp_path, UPPER + lower, column_rules={'keep': ['项目'], 'others': 'auto'})
    assert not any(name in shown for name in NAMES) and len(made['artifact_ids']) == 2

