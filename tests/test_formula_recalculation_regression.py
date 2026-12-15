from io import BytesIO
import os
from pathlib import Path
import shutil
import subprocess

from openpyxl import Workbook, load_workbook
import pytest

from privacy_data_agent.workbook_anonymizer import anonymize_xlsx_bytes
from privacy_data_agent.workbook_names import rename_formula


# Regression: ISSUE-001/002 - exact lookup keys and static INDIRECT lost targets.
# Found by /qa on 2026-11-21; report: docs/formula-qa-20261121.md.
@pytest.mark.parametrize('exact', ['FALSE', 'FALSE()', '0'])
@pytest.mark.parametrize('title', ['Staff', 'staff'])
def test_exact_lookup_with_boolean_function_propagates_identifier(exact, title):
    book = Workbook()
    book.active.title = 'Staff'
    book.active.append(['工号', '工资'])
    book.active.append(['E001', 10000])
    view = book.create_sheet('View')
    view.append(['匹配项', '结果'])
    view.append(['E001', f'=VLOOKUP(A2,{title}!A:B,2,{exact})'])
    source = BytesIO()
    book.save(source)
    result = anonymize_xlsx_bytes(source.getvalue(), anonymize_salary=False)
    masked = load_workbook(BytesIO(result.workbook_bytes))
    assert masked['Staff']['A2'].value.startswith('PDA_')
    assert masked['View']['A2'].value == masked['Staff']['A2'].value
    assert masked['View']['B2'].value == view['B2'].value


@pytest.mark.parametrize('formula,expected', [
    ('=INDIRECT("\'张三\'"&"!B2")', '=INDIRECT("\'PDA_SHEET\'!B2")'),
    ('=INDIRECT("\'"&"张三"&"\'!"&"B2")', '=INDIRECT("\'PDA_SHEET\'!B2")'),
    ('=INDIRECT(("\'张三\'"&"!B2"))', '=INDIRECT(("\'PDA_SHEET\'!B2"))'),
    ('=INDIRECT("\'张三\'" & "!B2")', '=INDIRECT("\'PDA_SHEET\'!B2")'),
    ('=IF(A1="张三"&"!B2",1,0)', '=IF(A1="张三"&"!B2",1,0)'),
    ('=INDIRECT("\'"&A1&"\'!B2")', '=INDIRECT("\'"&A1&"\'!B2")'),
])
def test_rename_static_indirect_concatenation_only(formula, expected):
    assert rename_formula(formula, {'张三': 'PDA_SHEET'}) == expected


@pytest.fixture
def recalculate(tmp_path):
    if os.environ.get('PDA_NATIVE_RECALC') != '1':
        pytest.skip('Set PDA_NATIVE_RECALC=1 to run LibreOffice recalculation')
    executable = shutil.which('soffice')
    if executable is None:
        pytest.fail('Native recalculation requested but soffice is not installed')

    def calculate(content, stage):
        source = tmp_path / stage / 'source'
        target = tmp_path / stage / 'recalculated'
        source.mkdir(parents=True)
        target.mkdir()
        # Drop caches and force a real recalculation, including manual-mode output.
        book = load_workbook(BytesIO(content))
        from openpyxl.workbook.properties import CalcProperties
        book.calculation = CalcProperties(calcMode='auto', fullCalcOnLoad=True, forceFullCalc=True)
        book.save(source / 'book.xlsx')
        command = subprocess.run([
            executable, '-env:UserInstallation=' + (tmp_path / ('profile-' + stage)).as_uri(),
            '--headless', '--convert-to', 'xlsx', '--outdir', str(target), str(source / 'book.xlsx'),
        ], capture_output=True, text=True, timeout=60)
        output = target / 'book.xlsx'
        assert command.returncode == 0 and output.exists(), command.stdout + command.stderr
        return output.read_bytes()

    return calculate


