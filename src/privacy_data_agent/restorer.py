from __future__ import annotations

import codecs
import contextvars
from io import BytesIO
from pathlib import Path
import re

from privacy_data_agent.models import MappingFile
from privacy_data_agent.workbook_metadata import replace_workbook_metadata
from privacy_data_agent.workbook_names import rename_xlsx_sheets


_CANONICAL_TOKEN = r"PDA_(?:REVIEW_)?[A-F0-9]{16}"
_MESSAGES = {
    "RESTORE_RESIDUAL_TOKENS": "还原未完成：文件中仍有 {count} 个编号在映射表里找不到，请确认选用的是生成这份文件时的映射表。",
    "RESTORE_MAPPING_CONFLICT": "映射表有冲突：同一编号对应了不同类型的对象，请核对映射表后再还原。",
    "RESTORE_INPUT_ENCODING": "文件不是 UTF-8 编码，无法安全还原；请另存为 UTF-8 后再试。",
}


class RestoreError(ValueError):
    """args[0] is a stable code; str() is a Chinese message that never echoes tokens or originals."""

    def __init__(self, code: str, **details) -> None:
        super().__init__(code)
        self.code = code
        self.message = _MESSAGES[code].format(**details)

    def __str__(self) -> str:
        return self.message


class _RestoreState:
    def __init__(self, mapping: MappingFile) -> None:
        self.table: dict[str, str] = {}
        kinds = {}
        for entry in mapping.entries:
            if kinds.setdefault(entry.token, entry.entity_type) != entry.entity_type:
                raise RestoreError("RESTORE_MAPPING_CONFLICT")
            # Aliases of one entity share a token; the first (canonical) entry restores it.
            self.table.setdefault(entry.token, entry.original)
        known = [re.escape(token) for token in sorted(self.table, key=len, reverse=True)]
        # One pass: an original that itself looks like a token is never replaced again, and
        # canonical-looking tokens without a mapping entry are collected as residuals.
        self.pattern = re.compile("|".join([*known, _CANONICAL_TOKEN]))
        self.residual: set[str] = set()

    def replace(self, text: str) -> str:
        def swap(match: re.Match) -> str:
            token = match.group()
            if token in self.table:
                return self.table[token]
            self.residual.add(token)
            return token

        return self.pattern.sub(swap, text)

    def finish(self) -> None:
        if self.residual:
            raise RestoreError("RESTORE_RESIDUAL_TOKENS", count=len(self.residual))


_STATE: contextvars.ContextVar[_RestoreState | None] = contextvars.ContextVar("_restore_state", default=None)


def _replace_all(text: str, mapping: MappingFile) -> str:
    state = _STATE.get()
    return state.replace(text) if state is not None else _RestoreState(mapping).replace(text)


def restore_report(report: str, mapping: MappingFile) -> str:
    state = _RestoreState(mapping)
    restored = state.replace(report)
    state.finish()
    return restored


def _restore_docx(content: bytes, mapping: MappingFile) -> bytes:
    from docx import Document

    doc = Document(BytesIO(content))

    def _patch_paragraph(para) -> None:
        for run in para.runs:
            replaced = _replace_all(run.text, mapping)
            if replaced != run.text:
                run.text = replaced

    for para in doc.paragraphs:
        _patch_paragraph(para)
    for table in doc.tables:
        for row in table.rows:
            for cell in row.cells:
                for para in cell.paragraphs:
                    _patch_paragraph(para)

    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _restore_pptx(content: bytes, mapping: MappingFile) -> bytes:
    from pptx import Presentation

    prs = Presentation(BytesIO(content))
    for slide in prs.slides:
        for shape in slide.shapes:
            if shape.has_text_frame:
                for para in shape.text_frame.paragraphs:
                    for run in para.runs:
                        replaced = _replace_all(run.text, mapping)
                        if replaced != run.text:
                            run.text = replaced
            if shape.has_table:
                for row in shape.table.rows:
                    for cell in row.cells:
                        for para in cell.text_frame.paragraphs:
                            for run in para.runs:
                                replaced = _replace_all(run.text, mapping)
                                if replaced != run.text:
                                    run.text = replaced

    buf = BytesIO()
    prs.save(buf)
    return buf.getvalue()


