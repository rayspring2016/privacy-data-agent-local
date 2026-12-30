"""Regression for engine 1.16.0. Every value below is synthetic."""
import importlib.util
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import pandas as pd
import pytest
from openpyxl import Workbook, load_workbook
from openpyxl.comments import Comment
from openpyxl.worksheet.datavalidation import DataValidation

from privacy_data_agent import identifiers
from privacy_data_agent.aggregator import aggregate_dataframe
from privacy_data_agent.anonymizer import anonymize_dataframe
from privacy_data_agent.detectors import SalaryGroup, detect_column_entity_type, resolve_salary_group
from privacy_data_agent.document_anonymizer import anonymize_docx_bytes, anonymize_pdf_bytes
from privacy_data_agent.local_pipeline import anonymize_file, restore_report_file
from privacy_data_agent.models import EntityType
from privacy_data_agent.pipeline import read_input_table
from privacy_data_agent.restorer import restore_bytes
from privacy_data_agent.workbook_anonymizer import anonymize_xlsx_bytes

PHONE, ID, CARD = "13800138000", "11010519491231002X", "6222021234567890128"
CARD = next(CARD[:-1] + d for d in "0123456789" if identifiers._luhn(CARD[:-1] + d))
FREE_TEXT = [
    ("请致电13800138000沟通", PHONE), ("电话 138 0013 8000", "138 0013 8000"), ("回拨138-0013-8000", "138-0013-8000"),
    ("１３８００１３８０００", "１３８００１３８０００"), (f"证件{ID}已核", ID), (f"打款至{CARD}", CARD),
    ("发到li.lei@corp.cn即可", "li.lei@corp.cn"), ("座机010-62345678", "010-62345678"),
    ("车牌粤BD12345", "粤BD12345"), ("护照号 E12345678", "E12345678"),
    ("上海市浦东新区世纪大道100号5楼", "世纪大道100号"), ("联系人：王小明已离开", "王小明"),
]
ORDINARY = ["订单号20241201123456", "2026-12-27 14:00", "产品·基础版", "版本1.15.9", "完成率98.5%", "会议在3号楼",
            "金额1,234,567.89", "合同编号HT2026001234", "流水号 9876543210987", "负责人：待定", "10000000000",
            "第3季度共120人", "https://example.com/a/12345", "参考GB18030标准"]


def _xlsx(workbook):
    buffer = BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def _all_xml(content):
    with ZipFile(BytesIO(content)) as archive:
        return "".join(archive.read(name).decode("utf-8", "ignore") for name in archive.namelist())


@pytest.mark.parametrize("text,secret", FREE_TEXT)
def test_remarks_are_masked_in_csv_and_xlsx_and_restore(text, secret):
    result = anonymize_dataframe(pd.DataFrame({"备注": [text]}))
    assert secret not in result.dataframe.iloc[0, 0]
    book = Workbook()
    book.active.append(["姓名", "备注"])
    book.active.append(["赵一", text])
    masked = anonymize_xlsx_bytes(_xlsx(book))
    assert secret not in load_workbook(BytesIO(masked.workbook_bytes)).active["B2"].value
    restored = restore_bytes(masked.workbook_bytes, "a.xlsx", masked.mapping)
    assert load_workbook(BytesIO(restored)).active["B2"].value == text


def test_ordinary_business_text_is_untouched():
    assert anonymize_dataframe(pd.DataFrame({"说明": ORDINARY})).dataframe["说明"].tolist() == ORDINARY


@pytest.mark.parametrize("header,kind", [
    ("手机", EntityType.PHONE), ("联系\n电话", EntityType.PHONE), ("紧急联系人电话", EntityType.PHONE),
    ("联系方式", EntityType.PHONE), ("家庭住址", EntityType.CUSTOMER), ("出生日期", EntityType.CUSTOMER),
    ("微信号", EntityType.CUSTOMER), ("曾用名", EntityType.CUSTOMER), ("配偶", EntityType.CUSTOMER),
    ("开户行账号", EntityType.BANK_ACCOUNT), ("护照号码", EntityType.ID_NUMBER), ("姓 名", EntityType.EMPLOYEE),
    ("期望薪资", EntityType.SALARY), ("时薪", EntityType.SALARY),
    ("IP地址", None), ("手机型号", None), ("人均工资", None), ("营业收入", None), ("年龄", None), ("性别", None),
])
def test_column_headers(header, kind):
    assert detect_column_entity_type(header) == kind