@pytest.mark.parametrize('preserve', [False, True])
@pytest.mark.parametrize('unique', [False, True])
def test_native_recalculation_of_lookup_and_sheet_references(recalculate, preserve, unique):
    book = Workbook()
    source = book.active
    source.title = '张三'
    source.append(['工号', '姓名', '工资', '系数', '部门'])
    source.append(['E001', '张三', 10000, 0.1, '设计部'])
    view = book.create_sheet('View')
    view.append(['匹配项', '姓名', '工资', '金额', '核对', '直接引用', '间接引用', '拼接引用', '部门', '汇总', '人数', '占比'])
    view.append(['E001', '张三', '=VLOOKUP(A2,\'张三\'!A:E,3,FALSE())',
                 '=\'张三\'!C2*\'张三\'!D2', '=VLOOKUP(A2,\'张三\'!A:E,1,FALSE())',
                 '=\'张三\'!C2', '=INDIRECT("\'张三\'!C2")',
                 '=INDIRECT("\'张三\'"&"!C2")', '设计部',
                 '=SUMIF(\'张三\'!E:E,I2,\'张三\'!C:C)', '=COUNTIF(\'张三\'!B:B,B2)',
                 '=SUM(\'张三\'!C2:C2)/SUM(\'张三\'!C2:C2)'])
    view['A3'] = 'E999'
    view['C3'] = '=VLOOKUP(A3,\'张三\'!A:E,3,FALSE())'
    memory = BytesIO()
    book.save(memory)
    original = recalculate(memory.getvalue(), 'original')
    masked = anonymize_xlsx_bytes(original, preserve_calculations=preserve,
                                   anonymize_salary=False, require_unique_people=unique,
                                   allow_unverified_people=True)
    result = load_workbook(BytesIO(recalculate(masked.workbook_bytes, 'masked')), data_only=True)
    row = result['View'][2]
    assert [row[index - 1].value for index in (3, 4, 6, 7, 8, 10, 11, 12)] == [10000, 1000, 10000, 10000, 10000, 10000, 1, 1]
    assert row[0].value == row[4].value and row[0].value.startswith('PDA_')
    assert row[1].value.startswith('PDA_') and row[8].value.startswith('PDA_')
    assert result['View']['C3'].value == '#N/A'
    assert '张三' not in result.sheetnames


@pytest.mark.parametrize("quoted", [True, False])
def test_indirect_selector_preserves_shared_id_and_unrelated_text(quoted):
    book = Workbook()
    book.active.title = '张三'
    book.active.append(['姓名', '金额'])
    book.active.append(['张三', 2300])
    view = book.create_sheet('View')
    view.append(['姓名', '金额', '同一个人', '普通文本'])
    formula = '=INDIRECT("\'"&$A$2&"\'!B2")' if quoted else '=INDIRECT( $A$2 & "!B2" )'
    view.append(['张三', formula, '=A2', '非引用'])
    source = BytesIO()
    book.save(source)
    masked = anonymize_xlsx_bytes(source.getvalue(), anonymize_salary=False)
    output = load_workbook(BytesIO(masked.workbook_bytes))
    label = output['View']['A2'].value
    assert label == output.worksheets[0]['A2'].value and label.startswith('PDA_')
    assert output['View']['C2'].value == '=A2'
    assert output['View']['D2'].value == '非引用'
    translated = output['View']['B2'].value
    assert output.sheetnames[0] in translated and label in translated
    assert '$A$2' in translated and '张三' not in translated


def test_unrelated_dynamic_reference_and_external_text_are_unchanged():
    from openpyxl.formula.tokenizer import Tokenizer
    from privacy_data_agent.workbook_names import dynamic_sheet_selectors
    for formula in ['=A2&"!B2"', '=INDIRECT(A2&"suffix!B2")',
                    '=INDIRECT("[other.xlsx]"&A2&"!B2")', '=INDIRECT(A2&"B2")']:
        assert not list(dynamic_sheet_selectors(Tokenizer(formula)))


