from io import BytesIO
import re

import pandas as pd
import pytest
from openpyxl import load_workbook

from privacy_data_agent.anonymizer import anonymize_dataframe
from privacy_data_agent.detectors import detect_column_entity_type
from privacy_data_agent.models import EntityType
from privacy_data_agent.person_identity import EmployeeIdentityResolver, IdentityReviewError
from privacy_data_agent.workbook_anonymizer import anonymize_xlsx_bytes


@pytest.mark.parametrize("header", [
    "平级协作人", "平级协作人01", "平级协作人02", "平级协作人10", "平级协作人100",
    "平级协作人 03", " 平级协作人04 ", "提交人", "直线经理",
])
def test_detects_numbered_person_and_reporting_role_columns(header):
    assert detect_column_entity_type(header) == EntityType.EMPLOYEE


@pytest.mark.parametrize("header, expected", [
    ("平级协作人数01", None),
    ("协作人均评分01", None),
    ("提交时间", None),
    ("平级协作人01邮箱", EntityType.EMAIL),
    ("平级协作人02工号", EntityType.EMPLOYEE_ID),
    ("平级协作人01所属部门", EntityType.DEPARTMENT),
    ("提交人邮箱", EntityType.EMAIL),
    ("直线经理工号", EntityType.EMPLOYEE_ID),
    ("直线经理所属部门", EntityType.DEPARTMENT),
])
def test_numbered_person_columns_preserve_other_column_types(header, expected):
    assert detect_column_entity_type(header) == expected


@pytest.mark.parametrize("file_format", ["csv", "xlsx"])
def test_anonymizes_numbered_people_and_roles_in_synthetic_tables(file_format):
    source = pd.DataFrame({
        "平级协作人01": ["张三", None],
        "平级协作人02": ["李四", None],
        "提交人": ["张三", None],
        "直线经理": ["王五", None],
        "平级协作人数01": [2, 0],
    })
    if file_format == "csv":
        content = source.to_csv(index=False).encode()
        result = anonymize_dataframe(pd.read_csv(BytesIO(content)))
        output = result.dataframe
    else:
        content = BytesIO()
        source.to_excel(content, index=False)
        result = anonymize_xlsx_bytes(content.getvalue())
        book = load_workbook(BytesIO(result.workbook_bytes))
        rows = list(book.active.values)
        output = pd.DataFrame(rows[1:], columns=rows[0])

    assert list(output.columns) == list(source.columns)
    for header in source.columns[:4]:
        assert re.fullmatch(r"PDA_[A-F0-9]{16}", output.at[0, header])
        assert pd.isna(output.at[1, header])
    assert output.at[0, "平级协作人01"] == output.at[0, "提交人"]
    assert len(set(output.iloc[0, :4])) == 3
    assert output["平级协作人数01"].tolist() == [2, 0]
    assert not any(name in output.to_csv(index=False) for name in ("张三", "李四", "王五"))


@pytest.mark.parametrize("header", ["平级协作人01", "平级协作人02", "提交人", "直线经理"])
def test_role_columns_keep_verified_identity_and_reject_unknown_people(header):
    resolver = EmployeeIdentityResolver([])
    resolver.register(["姓名", "工号"], [(0, ["张三", "000123"])])
    known = resolver.keys([header], [(0, ["张三"])])
    primary = resolver.keys(["姓名", "工号"], [(0, ["张三", "000123"])])
    assert known[0, 0] == primary[0, 0]
    with pytest.raises(IdentityReviewError, match="待核验"):
        resolver.keys([header], [(0, ["李四"])])
