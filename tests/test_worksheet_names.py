from io import BytesIO
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pytest
from openpyxl import Workbook, load_workbook
from openpyxl.chart import BarChart, Reference
from openpyxl.utils.cell import quote_sheetname
from openpyxl.workbook.defined_name import DefinedName
from openpyxl.worksheet.datavalidation import DataValidation

from privacy_data_agent.restorer import restore_bytes
from privacy_data_agent.web_helpers import anonymize_upload
from privacy_data_agent.workbook_anonymizer import anonymize_xlsx_bytes
from test_lookup_identifiers import with_cache


def source_book(title):
    book = Workbook()
    summary = book.active
    summary.title = 'Summary'
    sheet = book.create_sheet(title)
    sheet.append(['姓名', '工号', '部门', '客户名称', '回款金额'])
    sheet.append(['张三', '000123', '销售部', '示例科技有限公司', 123.45])
    summary.append(['核对金额', '链接'])
    summary.append([f'={quote_sheetname(title)}!E2', '查看明细'])
    summary['B2'].hyperlink = '#' + quote_sheetname(title) + '!A1'
    book.defined_names.add(DefinedName('SalesAmount', attr_text=quote_sheetname(title) + '!$E$2'))
    sheet.print_area = 'A1:E2'
    validation = DataValidation(type='list', formula1=quote_sheetname(title) + '!$C$2')
    summary.add_data_validation(validation)
    validation.add('C2')
    chart = BarChart()
    chart.add_data(Reference(sheet, min_col=5, min_row=1, max_row=2), titles_from_data=True)
    summary.add_chart(chart, 'G2')
    return book


@pytest.mark.parametrize('title', ['张三', '销售部明细', '示例科技有限公司', "张三's 明细", '张三' + '明细' * 14])
@pytest.mark.parametrize('preserve', [False, True])
def test_sensitive_sheet_names_are_masked_and_references_round_trip(title, preserve):
    book = source_book(title)
    data = with_cache(book, {'xl/worksheets/sheet1.xml': {'A2': 123.45}})
    result = anonymize_xlsx_bytes(data, preserve_calculations=preserve, anonymize_salary=False)
    masked = load_workbook(BytesIO(result.workbook_bytes))
    renamed = masked.sheetnames[1]
    assert renamed.startswith('PDA_') and len(renamed) <= 31
    reference = quote_sheetname(renamed)
    assert masked['Summary']['A2'].value == f'={reference}!E2'
    assert masked['Summary']['B2'].hyperlink.target == '#' + reference + '!A1'
    assert masked.defined_names['SalesAmount'].attr_text == reference + '!$E$2'
    assert str(masked[renamed].print_area) == reference + '!$A$1:$E$2'
    assert masked['Summary'].data_validations.dataValidation[0].formula1 == reference + '!$C$2'
    assert masked['Summary']._charts[0].series[0].val.numRef.f == reference + '!$E$2'
    with ZipFile(BytesIO(result.workbook_bytes)) as archive:
        xml = '\n'.join(''.join(ET.fromstring(archive.read(name)).itertext()) for name in archive.namelist() if name.endswith('.xml'))
        assert '张三' not in xml and '示例科技有限公司' not in xml
    if preserve:
        assert load_workbook(BytesIO(result.workbook_bytes), data_only=True)['Summary']['A2'].value == 123.45
    restored = load_workbook(BytesIO(restore_bytes(result.workbook_bytes, 'report.xlsx', result.mapping)))
    assert restored.sheetnames == ['Summary', title]
    original = quote_sheetname(title)
    assert restored['Summary']['A2'].value == f'={original}!E2'
    assert restored['Summary']['B2'].hyperlink.target == '#' + original + '!A1'
    assert restored.defined_names['SalesAmount'].attr_text == original + '!$E$2'
    assert restored['Summary']._charts[0].series[0].val.numRef.f == original + '!$E$2'


def test_automatic_sheet_names_remain_distinct_and_preserve_hidden_state():
    book = source_book('张三明细')
    other = book.copy_worksheet(book.worksheets[1])
    other.title = '张三汇总'
    other.sheet_state = 'hidden'
    data = with_cache(book, {'xl/worksheets/sheet1.xml': {'A2': 123.45}})
    result = anonymize_xlsx_bytes(data)
    masked = load_workbook(BytesIO(result.workbook_bytes))
    assert len(set(masked.sheetnames)) == 3
    assert all(title.startswith('PDA_') for title in masked.sheetnames[1:])
    assert masked.worksheets[2].sheet_state == 'hidden'