def test_native_dynamic_sheet_selector_remains_valid(recalculate):
    book = Workbook()
    book.active.title = '张三'
    book.active.append(['姓名', '金额'])
    book.active.append(['张三', 2300])
    view = book.create_sheet('View')
    view.append(['表名', '金额'])
    view.append(['张三', '=INDIRECT("\'"&A2&"\'!B2")'])
    memory = BytesIO()
    book.save(memory)
    original = recalculate(memory.getvalue(), 'original')
    assert load_workbook(BytesIO(original), data_only=True)['View']['B2'].value == 2300
    masked = anonymize_xlsx_bytes(original, preserve_calculations=True)
    result = load_workbook(BytesIO(recalculate(masked.workbook_bytes, 'masked')), data_only=True)
    assert result['View']['B2'].value == 2300


@pytest.mark.parametrize('preserve', [False, True])
def test_web_warns_about_salary_masking_without_calculation_mode(tmp_path, monkeypatch, preserve):
    import streamlit as st
    from streamlit.testing.v1 import AppTest
    from privacy_data_agent import identity_store

    book = Workbook()
    book.active.append(['姓名', '工资', '比例'])
    book.active.append(['张三', 10000, 0.1])
    upload = BytesIO()
    book.save(upload)
    upload.name = 'payroll.xlsx'
    upload.size = len(upload.getvalue())
    uploader = st.file_uploader
    monkeypatch.setattr(st, 'file_uploader', lambda *args, **kwargs: [upload] if kwargs.get('key') == 'multi_file_uploader' else uploader(*args, **kwargs))
    monkeypatch.setattr(identity_store, 'identity_mapping_path', lambda: tmp_path / 'mapping.json')
    app = AppTest.from_file(str(Path(__file__).parents[1] / 'src/privacy_data_agent/web_app.py'))
    app.session_state['preserve_calculations'] = preserve
    app.run()
    assert not app.exception
    warnings = [warning.value for warning in app.warning if '薪资数值' in warning.value]
    assert bool(warnings) is not preserve
    assert app.session_state['anonymize_salary'] is True


@pytest.mark.parametrize('preserve', [False, True])
def test_web_keeps_explicit_calculation_choice_when_processing_another_file(tmp_path, monkeypatch, preserve):
    import streamlit as st
    from streamlit.testing.v1 import AppTest
    from privacy_data_agent import identity_store
    from privacy_data_agent.web_helpers import anonymize_upload

    book = Workbook()
    book.active.append(['工号', '姓名', '工资'])
    book.active.append(['E001', '张三', 10000])
    upload = BytesIO()
    book.save(upload)
    upload.name = 'payroll.xlsx'
    upload.size = len(upload.getvalue())
    uploader = st.file_uploader
    monkeypatch.setattr(st, 'file_uploader', lambda *args, **kwargs: [upload] if kwargs.get('key') == 'multi_file_uploader' else uploader(*args, **kwargs))
    monkeypatch.setattr(identity_store, 'identity_mapping_path', lambda: tmp_path / 'mapping.json')
    app = AppTest.from_file(str(Path(__file__).parents[1] / 'src/privacy_data_agent/web_app.py')).run()
    app.checkbox(key='preserve_calculations').set_value(not preserve).run()
    app.checkbox(key='preserve_calculations').set_value(preserve).run()
    app.session_state['anonymize_result'] = anonymize_upload(upload.name, upload.getvalue(), preserve_calculations=preserve)
    app.run()
    app.run()
    assert not app.exception and not app.error
    assert app.session_state['anonymize_result']['preserve_calculations'] is preserve
    next(button for button in app.button if button.label == '处理其他文件').click().run()
    assert app.checkbox(key='preserve_calculations').value is preserve
    assert app.checkbox(key='preserve_calculations').proto.set_value is True
    assert app.checkbox(key='preserve_calculations').proto.value is preserve
    assert not app.exception
