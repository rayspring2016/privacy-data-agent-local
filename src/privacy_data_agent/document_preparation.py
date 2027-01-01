"""Local-only DOCX/PDF text preparation; never publish original containers."""
from dataclasses import dataclass
from io import BytesIO
import re
from collections import Counter
from zipfile import ZipFile
from xml.etree import ElementTree as ET

from privacy_data_agent.anonymizer import AnonymizerState
from privacy_data_agent.models import EntityType, MappingFile
from privacy_data_agent.text_anonymizer import _entity_spans


TOKEN = re.compile(r'PDA_(?:REVIEW_)?[A-F0-9]{16}')
W = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
ERRORS = {'INVALID_DOCUMENT_RULES', 'DOCUMENT_OCR_REQUIRED', 'DOCUMENT_EMPTY',
          'DOCUMENT_UNSUPPORTED', 'DOCUMENT_ENCRYPTED', 'DOCUMENT_INVALID', 'DOCUMENT_AUDIT_FAILED'}
LABELED = (
    (re.compile(r'(?:银行卡号|银行账号|银行账户|收款账号)\s*[:：=]\s*([\d -]{8,32})'), EntityType.BANK_ACCOUNT),
    (re.compile(r'(?:工号|员工编号|客户编号)\s*[:：=]\s*([A-Za-z0-9_-]+)'), EntityType.EMPLOYEE_ID),
    (re.compile(r'(?:工资|薪资|月薪|年薪|奖金|提成|薪酬)\s*[:：=]\s*([￥¥$]?\s*\d[\d,]*(?:\.\d+)?\s*(?:万元|元|万)?)'), EntityType.SALARY),
    (re.compile(r'(?:客户名称|公司名称|企业名称|客户)\s*[:：=]\s*([^\s；;，,。\n]{2,80})'), EntityType.CUSTOMER),
    (re.compile(r'(?:家庭住址|身份证地址|住址)\s*[:：=]\s*([^；;\n]{2,120})'), EntityType.CUSTOMER),
    (re.compile(r'(?:出生日期|生日|入职日期|离职日期)\s*[:：=]\s*(\d{4}[-/年.]\d{1,2}[-/月.]\d{1,2}日?)'), EntityType.EMPLOYEE_ID),
)


@dataclass
class PreparedDocument:
    text: str
    mapping: MappingFile
    rules: dict
    review_count: int


def validate_document_rules(rules=None):
    rules = {'mode': 'auto', 'terms': []} if rules is None else rules
    if (type(rules) is not dict or set(rules) - {'mode', 'terms'}
            or rules.get('mode') not in {'auto', 'custom', 'combined'}):
        raise ValueError('INVALID_DOCUMENT_RULES')
    terms = rules.get('terms', [])
    if (type(terms) is not list or len(terms) > 200 or any(
            type(term) is not str or not term.strip() or len(term) > 200
            or any(ord(char) < 32 for char in term) or 'PDA_' in term for term in terms)):
        raise ValueError('INVALID_DOCUMENT_RULES')
    terms = list(dict.fromkeys(term.strip() for term in terms))
    if (rules['mode'] == 'auto' and terms) or (rules['mode'] != 'auto' and not terms):
        raise ValueError('INVALID_DOCUMENT_RULES')
    return {'mode': rules['mode'], 'terms': terms}


def _ocr_pdf_page(page):
    """Preserve native text and OCR displayed image regions entirely locally."""
    try:
        from privacy_data_agent.local_ocr import ocr_image
        import fitz
        parts = [page.get_text('text', sort=True).strip()]
        for block in page.get_text('dict')['blocks']:
            if block['type'] != 1:
                continue
            region = fitz.Rect(block['bbox']) & page.rect
            if region.is_empty:
                raise ValueError('DOCUMENT_OCR_REQUIRED')
            image = page.get_pixmap(dpi=150, clip=region, colorspace=fitz.csRGB, alpha=False)
            parts.append(ocr_image(image.tobytes('png')))
        text = '\n'.join(part for part in parts if part).strip()
        if not text:
            raise ValueError('DOCUMENT_OCR_REQUIRED')
        return text
    except Exception:
        raise ValueError('DOCUMENT_OCR_REQUIRED') from None


def extract_document_text(content, suffix):
    try:
        if suffix == '.docx':
            with ZipFile(BytesIO(content)) as archive:
                names = archive.namelist()
                if any(name.startswith('word/embeddings/') for name in names):
                    raise ValueError('DOCUMENT_OCR_REQUIRED')
                parts = ['word/document.xml'] + sorted(name for name in names if re.fullmatch(
                    r'word/(?:header\d+|footer\d+|footnotes|endnotes|comments)\.xml', name))
                output = []
                for part in parts:
                    root = ET.fromstring(archive.read(part))
                    for node in root.iter():
                        if node.tag == W + 'p': output.append('\n')
                        elif node.tag in {W + 't', W + 'delText'}: output.append(node.text or '')
                        elif node.tag in {W + 'br', W + 'cr'}: output.append('\n')
                        elif node.tag == W + 'tab': output.append('\t')
                for name in names:
                    if not name.startswith('word/media/') or name.endswith('/'):
                        continue
                    try:
                        import fitz
                        with fitz.open(stream=archive.read(name)) as image:
                            with fitz.open(stream=image.convert_to_pdf(), filetype='pdf') as rendered:
                                output.append('\n' + _ocr_pdf_page(rendered[0]))
                    except Exception:
                        raise ValueError('DOCUMENT_OCR_REQUIRED') from None
                text = ''.join(output).strip()
        elif suffix == '.pdf':
            import fitz
            with fitz.open(stream=content, filetype='pdf') as document:
                if document.needs_pass: raise ValueError('DOCUMENT_ENCRYPTED')
                pages = []
                for page in document:
                    if page.get_images(full=True) or any(block['type'] == 1 for block in page.get_text('dict')['blocks']):
                        pages.append(_ocr_pdf_page(page))
                    else:
                        pages.append(page.get_text('text', sort=True).strip())
                text = '\n\n'.join(pages).strip()
        else:
            raise ValueError('DOCUMENT_UNSUPPORTED')
        if not text: raise ValueError('DOCUMENT_EMPTY')
        return text
    except Exception as error:
        if type(error) is ValueError and error.args and error.args[0] in ERRORS: raise
        raise ValueError('DOCUMENT_INVALID') from None


