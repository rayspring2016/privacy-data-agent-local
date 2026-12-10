"""Synthetic Excel titles above the real field row; no business originals."""
from io import BytesIO

from openpyxl import Workbook, load_workbook
import pytest

from privacy_data_agent import identity_store
from privacy_data_agent.web_helpers import anonymize_upload, read_uploaded_table


@pytest.mark.parametrize('field_row', [4, 8])
@pytest.mark.parametrize('headers,values', [(['姓名', '工号', '薪资'], ['张三', 'E001', 18000]),
                                         (['客户名称', '客户邮箱', '数量'], ['合成客户有限公司', 'customer@example.test', 8])])
def test_titles_before_later_field_row_are_not_data_and_preview_matches(tmp_path, monkeypatch, field_row, headers, values):
    registry = tmp_path / 'registry/mapping.local.json'
    monkeypatch.setattr(identity_store, 'identity_mapping_path', lambda: registry)
    book = Workbook(); sheet = book.active
    for row in range(1, field_row):
        sheet.merge_cells(start_row=row, start_column=1, end_row=row, end_column=3)
        sheet.cell(row, 1, f'合成报表说明{row}')
    for column, value in enumerate(headers, 1): sheet.cell(field_row, column, value)
    for column, value in enumerate(values, 1): sheet.cell(field_row + 1, column, value)
    content = BytesIO(); book.save(content)
    preview = read_uploaded_table('synthetic.xlsx', content.getvalue())
    assert list(preview.columns) == headers and len(preview) == 1
    result = anonymize_upload('synthetic.xlsx', content.getvalue(), consistent_ids=True)
    output = load_workbook(BytesIO(result['anonymized_xlsx'])).active
    assert result['row_count'] == 1
    assert output.cell(field_row + 1, 1).value.startswith('PDA_')
    assert output.cell(field_row + 1, 2).value.startswith('PDA_')
    assert all(output.cell(row, 1).value == f'合成报表说明{row}' for row in range(1, field_row))