def _restore_xlsx(content: bytes, mapping: MappingFile) -> bytes:
    from openpyxl import load_workbook
    from openpyxl.worksheet.formula import ArrayFormula, DataTableFormula

    content = rename_xlsx_sheets(content, {entry.token: entry.original for entry in mapping.entries
                                         if entry.entity_type.value == 'worksheet'})
    workbook = load_workbook(BytesIO(content))
    preserve = workbook.calculation is not None and workbook.calculation.calcMode == "manual"
    cached = load_workbook(BytesIO(content), data_only=True, read_only=True) if preserve else None
    formulas = {}
    formula_attributes = {}
    for number, worksheet in enumerate(workbook.worksheets):
        cache_rows = iter(cached.worksheets[number].iter_rows(values_only=True)) if cached else None
        for row in worksheet.iter_rows():
            values = next(cache_rows) if cache_rows else None
            for cell in row:
                if isinstance(cell.value, (ArrayFormula, DataTableFormula)):
                    formula_attributes.setdefault(worksheet.title, {})[cell.coordinate] = dict(cell.value)
                    if isinstance(cell.value, ArrayFormula):
                        cell.value = cell.value.text
                        cell.data_type = "f"
                if isinstance(cell.value, str):
                    replaced = _replace_all(cell.value, mapping)
                    if cell.data_type == "f":
                        formulas.setdefault(worksheet.title, {})[cell.coordinate] = replaced
                    if preserve and cell.data_type == "f":
                        value = values[cell.column - 1]
                        cell.value = _replace_all(value, mapping) if isinstance(value, str) else value
                        if cell.data_type == "f":
                            cell.data_type = "s"
                    elif replaced != cell.value:
                        cell.value = replaced
                elif preserve and isinstance(cell.value, DataTableFormula):
                    value = values[cell.column - 1]
                    cell.value = _replace_all(value, mapping) if isinstance(value, str) else value
                    if cell.data_type == "f":
                        cell.data_type = "s"

    replace_workbook_metadata(workbook, lambda text: _replace_all(text, mapping))
    if not preserve:
        for worksheet in workbook:
            for address, attributes in formula_attributes.get(worksheet.title, {}).items():
                if attributes['t'] == 'array':
                    worksheet[address] = ArrayFormula(ref=attributes['ref'], text=worksheet[address].value)
    buf = BytesIO()
    workbook.save(buf)
    if cached:
        cached.close()
    if preserve:
        from privacy_data_agent.workbook_anonymizer import _restore_formulas

        return _restore_formulas(buf.getvalue(), formulas, formula_attributes)
    return buf.getvalue()


def _restore_pdf(content: bytes, mapping: MappingFile) -> bytes:
    from pypdf import PdfReader, PdfWriter
    from pypdf.generic import ArrayObject, ContentStream, TextStringObject

    reader = PdfReader(BytesIO(content))
    writer = PdfWriter()

    for page in reader.pages:
        writer.add_page(page)
        contents = page.get_contents()
        if contents is None:
            continue
        content_stream = ContentStream(contents, reader)
        changed = False
        for operands, operator in content_stream.operations:
            if operator in (b"Tj", b"'") and operands:
                if isinstance(operands[0], TextStringObject):
                    new_text = _replace_all(str(operands[0]), mapping)
                    if new_text != str(operands[0]):
                        operands[0] = TextStringObject(new_text)
                        changed = True
            elif operator == b"TJ" and operands and isinstance(operands[0], ArrayObject):
                for index, item in enumerate(operands[0]):
                    if isinstance(item, TextStringObject):
                        new_text = _replace_all(str(item), mapping)
                        if new_text != str(item):
                            operands[0][index] = TextStringObject(new_text)
                            changed = True
        if changed:
            writer.pages[-1].replace_contents(content_stream)

    buf = BytesIO()
    writer.write(buf)
    return buf.getvalue()


def restore_bytes(content: bytes, filename: str, mapping: MappingFile) -> bytes:
    state = _RestoreState(mapping)
    reset = _STATE.set(state)
    try:
        suffix = Path(filename).suffix.lower()
        if suffix == ".xlsx":
            restored = _restore_xlsx(content, mapping)
        elif suffix == ".docx":
            restored = _restore_docx(content, mapping)
        elif suffix == ".pptx":
            restored = _restore_pptx(content, mapping)
        elif suffix == ".pdf":
            restored = _restore_pdf(content, mapping)
        else:
            # Text-based: csv, md, txt, html, htm. A BOM on input is kept so Excel still opens CSV correctly.
            try:
                text = content.decode("utf-8-sig")
            except UnicodeDecodeError:
                raise RestoreError("RESTORE_INPUT_ENCODING") from None
            restored = state.replace(text).encode("utf-8")
            if content.startswith(codecs.BOM_UTF8):
                restored = codecs.BOM_UTF8 + restored
    finally:
        _STATE.reset(reset)
    state.finish()
    return restored