def _automatic_spans(text, mask_salary=True):
    # Tokens must be opaque even to the detector (hex letters can resemble IDs).
    clear = TOKEN.sub(lambda match: ' ' * len(match.group()), text)
    spans = list(_entity_spans(clear))
    offset = 0
    for line in clear.splitlines(keepends=True):
        spans.extend((start + offset, end + offset, kind, value)
                     for start, end, kind, value in _entity_spans(line))
        offset += len(line)
    spans = list(dict.fromkeys(span for span in spans if not (
        span[2] == EntityType.EMPLOYEE and span[3] in {'文本框', '页眉', '页脚'})))
    for pattern, kind in LABELED:
        if kind == EntityType.SALARY and not mask_salary: continue
        for match in pattern.finditer(clear):
            start, end = match.span(1)
            raw = match.group(1)
            value = raw.strip()
            if not value or (kind == EntityType.BANK_ACCOUNT and not any(c.isdigit() for c in value)):
                continue
            start += len(raw) - len(raw.lstrip())
            spans.append((start, start + len(value), kind, value))
    return spans


MAX_PASSES = 64


def prepare_document_text(content, suffix, rules=None, seed_mapping=None, mask_salary=True):
    rules = validate_document_rules(rules)
    text = extract_document_text(content, suffix.lower())
    state = AnonymizerState(seed_mapping=seed_mapping)
    candidates = _automatic_spans(text, mask_salary) if rules['mode'] != 'custom' else []
    known = {}
    if rules['mode'] != 'custom':
        for entry in state.entries:
            if entry.entity_type == EntityType.SALARY:
                continue  # A previous salary amount must not mask an unrelated quantity.
            if (entry.original and not TOKEN.search(entry.original)
                    and any(start == 0 and end == len(entry.original) and kind == entry.entity_type
                            for start, end, kind, _ in _automatic_spans(entry.original, mask_salary))):
                known.setdefault(entry.original, set()).add(entry.token)
        # Reuse prior identities only where the original has a unique token.
        for original in known:
            for match in re.finditer(re.escape(original), text):
                candidates.append((*match.span(), None, original))
    # A name recognised once in this document is replaced everywhere it appears.
    mentioned = {original for _, _, kind, original in candidates
                 if kind == EntityType.EMPLOYEE and len(original) >= 2 and not TOKEN.search(original)}
    for original in mentioned:
        candidates += [(*match.span(), EntityType.EMPLOYEE, original) for match in re.finditer(re.escape(original), text)]
    for term in rules['terms']:
        for match in re.finditer(re.escape(term), text):
            candidates.append((*match.span(), EntityType.CUSTOMER, term))
    prepared, reviews = text, set()
    # Each pass tokenises what the previous pass exposed; run until nothing new is found.
    # (A fixed 4 passes failed the final audit on paragraphs with many label words.)
    for attempt in range(MAX_PASSES):
        if attempt:
            text = prepared
            candidates = _automatic_spans(text, mask_salary) if rules['mode'] != 'custom' else []
            if not candidates:
                break
        accepted = []
        for start, end, kind, original in sorted(candidates, key=lambda item: (item[0], -(item[1] - item[0]))):
            if accepted and start < accepted[-1][1]: continue
            accepted.append((start, end, kind, original))
        output, cursor = [], 0
        for start, end, kind, original in accepted:
            tokens = known.get(original, set())
            if len(tokens) == 1:
                token = next(iter(tokens))
            else:
                kind = kind or EntityType.EMPLOYEE
                key = 'unverified:document:' + original if kind == EntityType.EMPLOYEE else None
                token = state.token_for(kind, original, identity_key=key)
                if key: reviews.add(token)
            output.extend([text[cursor:start], token]); cursor = end
        output.append(text[cursor:]); prepared = ''.join(output)
    audit_document_text(prepared, rules, mask_salary)
    return PreparedDocument(prepared, state.to_mapping_file(), rules, len(reviews))


def audit_document_text(text, rules=None, mask_salary=True):
    rules = validate_document_rules(rules)
    clear = TOKEN.sub(lambda match: ' ' * len(match.group()), text)
    counts = Counter({'custom_term': sum(term in clear for term in rules['terms'])})
    if rules['mode'] != 'custom':
        counts.update(str(kind) for _, _, kind, _ in _automatic_spans(clear, mask_salary))
    counts = {kind: count for kind, count in counts.items() if count}
    if counts:
        error = ValueError('DOCUMENT_AUDIT_FAILED')
        error.diagnostics = counts
        raise error
