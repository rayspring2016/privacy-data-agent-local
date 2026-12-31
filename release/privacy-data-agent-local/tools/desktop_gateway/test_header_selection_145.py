"""Gateway 1.4.5: header rows in free-text sheets, manual selection and input errors. Synthetic data only.

Defect: every one of the first 50 rows competed for the header, and a long data cell that merely mentioned a
field word counted as a field name. Data rows tied with the real header (AMBIGUOUS_INPUT_HEADERS), or one of
them outscored it and was used silently: rows above were dropped and its cell text came back as column labels.
"""
import csv
import json
import os
import sys
from pathlib import Path

import pytest
from openpyxl import Workbook

sys.path.insert(0, str(Path(__file__).resolve().parent))
import safe_files as safe
import desktop_privacy as gateway
import excel_headers

POLICY = {'salary': 'mask'}
HEADER = ['序号', '提交人', '本周工作', '下周计划']
LONG = ['合成长句：本周继续核对所属部门信息并整理归档材料', '合成长句：下周和各业务同事沟通后同步给招聘团队']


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


@pytest.fixture
def dialog(monkeypatch):
    """Stand in for the native window: records the offered row numbers and answers with `answer`."""
    import subprocess

    class Dialog:
        answer = 0          # 0 = cancel, n = the n-th offered row
        scripts = []

    def run(command, **kwargs):
        Dialog.scripts.append(kwargs.get('input', ''))
        return subprocess.CompletedProcess(command, 0, f'{Dialog.answer}\n', '')

    Dialog.scripts = []
    monkeypatch.setattr(subprocess, 'run', run)
    return Dialog


def row(i, work='合成内容甲', plan='合成内容乙'):
    return [i, f'测试员{i}', work, plan]


def xlsx(tmp_path, rows, *others, name='synthetic.xlsx', title='提交表'):
    book = Workbook()
    book.active.title = title
    for values in rows:
        book.active.append(values)
    for other_title, other_rows in others:
        sheet = book.create_sheet(other_title, 0)
        for values in other_rows:
            sheet.append(values)
    path = tmp_path.resolve() / name
    book.save(path)
    return path


def prepare(tmp_path, source, **arguments):
    state = tmp_path.resolve() / 'state'
    result = gateway.call('prepare_file', {'source_path': str(source), 'policy': POLICY, **arguments}, state)
    pages = [gateway.call('read_prepared', {'artifact_id': name}, state) for name in result['artifact_ids']]
    return result, pages


def refuse(tmp_path, source, **arguments):
    with pytest.raises(Exception) as error:
        prepare(tmp_path, source, **arguments)
    assert not list((tmp_path.resolve() / 'state/workspace/prepared').glob('*.csv'))
    return gateway.error_code(error.value, 'prepare_file'), getattr(error.value, 'header_diagnostics', None)


TIED = [HEADER, row(1, *LONG), row(2, *LONG), row(3)]


def test_long_text_rows_do_not_compete_with_the_header(tmp_path, dialog):
    result, _ = prepare(tmp_path, xlsx(tmp_path, TIED))
    assert result['data_rows'] == 3 and not dialog.scripts


def test_xlsx_and_csv_agree(tmp_path, dialog):
    source = tmp_path.resolve() / 'synthetic.csv'
    with source.open('w', encoding='utf-8-sig', newline='') as stream:
        csv.writer(stream).writerows(TIED)
    assert prepare(tmp_path, source)[0]['data_rows'] == prepare(tmp_path, xlsx(tmp_path, TIED))[0]['data_rows']


# Short cells that mention two field words make this data row outscore the real header.
OUTSCORED = [HEADER, row(1), row(2, '所属部门甲', '招聘团队'), row(3)]
KEEP = {'mask': ['提交人'], 'keep': [{'letter': 'C'}, {'letter': 'D'}], 'others': 'keep'}


def test_outscoring_data_row_is_never_used_silently(tmp_path, dialog):
    code, found = refuse(tmp_path, xlsx(tmp_path, OUTSCORED), column_rules=KEEP)
    assert code == 'AMBIGUOUS_INPUT_HEADERS'
    assert found['reason'] == 'BEST_MATCH_BELOW_FIRST_WIDE_ROW'
    assert [item['row'] for item in found['rows']] == [1, 3]


