from __future__ import annotations

import re
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path

import pandas as pd
from docx import Document

from privacy_data_agent.anonymizer import AnonymizerState
from privacy_data_agent.identifiers import TOKEN
from privacy_data_agent.models import EntityType, MappingFile
from privacy_data_agent.ooxml_text import W, paragraph_text, paragraphs, substitute, xml_parts
from privacy_data_agent.text_anonymizer import (
    register_entities_in_text,
    replace_entities_in_text,
)
from privacy_data_agent.word_charts import (
    chart_strings,
    embedded_workbooks,
    is_chart,
    register_labels,
    rewrite_chart,
    rewrite_workbook,
    workbook_strings,
)
from privacy_data_agent.workbook_anonymizer import anonymize_xlsx_bytes


@dataclass
class DocumentAnonymizeResult:
    workbook_bytes: bytes  # docx: docx bytes; pdf: modified pdf bytes
    mapping: MappingFile
    row_count: int  # number of entities found


def _extract_page_text_multi(page) -> str:
    """Try every available method to extract text from a PDF page."""
    results: list[str] = []

    # Method 1: standard text extraction
    text = page.get_text("text") or ""
    if text.strip():
        results.append(text)

    # Method 2: raw dict — iterate all chars to reconstruct text
    try:
        raw = page.get_text("rawdict")
        chars: list[str] = []
        for block in raw.get("blocks", []):
            for line in block.get("lines", []):
                for span in line.get("spans", []):
                    for char in span.get("chars", []):
                        c = char.get("c", "")
                        if c:
                            chars.append(c)
                chars.append("\n")
        raw_text = "".join(chars).strip()
        if raw_text:
            results.append(raw_text)
    except Exception:
        pass

    # Method 3: text as XML and extract text nodes
    try:
        xml = page.get_text("xml")
        import xml.etree.ElementTree as ET
        root = ET.fromstring(xml)
        xml_parts: list[str] = []
        for elem in root.iter():
            if elem.text and elem.text.strip():
                xml_parts.append(elem.text.strip())
        xml_text = "\n".join(xml_parts)
        if xml_text and xml_text not in results:
            results.append(xml_text)
    except Exception:
        pass

    return "\n".join(results)


_REUSABLE_SEED_KINDS = {EntityType.EMPLOYEE, EntityType.CUSTOMER, EntityType.DEPARTMENT, EntityType.PHONE,
                        EntityType.EMAIL, EntityType.ID_NUMBER, EntityType.BANK_ACCOUNT}


def _known_tokens(state: AnonymizerState) -> dict[str, str]:
    """Originals to replace, longest first. Old salaries, short numbers and single characters from a
    historical mapping must not rewrite unrelated text."""
    known = {}
    for entry in state.entries:
        current = (entry.entity_type, entry.original, entry.identity_key) in state.current_entry_keys
        if current or (entry.entity_type in _REUSABLE_SEED_KINDS and len(entry.original) >= 2
                       and not (entry.original.isdigit() and len(entry.original) < 8)):
            known[entry.original] = entry.token
    return dict(sorted(known.items(), key=lambda item: -len(item[0])))


def _known_pattern(known: dict[str, str]) -> re.Pattern[str] | None:
    # Existing tokens are matched first so that nothing inside them is ever replaced.
    return re.compile("|".join([TOKEN.pattern, *map(re.escape, known)])) if known else None