def test_performance_pay_keeps_its_own_salary_group():
    assert resolve_salary_group("绩效工资") == SalaryGroup.PERFORMANCE_PAY
    assert resolve_salary_group("期望薪资") == SalaryGroup.PERSONAL_COMP


def test_one_number_has_one_token_whatever_its_format():
    frame = pd.DataFrame({"手机": ["138-0013-8000", "+86 13800138000", 13800138000.0], "备注": ["打138 0013 8000", "", ""]})
    result = anonymize_dataframe(frame).dataframe
    assert result["手机"].nunique() == 1 and result["手机"][0] in result["备注"][0]


@pytest.mark.parametrize("unified", [False, True])
def test_workbook_side_channels(unified):
    book = Workbook()
    sheet = book.active
    sheet.append(["姓名", "手机", "备注", f"{PHONE}列"])
    sheet.append(["王小明", PHONE, "ok", 1])
    sheet["C2"].comment = Comment("回电13900139000", "li.lei@corp.cn")
    sheet["C2"].hyperlink = "mailto:li.lei@corp.cn"
    sheet.oddHeader.center.text = "13700137000"
    sheet["F2"] = f'=COUNTIF(B:B,"{PHONE}")'
    rule = DataValidation(type="list", formula1='"王小明,无"')
    rule.add("A2")
    sheet.add_data_validation(rule)
    sheet.auto_filter.ref = "A1:D2"
    sheet.auto_filter.add_filter_column(0, ["王小明"])
    book.properties.creator = "王小明"
    options = {"require_unique_people": True, "allow_unverified_people": True} if unified else {}
    result = anonymize_xlsx_bytes(_xlsx(book), **options)
    everything = _all_xml(result.workbook_bytes)
    for secret in ("王小明", PHONE, "13900139000", "13700137000", "li.lei@"):
        assert secret not in everything
    restored = load_workbook(BytesIO(restore_bytes(result.workbook_bytes, "a.xlsx", result.mapping))).active
    assert restored["F2"].value == f'=COUNTIF(B:B,"{PHONE}")'
    assert restored.data_validations.dataValidation[0].formula1 == '"王小明,无"'
    assert restored.auto_filter.filterColumn[0].filters.filter == ["王小明"]


def test_strict_unified_mode_accepts_new_private_columns():
    book = Workbook()
    book.active.append(["工号", "姓名", "联系电话", "曾用名", "配偶", "家庭住址", "备注"])
    book.active.append(["A1001", "王小明", PHONE, "王二", "李四", "世纪大道100号", "联系人：李建国"])
    row = load_workbook(BytesIO(anonymize_xlsx_bytes(_xlsx(book), require_unique_people=True).workbook_bytes)).active[2]
    assert all("PDA_" in cell.value for cell in row)


def test_docx_every_part_is_masked_and_restored():
    from docx import Document
    from docx.oxml import OxmlElement

    document = Document()
    paragraph = document.add_paragraph("负责人王小明与")
    paragraph.add_run("王小").bold = True
    paragraph.add_run("明沟通，")
    paragraph.add_run("重点").bold = True
    document.sections[0].header.paragraphs[0].text = f"制表人：王小明 {PHONE}"
    document.sections[0].footer.paragraphs[0].text = "13900139000"
    document.add_table(1, 1).cell(0, 0).add_table(1, 1).cell(0, 0).text = "13700137000"
    link, run, text = (OxmlElement(f"w:{tag}") for tag in ("hyperlink", "r", "t"))
    text.text = "13600136000"
    run.append(text)
    link.append(run)
    document.add_paragraph("链接 ")._p.append(link)
    document.core_properties.author = "王小明"
    buffer = BytesIO()
    document.save(buffer)
    result = anonymize_docx_bytes(buffer.getvalue())
    everything = _all_xml(result.workbook_bytes)
    for secret in ("王小明", PHONE, "13900139000", "13700137000", "13600136000"):
        assert secret not in everything
    masked = Document(BytesIO(result.workbook_bytes))
    assert [run.text for run in masked.paragraphs[0].runs if run.bold][-1] == "重点"
    restored = Document(BytesIO(restore_bytes(result.workbook_bytes, "a.docx", result.mapping)))
    assert restored.paragraphs[0].text == "负责人王小明与王小明沟通，重点"
    assert restored.sections[0].header.paragraphs[0].text == f"制表人：王小明 {PHONE}"


