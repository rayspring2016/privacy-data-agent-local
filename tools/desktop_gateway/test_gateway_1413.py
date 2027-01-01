"""1.4.13: figures are usable by default; who they belong to is still hidden. Synthetic data only."""
import json
import sys
from pathlib import Path

import pytest
from openpyxl import Workbook

sys.path.insert(0, str(Path(__file__).resolve().parent))
import safe_files as safe
import desktop_privacy as gateway

HEADER = ['姓名', '部门', '绩效系数', '评定', '归口', '经办', '结论说明', '编号', '联系方式', '转正日期', '出生日期']
ROWS = [['张测甲', '研发部', 1.25, 'A', '研发部', '张测甲', '合成长句：表现稳定', 90001, '13800000001', '2026-03-01', '1990-01-02'],
        ['王测乙', '销售部', 0.8, 'B', '销售部', '王测乙', '合成长句：需要跟进', 90002, 13800000002, '2026-04-01', '1992-05-06']]
PRIVATE = ('张测甲', '王测乙', '研发部', '销售部', '合成长句', '90001', '13800000001', '13800000002', '1990-01-02')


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


def run(tmp_path, header, rows, **arguments):
    book = Workbook()
    for values in [header, *rows]:
        book.active.append(values)
    path = tmp_path.resolve() / 'figures.xlsx'
    book.save(path)
    state = tmp_path / 'state'
    made = gateway.call('prepare_file', {'source_path': str(path), **arguments}, state)
    page = gateway.call('read_prepared', {'artifact_id': made['artifact_ids'][0]}, state)
    return made, page, json.dumps(page['rows'], ensure_ascii=False)


def labels(page):
    return [column['label'] for column in page['columns']]


@pytest.mark.parametrize('policy', [{'salary': 'keep'}, {'business_context': 'mask'}])
def test_figures_dates_and_choices_are_kept_and_identities_are_not(tmp_path, policy):
    _, page, shown = run(tmp_path, HEADER, ROWS, policy=policy)
    for value in ('1.25', '0.8', '"A"', '2026-03-01'):
        assert value in shown, value
    assert not any(value in shown for value in PRIVATE)
    assert {'绩效系数', '评定', '转正日期'} <= set(labels(page))
    assert not {'编号', '联系方式', '出生日期'} & set(labels(page))


def test_asking_for_salary_to_be_masked_restores_the_strict_behaviour(tmp_path):
    made, page, shown = run(tmp_path, HEADER, ROWS, policy={'salary': 'mask'})
    assert '1.25' not in shown and '绩效系数' not in labels(page)
    assert made['applied_policy']['salary_labels'] == 'mask'


def test_column_names_that_are_people_or_departments_are_not_shown(tmp_path):
    header = ['姓名', '研发部人数', '张伟', '销售部', '指标值']
    _, page, shown = run(tmp_path, header, [['张测甲', 12, 3, 8, 95]], policy={'salary': 'keep'})
    assert '95' in shown and '指标值' in labels(page)
    assert not {'研发部人数', '张伟', '销售部'} & set(labels(page))


def test_a_name_or_id_inside_a_numeric_column_stays_hidden(tmp_path):
    rows = [['张测甲', 100], ['王测乙', '张测甲'], ['李测丙', '11010519491231002X'], ['赵测丁', 110105194912310021], ['合计', 250]]
    _, _, shown = run(tmp_path, ['姓名', '得分'], rows, policy={'salary': 'keep'})
    assert '100' in shown and '250' in shown
    assert not any(value in shown for value in ('张测甲', '1101051949'))


def test_a_total_row_does_not_turn_a_number_column_into_labels(tmp_path, monkeypatch):
    import excel_headers                                     # this shape asks for the header row
    monkeypatch.setattr(excel_headers, 'choose_header_locally', lambda sheet, candidates: 0)
    _, _, shown = run(tmp_path, ['项目归属', '发生值'], [['基本工资', 100], ['绩效工资', 200], ['合计', '合计']],
                      policy={'salary': 'keep'})
    assert '100' in shown and '200' in shown


def test_department_setting_keeps_department_fields_only(tmp_path):
    header = ['姓名', '一级部门', '部门', '组别', '团队成员', '部门经理', '得分']
    rows = [['张测甲', '合成产品中心', '合成研发部', '一组', '王测乙', '李测丙', 90],
            ['王测乙', '合成营销中心', '张测甲团队', '二组', '张测甲', '赵测丁', 85]]
    _, page, shown = run(tmp_path, header, rows, policy={'department': 'keep'})
    for value in ('合成产品中心', '合成研发部', '合成营销中心', '一组', '二组', '90'):
        assert value in shown, value
    assert not any(value in shown for value in ('张测甲', '王测乙', '李测丙', '赵测丁'))
    assert {'一级部门', '部门', '组别'} <= set(labels(page))


def test_departments_stay_masked_without_the_setting(tmp_path):
    _, _, shown = run(tmp_path, ['姓名', '一级部门', '部门'], [['张测甲', '合成产品中心', '合成研发部']], policy={'salary': 'keep'})
    assert '合成' not in shown


def test_department_setting_works_with_keeping_other_columns(tmp_path):
    _, _, shown = run(tmp_path, ['姓名', '部门', '说明'], [['张测甲', '合成研发部', '正常']], policy={'department': 'keep'},
                      column_rules={'mask': ['姓名'], 'others': 'keep'})
    assert '合成研发部' in shown and '张测甲' not in shown

