from io import BytesIO
from zipfile import ZipFile

from openpyxl import Workbook, load_workbook
from openpyxl.worksheet.formula import ArrayFormula, DataTableFormula
import pytest

from privacy_data_agent import identity_store
from privacy_data_agent.restorer import restore_bytes
from privacy_data_agent.web_helpers import anonymize_upload, anonymize_batch
from privacy_data_agent.workbook_anonymizer import anonymize_xlsx_bytes
from test_formula_recalculation_regression import recalculate
from test_lookup_identifiers import with_cache


def special_book(kind='array', cached=True):
    book = Workbook()
    book.active.title = '张三'
    book.active.append(['工号', '姓名', '工资', '系数'])
    book.active.append(['E001', '张三', 10000, 0.1])
    book.active.append(['E002', '李四', 12000, 0.2])
    for index in range(3):
        book.create_sheet(f'Extra{index}')
    sheet = book.create_sheet('Report')
    sheet['P2'] = '基数'
    sheet['Q2'] = '姓名' if kind == 'array_text' else '金额'
    sheet['P3'] = 100
    sheet['P4'] = 200
    sheet['Q4'] = 2400
    if kind == 'table':
        sheet['Q3'] = DataTableFormula(ref='Q3:Q4', r1='P3', ca=True)
    else:
        formula = '=IF(\'张三\'!B2="张三","张三","")' if kind == 'array_text' else "='张三'!C2:C3*'张三'!D2:D3"
        sheet['Q3'] = ArrayFormula(ref='Q3' if kind == 'array_text' else 'Q3:Q4', text=formula)
    return with_cache(book, {'xl/worksheets/sheet5.xml': {'Q3': '张三' if kind == 'array_text' else 1000}} if cached else {})


@pytest.mark.parametrize('kind,formula_type', [('array', ArrayFormula), ('table', DataTableFormula)])
def test_fifth_sheet_q3_preserves_special_formula_and_saved_result(kind, formula_type):
    data = special_book(kind)
    original = load_workbook(BytesIO(data))['Report']['Q3'].value
    result = anonymize_xlsx_bytes(data, preserve_calculations=True)
    book = load_workbook(BytesIO(result.workbook_bytes))
    formula = book['Report']['Q3'].value
    assert isinstance(formula, formula_type)
    assert dict(formula) == dict(original)
    assert result.formula_count == 1
    assert [load_workbook(BytesIO(result.workbook_bytes), data_only=True)['Report'][address].value
            for address in ('Q3', 'Q4')] == [1000, 2400]
    if kind == 'array':
        assert formula.text == f"='{book.sheetnames[0]}'!C2:C3*'{book.sheetnames[0]}'!D2:D3"


@pytest.mark.parametrize('kind', ['array', 'table', 'array_text'])
@pytest.mark.parametrize('preserve', [False, True])
def test_special_formula_round_trip_restores_text_attributes_and_cache(kind, preserve):
    data = special_book(kind)
    result = anonymize_xlsx_bytes(data, preserve_calculations=preserve)
    restored = restore_bytes(result.workbook_bytes, 'report.xlsx', result.mapping)
    formula = load_workbook(BytesIO(restored))['Report']['Q3'].value
    original = load_workbook(BytesIO(data))['Report']['Q3'].value
    assert type(formula) is type(original)
    assert dict(formula) == dict(original)
    assert getattr(formula, 'text', None) == getattr(original, 'text', None)
    if preserve:
        assert load_workbook(BytesIO(restored), data_only=True)['Report']['Q3'].value == ('张三' if kind == 'array_text' else 1000)


@pytest.mark.parametrize('preserve', [False, True])
def test_array_formula_text_conditions_are_masked_without_losing_array_type(preserve):
    result = anonymize_xlsx_bytes(special_book('array_text'), preserve_calculations=preserve)
    book = load_workbook(BytesIO(result.workbook_bytes))
    formula = book['Report']['Q3'].value
    assert isinstance(formula, ArrayFormula) and formula.ref == 'Q3'
    assert 'PDA_' in formula.text and '张三' not in formula.text
    with ZipFile(BytesIO(result.workbook_bytes)) as archive:
        assert all('张三' not in archive.read(name).decode('utf-8') for name in archive.namelist() if name.endswith('.xml'))
    if preserve:
        assert load_workbook(BytesIO(result.workbook_bytes), data_only=True)['Report']['Q3'].value.startswith('PDA_')


@pytest.mark.parametrize('kind', ['array', 'table'])
def test_missing_special_formula_cache_reports_the_original_coordinate(kind):
    with pytest.raises(ValueError, match='第 5 张工作表 Q3.*缺少已保存的计算结果'):
        anonymize_xlsx_bytes(special_book(kind, cached=False), preserve_calculations=True)


@pytest.mark.parametrize('count', [1, 2])
def test_web_upload_routes_accept_special_formulas(tmp_path, monkeypatch, count):
    monkeypatch.setattr(identity_store, 'identity_mapping_path', lambda: tmp_path / 'mapping.json')
    files = [(f'report{index}.xlsx', special_book()) for index in range(count)]
    if count == 1:
        result = anonymize_upload(*files[0], preserve_calculations=True)
        outputs = [result['anonymized_xlsx']]
    else:
        result = anonymize_batch(files, preserve_calculations=True)
        assert result['files_processed'] == 2
        outputs = [item['anonymized_bytes'] for item in result['results']]
    for output in outputs:
        assert isinstance(load_workbook(BytesIO(output))['Report']['Q3'].value, ArrayFormula)
        assert load_workbook(BytesIO(output), data_only=True)['Report']['Q3'].value == 1000


@pytest.mark.parametrize('lookup', [False, True])
def test_native_array_formula_recalculates_after_sheet_renaming(recalculate, lookup):
    data = special_book()
    if lookup:
        book = load_workbook(BytesIO(data))
        sheet = book['Report']
        sheet['J1'] = '工号'
        sheet['N1'] = '项目'
        sheet['P1'] = '基数'
        sheet['Q1'] = '金额'
        sheet['P2'] = None
        sheet['Q2'] = None
        sheet['J3'] = 'E001'
        sheet['N3'] = '工资'
        sheet['Q3'] = ArrayFormula(ref='Q3', text='=INDEX(\'张三\'!$A$1:$D$3,MATCH($J3,\'张三\'!$A$1:$A$3,0),MATCH($N3,\'张三\'!$A$1:$D$1,0))*0.1')
        data = with_cache(book, {'xl/worksheets/sheet5.xml': {'Q3': 1000}})
    original = recalculate(data, 'original')
    assert load_workbook(BytesIO(original), data_only=True)['Report']['Q3'].value == 1000
    result = anonymize_xlsx_bytes(original, preserve_calculations=True)
    recalculated = load_workbook(BytesIO(recalculate(result.workbook_bytes, 'masked')), data_only=True)
    assert [recalculated['Report'][address].value for address in ('Q3', 'Q4')] == [1000, 2400]


def test_external_array_attribute_becomes_a_masked_saved_value():
    book = Workbook()
    book.active.append(['工号', '姓名'])
    book.active.append(['E001', ArrayFormula(ref='B2', text="='[1]Staff'!B2")])
    data = with_cache(book, {'xl/worksheets/sheet1.xml': {'B2': '张三'}})
    result = anonymize_xlsx_bytes(data, preserve_calculations=True)
    cell = load_workbook(BytesIO(result.workbook_bytes)).active['B2']
    assert result.external_value_count == 1
    assert cell.data_type != 'f' and cell.value.startswith('PDA_')