def test_confirmed_first_row_keeps_every_record(tmp_path, dialog):
    dialog.answer = 1
    result, pages = prepare(tmp_path, xlsx(tmp_path, OUTSCORED), column_rules=KEEP)
    assert result['data_rows'] == 3
    assert [column['label'] for column in pages[0]['columns']][2:] == ['本周工作', '下周计划']


def test_manual_header_row_needs_no_window(tmp_path, dialog):
    result, _ = prepare(tmp_path, xlsx(tmp_path, OUTSCORED), tables=[{'header_row': 1}])
    assert result['data_rows'] == 3 and not dialog.scripts


def test_manual_data_row_must_be_confirmed_locally(tmp_path, dialog):
    code, found = refuse(tmp_path, xlsx(tmp_path, OUTSCORED), tables=[{'header_row': 3}], column_rules=KEEP)
    assert code == 'HEADER_ROW_UNCONFIRMED' and found['rows'][0]['row'] == 3
    assert len(dialog.scripts) == 1


def test_manual_title_row_must_be_confirmed_locally(tmp_path, dialog):
    source = xlsx(tmp_path, [['合成周报'], HEADER, row(1)])
    assert refuse(tmp_path, source, tables=[{'header_row': 1}])[0] == 'HEADER_ROW_UNCONFIRMED'


@pytest.mark.parametrize('lead', [[['合成周报']], [['合成周报'], ['填表日期', '合成日期']]])
def test_titles_and_short_notes_above_the_header(tmp_path, dialog, lead):
    result, _ = prepare(tmp_path, xlsx(tmp_path, [*lead, HEADER, row(1), row(2)]))
    assert result['data_rows'] == 2 and not dialog.scripts


def test_wide_note_row_above_the_header_asks(tmp_path, dialog):
    rows = [['所属部门', '合成甲', '制表', '合成乙'], HEADER, row(1)]
    code, found = refuse(tmp_path, xlsx(tmp_path, rows))
    assert code == 'AMBIGUOUS_INPUT_HEADERS'
    assert [item['row'] for item in found['rows']] == [1, 2]
    dialog.answer = 2
    assert prepare(tmp_path, xlsx(tmp_path, rows))[0]['data_rows'] == 1


def test_data_row_cannot_pass_as_header_when_many_columns_are_unlabeled(tmp_path, dialog):
    rows = [['序号', '提交人', '本周工作', None, None],
            [1, '测试员1', '所属部门甲', '招聘团队', '合成']]
    assert refuse(tmp_path, xlsx(tmp_path, rows))[0] == 'AMBIGUOUS_INPUT_HEADERS'


INSTRUCTIONS = ('填写说明', [['请按时填写本表。'], ['合成说明：提交人一栏写自己。']])


def test_only_listed_sheets_are_processed_and_the_rest_reported(tmp_path, dialog):
    source = xlsx(tmp_path, TIED, INSTRUCTIONS)
    for sheet in ('提交表', 2):
        result, pages = prepare(tmp_path, source, tables=[{'sheet': sheet, 'header_row': 1}])
        assert len(pages) == 1 and result['data_rows'] == 3
        assert {'code': 'XLSX_SHEETS_NOT_SELECTED', 'count': 1} in result['warnings']
    assert not dialog.scripts


def test_unrecognised_sheet_is_named_by_position(tmp_path, dialog):
    code, found = refuse(tmp_path, xlsx(tmp_path, TIED, INSTRUCTIONS))
    assert code == 'EXCEL_HEADER_NOT_FOUND'
    assert found['sheet'] == 1 and found['reason'] == 'NO_RECOGNIZED_HEADER'


