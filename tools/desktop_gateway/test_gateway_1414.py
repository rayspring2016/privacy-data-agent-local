"""1.4.14: item names in the first column no longer compete with the header. Synthetic data only."""
import sys
from pathlib import Path

import pytest
from openpyxl import Workbook

sys.path.insert(0, str(Path(__file__).resolve().parent))
import safe_files as safe
import excel_headers


def known(header):
    return (safe.detect_column_entity_type(header) or safe.detect_optional_column_entity_type(header)
            or safe.financial_label(header) or safe.payroll_kind(header) or safe.business_number_label(header))


def read(monkeypatch, rows):
    """Return (headers of each table, rows offered in a window); the window is always cancelled."""
    asked = []
    monkeypatch.setattr(excel_headers, 'choose_header_locally',
                        lambda sheet, candidates: asked.append([n for n, _ in candidates]))
    book = Workbook()
    for values in rows:
        book.active.append(values)
    try:
        return [headers for headers, _, _ in excel_headers.workbook_tables(book, known)], asked
    except ValueError:
        return None, asked


@pytest.mark.parametrize('rows', [
    [['项目归属', '发生值'], ['基本工资', 100], ['绩效工资', 200], ['合计', '合计']],
    [['项目归属', '发生值'], ['基本工资', 100], ['绩效工资', 200], ['合计', 300]],
    [['费用类别', '1月', '2月'], ['基本工资', 100, 110], ['社保', 30, 30], ['合计', 130, 140]],
    [['员工薪酬汇总'], ['费用类别', '金额'], ['基本工资', 100], ['绩效工资', 200]],
])
def test_item_names_do_not_compete_with_the_header(monkeypatch, rows):
    tables, asked = read(monkeypatch, rows)
    assert not asked and tables == [list(rows[1] if len(rows[0]) == 1 else rows[0])]


@pytest.mark.parametrize('rows', [
    # two header levels: nothing proves the upper one names the columns
    [['甲组', '乙组'], ['费用类别', '金额'], ['基本工资', 100]],
    # column names that are years are figures
    [['费用类别', 2025], ['基本工资', 100]],
    # a summary block above the real header
    [['应到', '实到'], [10, 9], ['姓名', '部门'], ['张测甲', '研发部']],
])
def test_a_doubtful_first_row_still_asks(monkeypatch, rows):
    _, asked = read(monkeypatch, rows)
    assert asked


def test_a_sheet_of_figures_without_a_header_still_asks(monkeypatch):
    _, asked = read(monkeypatch, [['张测甲', 100], ['王测乙', 200]])
    assert asked


@pytest.mark.parametrize('under', [['姓名', '工号', 2025, 2026], ['姓名', '工号', 1, 2], ['甲列', '乙列', 2025, 2026]])
def test_a_group_title_over_numbered_column_names_is_not_taken_silently(monkeypatch, under):
    tables, asked = read(monkeypatch, [['部门', '基本信息', '历年数据', None], under, ['张测甲', 'A1', 10, 20]])
    assert asked and tables is None


def test_a_mostly_text_list_with_a_row_number_still_asks_when_names_compete(monkeypatch):
    _, asked = read(monkeypatch, [['编码甲', '编码乙', '编码丙'], [1, '所属部门甲', '招聘团队'], [2, '所属部门乙', '运营团队']])
    assert asked