def _anonymize_pdf_with_pymupdf(content: bytes, seed_mapping: MappingFile | None = None) -> DocumentAnonymizeResult:
    import fitz

    state = AnonymizerState(seed_mapping=seed_mapping)
    doc = fitz.open(stream=content, filetype="pdf")
    if doc.needs_pass:
        raise ValueError("PDF 已加密，请先在本机解除密码后重试。")
    # Form fields and annotations are separate objects; turn them into page text so they are masked too.
    doc.bake(annots=True, widgets=True)
    for number, page in enumerate(doc, 1):
        if page.get_images(full=True) and not page.get_text().strip():
            raise ValueError(f"PDF 第 {number} 页是扫描图片，无法在原版式上脱敏；请改用“Word/PDF 局部脱敏”（本地 OCR，输出匿名文本）。")

    # Pass 1: register all entities across all pages using multi-method extraction
    for page in doc:
        text = _extract_page_text_multi(page)
        if text:
            register_entities_in_text(text, state)

    known = _known_tokens(state)
    pattern = _known_pattern(known)

    # Pass 2: locate every occurrence on every line and redact it by position.
    redactions_by_page: dict[int, list[tuple[fitz.Rect, str]]] = {}
    for page_index, page in enumerate(doc):
        for block in page.get_text("rawdict").get("blocks", []) if pattern else []:
            for line in block.get("lines", []):
                chars = [(char["c"], fitz.Rect(char["bbox"]))
                         for span in line.get("spans", []) for char in span.get("chars", []) if char.get("c")]
                for match in pattern.finditer("".join(c for c, _ in chars)):
                    if match.group() not in known:
                        continue
                    boxes = [box for _, box in chars[match.start():match.end()]]
                    rect = fitz.Rect(min(b.x0 for b in boxes), min(b.y0 for b in boxes) - 1,
                                     max(b.x1 for b in boxes), max(b.y1 for b in boxes) + 1)
                    redactions_by_page.setdefault(page_index, []).append((rect, known[match.group()]))
                    page.add_redact_annot(rect, fill=(1, 1, 1))

    # Pass 3: apply redactions and insert replacement tokens
    for page_index, redactions in redactions_by_page.items():
        page = doc[page_index]
        page.apply_redactions()
        page_width = page.rect.width
        for rect, token in redactions:
            token_width = min(len(token) * 4.2 + 10, page_width - rect.x0 - 4)
            token_rect = fitz.Rect(
                rect.x0, rect.y0 - 1,
                rect.x0 + token_width, rect.y1 + 8,
            )
            page.insert_textbox(
                token_rect, token, fontsize=7, fontname="helv",
                color=(0, 0, 0), align=0,
            )

    replace = (lambda text: pattern.sub(lambda m: known.get(m.group(), m.group()), text)) if pattern else (lambda text: text)
    for page_index, page in enumerate(doc):
        for link in page.get_links():
            uri = link.get("uri") or ""
            if uri.lower().startswith(("mailto:", "tel:")) or replace(uri) != uri:
                page.delete_link(link)
        # Exporting a half-masked file as "anonymized" is worse than failing.
        remaining = page.get_text()
        if pattern and any(match.group() in known for match in pattern.finditer(remaining)):
            raise ValueError(f"PDF 第 {page_index + 1} 页仍有未能清除的敏感内容，已停止导出；请改用“Word/PDF 局部脱敏”。")
    toc = doc.get_toc()
    if toc:
        doc.set_toc([[level, replace(title), number] for level, title, number, *_ in toc])
    for name in doc.embfile_names():
        doc.embfile_del(name)
    doc.set_metadata({})
    doc.del_xml_metadata()

    return DocumentAnonymizeResult(
        workbook_bytes=doc.tobytes(garbage=4, deflate=True),
        mapping=state.to_mapping_file(),
        row_count=len(state.entries),
    )


def anonymize_docx_bytes(content: bytes, seed_mapping: MappingFile | None = None) -> DocumentAnonymizeResult:
    doc = Document(BytesIO(content))
    workbooks = embedded_workbooks(doc.part.package)
    parts = list(xml_parts(doc.part.package))

    # Pass 0: the data behind charts. Its column headers say best who is a person.
    mapping, masked_books = seed_mapping, []
    for book in workbooks:
        result = anonymize_xlsx_bytes(book.blob, seed_mapping=mapping, anonymize_salary=False)
        mapping = result.mapping
        masked_books.append((book, result.workbook_bytes))
    state = AnonymizerState(seed_mapping=mapping)
    seeded = {(e.entity_type, e.original, e.identity_key) for e in seed_mapping.entries} if seed_mapping else set()
    state.current_entry_keys.update(
        key for e in state.entries if (key := (e.entity_type, e.original, e.identity_key)) not in seeded)
    for book in workbooks:
        register_labels(workbook_strings(book.blob), state)
    for part, root, _ in parts:
        if is_chart(part):
            register_labels(chart_strings(root), state)

    # Pass 1: register entities from every paragraph, wherever it lives.
    for _, root, _ in parts:
        for pieces in paragraphs(root):
            text = TOKEN.sub(lambda match: " " * len(match.group()), paragraph_text(pieces))
            if text.strip():
                register_entities_in_text(text, state)

    # Pass 2: replace them across runs, longest original first.
    known = _known_tokens(state)
    pattern = _known_pattern(known)
    replace = lambda text: known.get(text, text)
    for part, root, save in parts:
        if pattern:
            substitute(root, pattern, replace)
            if is_chart(part):
                rewrite_chart(root, pattern, replace)
        for node in root.iter():  # reviewers' names on comments and tracked changes
            for attribute in ("author", "initials"):
                if node.get(W + attribute):
                    node.set(W + attribute, "匿名")
        save()
    for book, masked in masked_books:
        book._blob = rewrite_workbook(masked, pattern, replace) if pattern else masked
    for part in doc.part.package.iter_parts():
        for relation in part.rels.values():
            if relation.is_external:
                target = relation._target
                masked = pattern.sub(lambda match: replace(match.group()), target) if pattern else target
                relation._target = "about:blank" if target.lower().startswith(("mailto:", "tel:")) else masked
    properties = doc.core_properties
    for field in ("author", "last_modified_by"):
        setattr(properties, field, "")
    for field in ("title", "subject", "keywords", "comments", "category"):
        if pattern:
            setattr(properties, field, pattern.sub(lambda match: replace(match.group()), getattr(properties, field))[:255])

    buf = BytesIO()
    doc.save(buf)
    return DocumentAnonymizeResult(
        workbook_bytes=buf.getvalue(),
        mapping=state.to_mapping_file(),
        row_count=len(state.entries),
    )