@pytest.mark.parametrize('tables, code', [
    ([], 'INVALID_TABLE_SELECTION'), ([{}], 'INVALID_TABLE_SELECTION'), ('提交表', 'INVALID_TABLE_SELECTION'),
    ([{'header_row': 0}], 'INVALID_TABLE_SELECTION'), ([{'header_row': True}], 'INVALID_TABLE_SELECTION'),
    ([{'sheet': ''}], 'INVALID_TABLE_SELECTION'), ([{'row': 1}], 'INVALID_TABLE_SELECTION'),
    ([{'header_row': 1}], 'INVALID_TABLE_SELECTION'),          # two visible sheets: which one?
    ([{'sheet': 2}, {'sheet': '提交表'}], 'INVALID_TABLE_SELECTION'),
    ([{'sheet': '不存在'}], 'SHEET_NOT_FOUND'), ([{'sheet': 9}], 'SHEET_NOT_FOUND'),
    ([{'sheet': 2, 'header_row': 99}], 'HEADER_ROW_NOT_FOUND'),
])
def test_bad_table_selections(tmp_path, dialog, tables, code):
    assert refuse(tmp_path, xlsx(tmp_path, TIED, INSTRUCTIONS), tables=tables)[0] == code


def test_tables_is_for_workbooks_only(tmp_path):
    source = tmp_path.resolve() / 'synthetic.csv'
    source.write_text('提交人\n测试员1\n', encoding='utf-8')
    assert refuse(tmp_path, source, tables=[{'header_row': 1}])[0] == 'INVALID_TABLE_SELECTION'


def test_reply_carries_structure_but_no_cell_text_or_titles(tmp_path, dialog, monkeypatch):
    source = xlsx(tmp_path, OUTSCORED, title='机密表名')
    real = gateway.call
    monkeypatch.setattr(gateway, 'call', lambda name, arguments: real(name, arguments, tmp_path.resolve() / 'state'))
    reply = gateway.rpc({'id': 1, 'method': 'tools/call', 'params': {
        'name': 'prepare_file', 'arguments': {'source_path': str(source), 'column_rules': KEEP}}})
    text = reply['result']['content'][0]['text']
    assert 'BEST_MATCH_BELOW_FIRST_WIDE_ROW' in text and '"row": 3' in text and 'tables=' in text
    for secret in ('机密表名', '测试员', '所属部门甲', '招聘团队', '本周工作', str(source)):
        assert secret not in text


def test_duplicate_labels_report_row_and_columns(tmp_path, dialog):
    code, found = refuse(tmp_path, xlsx(tmp_path, [['提交人', '备注', '备注'], ['测试员1', '甲', '乙']]))
    assert code == 'DUPLICATE_INPUT_HEADERS'
    assert found['columns'] == ['B', 'C'] and found['rows'][0]['row'] == 1


def test_missing_linked_and_unsupported_inputs_differ(tmp_path):
    root = tmp_path.resolve()
    real = root / 'real.csv'
    real.write_text('提交人\n测试员1\n', encoding='utf-8')
    os.symlink(real, root / 'link.csv')
    os.symlink(root / 'gone.csv', root / 'broken.csv')
    (root / 'old.xls').write_bytes(b'synthetic')
    (root / 'folder.xlsx').mkdir()
    for name, code in (('absent.csv', 'INPUT_NOT_FOUND'), ('real.csv/x.csv', 'INPUT_NOT_FOUND'),
                       ('link.csv', 'LINKED_INPUT'), ('broken.csv', 'LINKED_INPUT'),
                       ('old.xls', 'UNSUPPORTED_INPUT_FORMAT'), ('folder.xlsx', 'UNSUPPORTED_INPUT_FORMAT')):
        assert refuse(tmp_path, root / name)[0] == code, name


def test_window_offers_the_first_wide_row_when_others_tie(tmp_path, dialog):
    rows = [['序号', '提交人', '备注甲', '备注乙'], row(1, '所属部门甲', '招聘团队'), row(2, '所属部门乙', '运营团队')]
    code, found = refuse(tmp_path, xlsx(tmp_path, rows))
    assert code == 'AMBIGUOUS_INPUT_HEADERS'
    assert [item['row'] for item in found['rows']] == [1, 2, 3]


def test_wrapped_headers_are_still_field_names(tmp_path, dialog):
    rows = [['序号', '提交\n人', '所属\r\n部门'], [1, '测试员1', '合成内容']]
    assert prepare(tmp_path, xlsx(tmp_path, rows))[0]['data_rows'] == 1
    assert not dialog.scripts


def test_long_and_sentence_cells_are_not_field_names():
    assert excel_headers.label_cell('实发工资\n（元）')
    assert not excel_headers.label_cell(LONG[0] * 2)
    assert not excel_headers.label_cell('跟进所属部门。')
