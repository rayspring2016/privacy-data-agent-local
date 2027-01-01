"""A chart in a Word document keeps its data twice: in an embedded workbook and in a cache inside the chart.

Both have to be masked together with the body text, with the same tokens. The data sheet behind a chart
often has no column header over its names, so the words themselves are judged as well.
"""
from __future__ import annotations

import re
import zipfile
from io import BytesIO

from lxml import etree

from privacy_data_agent.detectors import looks_like_short_chinese_person_name
from privacy_data_agent.free_text import identifier_spans
from privacy_data_agent.identifiers import TOKEN
from privacy_data_agent.models import EntityType

C = "{http://schemas.openxmlformats.org/drawingml/2006/chart}"
CX = "{http://schemas.microsoft.com/office/drawing/2014/chartex}"
S = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"

UNSUPPORTED_EMBEDDING = (
    "这份 Word 里有无法脱敏的内嵌对象（以“对象”方式插入的表格、旧版 Office 文件、公式或附件等）。"
    "它们会原样带出数据，请删除，或改成 Word 表格、图片删减后再处理。"
)

# Chart labels that happen to start like a surname.
_NOT_NAMES = re.compile(
    r"^(?:华东|华北|华南|华中|东北|西北|西南|江苏|宁波|常州|金额|金融|平均|方案|方式|白班|高级|高层|成熟|成长|常规|"
    r"全年|全部|文化|文档|应发|应付|应收|安全|关闭|单位|单价|通过|向上|向下|周[一二三四五六日末]|其他|其它|一般|明细|"
    r"时间|时长|季度|温度|毛利|石油|石化|包装|许可|马上|于是)$"
    r"|(?:额|率|数|量|费|案|班|均|效|型|类|值|款|价|期|度|奖|金|贴|岗|级|项|计|比)$"
)
_DEPARTMENT = re.compile(r"[一-龥A-Za-z]{1,12}(?:事业部|中心|部|组|处|科|室)")
_NOT_DEPARTMENTS = frozenset({"全部", "内部", "外部", "局部", "大部", "干部", "分组", "小组", "部门", "中心"})


def embedded_workbooks(package) -> list:
    """Embedded workbooks that only feed charts. Anything else embedded cannot be masked, so it stops the export."""
    embedded = {str(part.partname): part for part in package.iter_parts()
                if str(part.partname).startswith("/word/embeddings/")}
    for part in package.iter_parts():
        for relation in part.rels.values():
            if (not relation.is_external and str(relation.target_part.partname) in embedded
                    and not str(part.partname).startswith("/word/charts/")):
                # An inserted object also shows a preview picture of the original, which no edit can reach.
                raise ValueError(UNSUPPORTED_EMBEDDING)
    for part in embedded.values():
        try:
            with zipfile.ZipFile(BytesIO(part.blob)) as archive:
                if "xl/workbook.xml" not in archive.namelist():
                    raise ValueError(UNSUPPORTED_EMBEDDING)
        except zipfile.BadZipFile:
            raise ValueError(UNSUPPORTED_EMBEDDING) from None
    return list(embedded.values())


def is_chart(part) -> bool:
    return str(part.partname).startswith("/word/charts/chart")


def _xml(content: bytes):
    return etree.fromstring(content, etree.XMLParser(resolve_entities=False, no_network=True))


def _string_items(root):
    """Each shared or inline string as its text nodes; a rich string is split over several."""
    for tag in (S + "si", S + "is"):
        for item in root.iter(tag):
            nodes = [node for node in item.iter(S + "t")]
            if nodes:
                yield nodes


def _carries_strings(name: str) -> bool:
    return name == "xl/sharedStrings.xml" or name.startswith("xl/worksheets/") and name.endswith(".xml")


def workbook_strings(content: bytes):
    with zipfile.ZipFile(BytesIO(content)) as archive:
        for name in archive.namelist():
            if _carries_strings(name):
                for nodes in _string_items(_xml(archive.read(name))):
                    yield "".join(node.text or "" for node in nodes)


def _chart_nodes(root):
    """Cached strings of a chart, classic and extended."""
    for holder in (C + "cat", C + "tx", C + "xVal"):
        for parent in root.iter(holder):
            for cache in (C + "strCache", C + "strLit", C + "multiLvlStrCache"):
                for found in parent.iter(cache):
                    yield from found.iter(C + "v")
    for dimension in root.iter(CX + "strDim"):
        yield from dimension.iter(CX + "pt")
    for name in root.iter(CX + "txData"):
        yield from name.iter(CX + "v")


def chart_strings(root):
    return [node.text for node in _chart_nodes(root) if node.text]


def register_labels(values, state) -> None:
    """Register the people, departments and numbers that chart data names without any column header."""
    for value in values:
        text = TOKEN.sub(" ", str(value)).strip()
        if not text:
            continue
        for _, _, kind, original in identifier_spans(text, salary=False):
            state.token_for(kind, original)
        if text in _NOT_DEPARTMENTS or _NOT_NAMES.search(text):
            continue
        if _DEPARTMENT.fullmatch(text):
            state.token_for(EntityType.DEPARTMENT, text)
        elif looks_like_short_chinese_person_name(text):
            state.token_for(EntityType.EMPLOYEE, text)


def rewrite_workbook(content: bytes, pattern: re.Pattern, replace) -> bytes:
    """Replace inside the strings of a workbook, leaving every other part byte for byte."""
    output = BytesIO()
    with zipfile.ZipFile(BytesIO(content)) as source, zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as target:
        for info in source.infolist():
            data = source.read(info)
            if _carries_strings(info.filename):
                root, changed = _xml(data), False
                for nodes in _string_items(root):
                    text = "".join(node.text or "" for node in nodes)
                    masked = pattern.sub(lambda match: replace(match.group()), text)
                    if masked != text:
                        nodes[0].text, changed = masked, True
                        for node in nodes[1:]:
                            node.text = ""
                if changed:
                    data = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
            target.writestr(info, data)
    return output.getvalue()


def rewrite_chart(root, pattern: re.Pattern, replace) -> bool:
    changed = False
    # Formulas keep their references; every other cached value is text the reader can see.
    for tag in (C + "v", CX + "v", CX + "pt"):
        for node in list(root.iter(tag)):
            if not node.text:
                continue
            numeric = any(parent.tag in {C + "numCache", C + "numLit", CX + "numDim"} for parent in node.iterancestors())
            if numeric:
                # A number that is itself an identifier: drop the cache, Word reloads it from the sheet.
                plain = node.text[:-2] if node.text.endswith(".0") else node.text
                if pattern.fullmatch(plain):
                    node.text, changed = "0", True
                continue
            masked = pattern.sub(lambda match: replace(match.group()), node.text)
            if masked != node.text:
                node.text, changed = masked, True
    return changed
