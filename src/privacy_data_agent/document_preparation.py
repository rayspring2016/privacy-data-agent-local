"""Local-only DOCX/PDF text preparation; never publish original containers."""
from dataclasses import dataclass
from io import BytesIO
import re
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


def extract_document_text(content, suffix):
    try:
        if suffix == '.docx':
            with ZipFile(BytesIO(content)) as archive:
                names = archive.namelist()
                if any(name.startswith(('word/media/', 'word/embeddings/')) for name in names):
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
                text = ''.join(output).strip()
        elif suffix == '.pdf':
            import fitz
            with fitz.open(stream=content, filetype='pdf') as document:
                if document.needs_pass: raise ValueError('DOCUMENT_ENCRYPTED')
                pages = []
                for page in document:
                    if page.get_images(full=True) or any(block['type'] == 1 for block in page.get_text('dict')['blocks']):
                        raise ValueError('DOCUMENT_OCR_REQUIRED')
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
    spans = [span for span in _entity_spans(clear) if not (
        span[2] == EntityType.EMPLOYEE and span[3] in {'文本框', '页眉', '页脚'})]
    for pattern, kind in LABELED:
        if kind == EntityType.SALARY and not mask_salary: continue
        for match in pattern.finditer(clear):
            start, end = match.span(1)
            value = match.group(1).strip()
            spans.append((start, start + len(value), kind, value))
    return spans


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
            if entry.original and not TOKEN.search(entry.original):
                known.setdefault(entry.original, set()).add(entry.token)
        # Reuse prior identities only where the original has a unique token.
        for original in known:
            for match in re.finditer(re.escape(original), text):
                candidates.append((*match.span(), None, original))
    for term in rules['terms']:
        for match in re.finditer(re.escape(term), text):
            candidates.append((*match.span(), EntityType.CUSTOMER, term))
    accepted = []
    for start, end, kind, original in sorted(candidates, key=lambda item: (item[0], -(item[1] - item[0]))):
        if accepted and start < accepted[-1][1]: continue
        accepted.append((start, end, kind, original))
    output, cursor, reviews = [], 0, set()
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
    clear = TOKEN.sub(' ', text)
    if any(term in clear for term in rules['terms']): raise ValueError('DOCUMENT_AUDIT_FAILED')
    if rules['mode'] != 'custom' and _automatic_spans(clear, mask_salary):
        raise ValueError('DOCUMENT_AUDIT_FAILED')
