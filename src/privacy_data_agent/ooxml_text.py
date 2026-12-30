"""Paragraph text in DOCX/PPTX parts: body, headers, footers, notes, text boxes, links and nested tables.

A phrase can be split over several runs. Replacements go into the run where the phrase starts, so the
formatting of everything else in the paragraph is kept.
"""
from __future__ import annotations

import re

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_TEXT = {W + "t", W + "delText", A + "t"}
_BREAK = {W + "tab": "\t", W + "br": "\n", W + "cr": "\n", A + "br": "\n", A + "tab": "\t"}
_XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"


def paragraphs(root):
    """Each paragraph as [(text node or None, text)]; nested paragraphs (text boxes) are separate."""
    for tag in (W + "p", A + "p"):
        for paragraph in root.iter(tag):
            pieces = []
            for node in paragraph.iter():
                if node.tag in _TEXT or node.tag in _BREAK:
                    owner = next(parent for parent in node.iterancestors() if parent.tag == tag)
                    if owner is paragraph:
                        pieces.append((node, node.text or "") if node.tag in _TEXT else (None, _BREAK[node.tag]))
            if any(node is not None and text for node, text in pieces):
                yield pieces


def paragraph_text(pieces) -> str:
    return "".join(text for _, text in pieces)


def replace_spans(pieces, spans) -> bool:
    """spans: sorted, non-overlapping (start, end, replacement) in paragraph_text coordinates."""
    if not spans:
        return False
    position = 0
    for node, text in pieces:
        start, end = position, position + len(text)
        position = end
        if node is None:
            continue
        output, cursor = [], start
        for left, right, value in spans:
            if right <= start or left >= end:
                continue
            output.append(text[cursor - start:max(left, start) - start])
            if left >= start:
                output.append(value)
            cursor = min(right, end)
        if cursor == start and not output:
            continue
        node.text = "".join([*output, text[cursor - start:]])
        if node.tag.startswith(W):
            node.set(_XML_SPACE, "preserve")
    return True


def substitute(root, pattern: re.Pattern, replace) -> bool:
    """Regex substitution across runs; `replace` maps the matched string to its new value."""
    changed = False
    for pieces in paragraphs(root):
        spans = [(match.start(), match.end(), replace(match.group())) for match in pattern.finditer(paragraph_text(pieces))]
        changed |= replace_spans(pieces, spans)
    return changed


def xml_parts(package):
    """(part, root, save) for every WordprocessingML/PresentationML part, including untyped ones such as footnotes."""
    from lxml import etree

    for part in package.iter_parts():
        name = str(part.partname)
        if not name.endswith(".xml") or not re.match(r"/(?:word|ppt)/", name):
            continue
        element = getattr(part, "_element", None)
        if element is not None:
            yield part, element, lambda: None
        else:
            root = etree.fromstring(part.blob, etree.XMLParser(resolve_entities=False, no_network=True))
            def save(part=part, root=root):
                part._blob = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
            yield part, root, save