def anonymize_pdf_bytes(content: bytes, seed_mapping: MappingFile | None = None) -> DocumentAnonymizeResult:
    try:
        return _anonymize_pdf_with_pymupdf(content, seed_mapping=seed_mapping)
    except ImportError:
        pass

    from pypdf import PdfReader, PdfWriter
    from pypdf.generic import ArrayObject, ByteStringObject, ContentStream, TextStringObject

    state = AnonymizerState(seed_mapping=seed_mapping)
    reader = PdfReader(BytesIO(content))
    writer = PdfWriter()

    # First pass: extract text properly and detect entities
    all_lines: list[str] = []
    for page in reader.pages:
        text = page.extract_text() or ""
        if text.strip():
            all_lines.extend(text.split("\n"))
        else:
            # Fallback: raw stream for text-based PDFs where extract_text fails
            try:
                if "/Contents" in page:
                    from pypdf.generic import ArrayObject

                    contents = page["/Contents"]
                    if isinstance(contents, ArrayObject):
                        for item in contents:
                            obj = item.get_object() if hasattr(item, "get_object") else item
                            raw = obj.get_data()
                            # Try utf-8-sig first (common for Chinese PDFs)
                            decoded = raw.decode("utf-8-sig", errors="")
                            if decoded.strip():
                                all_lines.extend(decoded.split("\n"))
                            else:
                                decoded = raw.decode("latin-1", errors="")
                                if decoded.strip():
                                    all_lines.extend(decoded.split("\n"))
            except Exception:
                pass

    for line in all_lines:
        register_entities_in_text(line, state)

    def _replace_pdf_text_operand(operand):
        if isinstance(operand, TextStringObject):
            replaced, changed = replace_entities_in_text(str(operand), state)
            return TextStringObject(replaced), changed
        if isinstance(operand, ByteStringObject):
            try:
                text = bytes(operand).decode("latin-1")
            except Exception:
                return operand, False
            replaced, changed = replace_entities_in_text(text, state)
            return TextStringObject(replaced), changed
        return operand, False

    def _replace_page_text(page) -> None:
        contents = page.get_contents()
        if contents is None:
            return
        content_stream = ContentStream(contents, reader)
        changed = False
        for operands, operator in content_stream.operations:
            if operator in (b"Tj", b"'") and operands:
                operands[0], operand_changed = _replace_pdf_text_operand(operands[0])
                changed = changed or operand_changed
            elif operator == b'"' and operands:
                operands[-1], operand_changed = _replace_pdf_text_operand(operands[-1])
                changed = changed or operand_changed
            elif operator == b"TJ" and operands and isinstance(operands[0], ArrayObject):
                for index, item in enumerate(operands[0]):
                    operands[0][index], operand_changed = _replace_pdf_text_operand(item)
                    changed = changed or operand_changed
        if changed:
            page.replace_contents(content_stream)

    # Second pass: copy pages and replace text in parseable PDF content streams.
    for page in reader.pages:
        writer.add_page(page)
        _replace_page_text(writer.pages[-1])

    buf = BytesIO()
    writer.write(buf)
    return DocumentAnonymizeResult(
        workbook_bytes=buf.getvalue(),
        mapping=state.to_mapping_file(),
        row_count=len(state.entries),
    )