def test_pdf_repeats_fields_links_and_metadata():
    import fitz

    document = fitz.open()
    page = document.new_page()
    page.insert_text((50, 80), f"Tel {PHONE} and again {PHONE}")
    widget = fitz.Widget()
    widget.field_type, widget.field_name = fitz.PDF_WIDGET_TYPE_TEXT, "n"
    widget.field_value, widget.rect = "13900139000", fitz.Rect(50, 150, 250, 170)
    page.add_widget(widget)
    page.insert_link({"kind": fitz.LINK_URI, "from": fitz.Rect(50, 70, 200, 90), "uri": "mailto:li.lei@corp.cn"})
    document.set_metadata({"author": "li.lei@corp.cn", "title": PHONE})
    result = fitz.open(stream=anonymize_pdf_bytes(document.tobytes()).workbook_bytes, filetype="pdf")
    text = result[0].get_text()
    assert PHONE not in text and "13900139000" not in text and text.count("PDA_") == 3
    assert not result[0].get_links() and not result.metadata["author"] and not result.metadata["title"]


def test_scanned_pdf_is_rejected_instead_of_exported_unmasked():
    import fitz

    document = fitz.open()
    page = document.new_page()
    pixmap = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 40, 40))
    pixmap.clear_with(200)
    page.insert_image(page.rect, pixmap=pixmap)
    with pytest.raises(ValueError, match="扫描图片"):
        anonymize_pdf_bytes(document.tobytes())


def test_aggregate_counts_people_with_pay_and_parses_amounts():
    frame = pd.DataFrame({"部门": ["A"] * 3 + ["B"] * 3, "月薪": [8888, None, None, "1,000", "￥2,000", "3000元"]})
    result = aggregate_dataframe(frame, ["部门"], [SalaryGroup.PERSONAL_COMP])
    assert result.suppressed_group_count == 1 and "8888" not in result.dataframe.to_csv()
    assert result.dataframe.loc[1, "月薪_总额"] == 6000
    with pytest.raises(ValueError, match="无法识别为金额") as error:
        aggregate_dataframe(pd.DataFrame({"部门": ["A"], "月薪": ["约八千"]}), ["部门"], [SalaryGroup.PERSONAL_COMP])
    assert "约八千" not in str(error.value)


@pytest.mark.parametrize("encoding", ["gbk", "utf-8-sig", "utf-16"])
def test_csv_encodings_and_title_rows(tmp_path, encoding):
    path = tmp_path / "a.csv"
    path.write_bytes("花名册,,\n说明,,\n工号,姓名,手机\n00123,王小明,13800138000\n".encode(encoding))
    frame = read_input_table(path)
    assert list(frame.columns) == ["工号", "姓名", "手机"] and frame.iloc[0, 0] == "00123"


def test_mapping_is_private_and_binary_reports_restore(tmp_path):
    source = tmp_path / "a.csv"
    source.write_text("姓名\n王小明\n", encoding="utf-8")
    artifacts = anonymize_file(source, tmp_path / "out")
    for path in (artifacts.mapping_json_path, artifacts.mapping_table_path):
        assert path.stat().st_mode & 0o777 == 0o600
    book = Workbook()
    book.active.append([artifacts.anonymized_data_path.read_text().split()[1]])
    report = tmp_path / "report.xlsx"
    report.write_bytes(_xlsx(book))
    restore_report_file(report, artifacts.mapping_json_path, tmp_path / "restored.xlsx")
    assert load_workbook(tmp_path / "restored.xlsx").active["A1"].value == "王小明"
    with pytest.raises(ValueError, match="后缀"):
        restore_report_file(report, artifacts.mapping_json_path, tmp_path / "restored.md")


def test_gateway_copy_finds_the_same_identifiers():
    path = Path(__file__).parents[1] / "tools/desktop_gateway/pii_identifiers.py"
    spec = importlib.util.spec_from_file_location("gateway_identifiers", path)
    gateway = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gateway)
    for text, _ in FREE_TEXT:
        assert set(gateway.find(text, deep=True)) <= set(identifiers.find(text, deep=True))
