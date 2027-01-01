"""Engine 1.16.2: chart data inside a Word file is masked with the text. Every value is synthetic."""
import html
import zipfile
from io import BytesIO

import pytest
from docx import Document
from docx.opc.packuri import PackURI
from docx.opc.part import Part
from openpyxl import Workbook, load_workbook

from privacy_data_agent.document_anonymizer import anonymize_docx_bytes
from privacy_data_agent.restorer import restore_bytes

C = 'http://schemas.openxmlformats.org/drawingml/2006/chart'
PACKAGE = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships/package'
CHART = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships/chart'
XLSX = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
PEOPLE = ['马测强', '张测甲', '于测明']


def sheet(rows):
    book, out = Workbook(), BytesIO()
    for row in rows:
        book.active.append(row)
    book.save(out)
    return out.getvalue()


def cache(tag, values, kind='str'):
    points = ''.join(f'<c:pt idx="{i}"><c:v>{v}</c:v></c:pt>' for i, v in enumerate(values))
    return (f'<c:{tag}><c:{kind}Ref><c:f>Sheet1!$A$2</c:f><c:{kind}Cache><c:ptCount val="{len(values)}"/>{points}'
            f'</c:{kind}Cache></c:{kind}Ref></c:{tag}>')


def word(rows, categories, series='销售额', body='团队图表如下。', as_object=False, blob=None):
    document, out = Document(), BytesIO()
    document.add_paragraph(body)
    package = document.part.package
    data = Part(PackURI('/word/embeddings/Microsoft_Excel_Worksheet.xlsx'), XLSX, blob or sheet(rows), package)
    if as_object:
        document.part.relate_to(data, PACKAGE)
    else:
        xml = (f'<?xml version="1.0" encoding="UTF-8"?><c:chartSpace xmlns:c="{C}"><c:chart><c:plotArea><c:barChart>'
               f'<c:ser>{cache("tx", [series])}{cache("cat", categories)}{cache("val", [10, 20, 30], "num")}</c:ser>'
               '</c:barChart></c:plotArea></c:chart></c:chartSpace>').encode()
        chart = Part(PackURI('/word/charts/chart1.xml'),
                     'application/vnd.openxmlformats-officedocument.drawingml.chart+xml', xml, package)
        chart.relate_to(data, PACKAGE)
        document.part.relate_to(chart, CHART)
    document.save(out)
    return out.getvalue()


def visible(content):
    """Every string of every part, embedded workbooks included, with XML entities decoded."""
    text = []
    with zipfile.ZipFile(BytesIO(content)) as archive:
        for name in archive.namelist():
            data = archive.read(name)
            text.append(visible(data) if name.endswith('.xlsx') else html.unescape(data.decode('utf-8', 'ignore')))
    return '\n'.join(text)


def parts(content):
    with zipfile.ZipFile(BytesIO(content)) as archive:
        chart = archive.read('word/charts/chart1.xml').decode()
        book = load_workbook(BytesIO(archive.read('word/embeddings/Microsoft_Excel_Worksheet.xlsx')))
    return html.unescape(chart), [list(row) for row in book.active.iter_rows(values_only=True)]


@pytest.mark.parametrize('header', [None, '姓名', '跟进伙伴'])
def test_names_behind_a_chart_are_masked_with_one_token_each(header):
    rows = [[header, '销售额'], *([name, n] for name, n in zip(PEOPLE, [10, 20, 30]))]
    result = anonymize_docx_bytes(word(rows, PEOPLE, body='姓名：马测强 负责本组。'))
    shown = visible(result.workbook_bytes)
    assert not any(name in shown for name in PEOPLE)
    chart, cells = parts(result.workbook_bytes)
    tokens = [row[0] for row in cells[1:]]
    assert all(token in chart for token in tokens) and tokens[0] in shown
    assert [row[1] for row in cells[1:]] == [10, 20, 30] and '销售额' in chart


def test_ordinary_chart_labels_stay_readable():
    labels = ['华东', '金额', '周一']
    result = anonymize_docx_bytes(word([[None, '方案'], *([label, 1] for label in labels)], labels, series='平均'))
    chart, cells = parts(result.workbook_bytes)
    assert all(label in chart for label in [*labels, '平均']) and [row[0] for row in cells[1:]] == labels


def test_departments_and_people_used_as_series_are_masked():
    result = anonymize_docx_bytes(word([['部门分布', '马测强'], ['合成研发部', 1]], ['合成研发部'], series='马测强'))
    shown = visible(result.workbook_bytes)
    assert '合成研发部' not in shown and '马测强' not in shown


def test_a_stale_chart_cache_is_masked_too():
    result = anonymize_docx_bytes(word([['姓名', '销售额'], ['张测甲', 1]], ['张测甲', '童测丽']))
    assert '童测丽' not in visible(result.workbook_bytes)


def test_restoring_brings_chart_and_sheet_back():
    rows = [[None, '销售额'], *([name, 1] for name in PEOPLE)]
    result = anonymize_docx_bytes(word(rows, PEOPLE))
    chart, cells = parts(restore_bytes(result.workbook_bytes, 'a.docx', result.mapping))
    assert all(name in chart for name in PEOPLE) and [row[0] for row in cells[1:]] == PEOPLE


@pytest.mark.parametrize('options', [{'as_object': True}, {'blob': b'\xd0\xcf\x11\xe0legacy'}])
def test_other_embedded_objects_stop_the_export(options):
    with pytest.raises(ValueError, match='无法脱敏的内嵌对象'):
        anonymize_docx_bytes(word([['姓名'], ['张测甲']], ['张测甲'], **options))