@pytest.mark.parametrize('preserve', [False, True])
def test_sheet_reference_literals_and_three_dimensional_references(preserve):
    book = source_book('张三')
    second = book.copy_worksheet(book.worksheets[1])
    second.title = '张三副本'
    summary = book['Summary']
    summary['C2'] = '=SUM(张三:张三副本!E2)'
    summary['D2'] = '=INDIRECT("\'张三\'!E2")'
    data = with_cache(book, {'xl/worksheets/sheet1.xml': {'A2': 123.45, 'C2': 246.9, 'D2': 123.45}})
    result = anonymize_xlsx_bytes(data, preserve_calculations=preserve)
    masked = load_workbook(BytesIO(result.workbook_bytes))
    first, second = masked.sheetnames[1:]
    assert summary['C2'].data_type == 'f'
    assert masked['Summary']['C2'].value == f'=SUM(\'{first}:{second}\'!E2)'
    assert masked['Summary']['D2'].value == f'=INDIRECT("\'{first}\'!E2")'


def test_disabled_department_masking_keeps_department_sheet_title():
    book = Workbook()
    book.active.title = '销售部'
    book.active.append(['部门', '回款金额'])
    book.active.append(['销售部', 100])
    stream = BytesIO()
    book.save(stream)
    result = anonymize_xlsx_bytes(stream.getvalue(), anonymize_department=False, anonymize_salary=False)
    assert load_workbook(BytesIO(result.workbook_bytes)).sheetnames == ['销售部']


def test_upload_no_longer_stops_at_sensitive_sheet_name(tmp_path, monkeypatch):
    from privacy_data_agent import identity_store
    monkeypatch.setattr(identity_store, 'identity_mapping_path', lambda: tmp_path / 'identities.json')
    data = with_cache(source_book('张三'), {'xl/worksheets/sheet1.xml': {'A2': 123.45}})
    result = anonymize_upload('report.xlsx', data, consistent_ids=True)
    assert load_workbook(BytesIO(result['anonymized_xlsx'])).sheetnames[1].startswith('PDA_')


def test_web_completes_sensitive_sheet_name_processing(tmp_path, monkeypatch):
    from pathlib import Path
    from streamlit.testing.v1 import AppTest
    from privacy_data_agent import identity_store

    monkeypatch.setattr(identity_store, 'identity_mapping_path', lambda: tmp_path / 'identities.json')
    app = AppTest.from_file(str(Path(__file__).parents[1] / 'src/privacy_data_agent/web_app.py')).run()
    file = BytesIO(with_cache(source_book('张三'), {'xl/worksheets/sheet1.xml': {'A2': 123.45}}))
    file.name = 'report.xlsx'
    app.session_state['anonymize_files'] = [file]
    app.session_state['processing'] = True
    app.run()
    assert not app.exception and not app.error
    output = load_workbook(BytesIO(app.session_state.anonymize_result['anonymized_xlsx']))
    assert output.sheetnames[1].startswith('PDA_')


def test_rename_does_not_modify_external_workbook_references():
    from privacy_data_agent.workbook_names import rename_formula

    formula = "=SUM('张三'!A1,'[external.xlsx]张三'!A1)"
    assert rename_formula(formula, {'张三': 'PDA_SHEET'}) == "=SUM('PDA_SHEET'!A1,'[external.xlsx]张三'!A1)"


def test_internal_sheet_reference_is_case_insensitive():
    from privacy_data_agent.workbook_names import rename_formula

    assert rename_formula('=staff!A1', {'Staff': 'PDA_SHEET'}) == "='PDA_SHEET'!A1"


def test_sheet_label_does_not_require_resolving_which_homonym_it_means():
    book = Workbook()
    book.active.title = '张三的明细'
    book.active.append(['姓名', '工号'])
    book.active.append(['张三', '000123'])
    book.active.append(['张三', '000124'])
    stream = BytesIO()
    book.save(stream)
    result = anonymize_xlsx_bytes(stream.getvalue(), require_unique_people=True)
    output = load_workbook(BytesIO(result.workbook_bytes))
    assert output.active.title.startswith('PDA_')
    assert output.active['A2'].value != output.active['A3'].value
