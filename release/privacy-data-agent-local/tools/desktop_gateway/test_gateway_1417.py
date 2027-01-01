"""1.4.17: people used as column names, birth and staff-number columns, titled CSV files. Synthetic only."""
import pytest

from test_gateway_1415 import isolated, run  # noqa: F401
import safe_files as safe

KEEP = {'salary': 'keep'}


@pytest.mark.parametrize('surname', list('马于许傅余石方童严温'))
def test_a_person_used_as_a_column_name_is_not_shown(tmp_path, surname):
    names = [surname + '测甲', surname + '测乙']
    _, page, shown = run(tmp_path, ['评价项', *names], [['协作', 5, 4]], policy=KEEP)
    assert not any(name in shown or name in str(page['columns']) for name in names)


@pytest.mark.parametrize('header', ['金额', '时间', '单价', '季度', '安全', '方案', '安徽', '白班'])
def test_ordinary_column_names_are_still_readable(header):
    assert safe.open_label(header) == header


@pytest.mark.parametrize('header', ['DOB', 'Staff No', 'NO.', 'EmpNo'])
def test_birth_and_staff_number_columns_show_nothing(tmp_path, header):
    _, _, shown = run(tmp_path, ['姓名', header], [['张测甲', '1990-03-12']], policy=KEEP)
    assert '1990-03-12' not in shown


@pytest.mark.parametrize('lead', ['2026年6月工资表,,\n', '张测甲整理的工资表\n', '\n\n'])
def test_a_title_above_the_csv_header_is_not_the_header(tmp_path, lead):
    from test_gateway_1415 import gateway
    path = tmp_path.resolve() / 'titled.csv'
    path.write_text(lead + '工号,姓名,金额\n90001,张测甲,111\n', encoding='utf-8')
    made = gateway.call('prepare_file', {'source_path': str(path), 'policy': KEEP}, tmp_path / 'state')
    page = gateway.call('read_prepared', {'artifact_id': made['artifact_ids'][0]}, tmp_path / 'state')
    shown = str(page['rows']) + str(page['columns'])
    assert len(page['rows']) == 1 and '111' in shown and '90001' not in shown and '张测甲' not in shown
