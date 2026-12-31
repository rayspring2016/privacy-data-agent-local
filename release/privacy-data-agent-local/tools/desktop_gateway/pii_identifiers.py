"""Checksum-aware identifiers in free text, shared by the gateway and the prompt hook (stdlib only, Python 3.9+).

Complements the engine: spaced, dashed, fullwidth or invisibly split numbers, landlines, bare bank cards,
15-digit ids, credit codes and labelled chat accounts. `deep` adds contextual rules for document text:
addresses, labelled or romanised names, birth months and credentials; `salary` adds pay amounts in sentences.
Reports positions in the original text.
"""
import re
import unicodedata

TOKEN = re.compile(r'PDA_(?:REVIEW_)?[A-F0-9]{16}')
_PROVINCES = {11, 12, 13, 14, 15, 21, 22, 23, 31, 32, 33, 34, 35, 36, 37, 41, 42, 43, 44, 45, 46,
              50, 51, 52, 53, 54, 61, 62, 63, 64, 65, 71, 81, 82, 83}
_CODE = '0123456789ABCDEFGHJKLMNPQRTUWXY'


def _date(year, month, day):
    return 1900 <= int(year) <= 2100 and 1 <= int(month) <= 12 and 1 <= int(day) <= 31


def _resident_id(value):
    digits = re.sub(r'[ -]', '', value)
    if int(digits[:2]) not in _PROVINCES: return False
    if len(digits) == 15: return _date('19' + digits[6:8], digits[8:10], digits[10:12])
    return _date(digits[6:10], digits[10:12], digits[12:14])


def _luhn(value):
    digits = [int(c) for c in re.sub(r'[ -]', '', value)]
    total = sum(digits[-1::-2]) + sum(sum(divmod(2 * d, 10)) for d in digits[-2::-2])
    return 16 <= len(digits) <= 19 and len(set(digits)) > 1 and total % 10 == 0


def _credit_code(value):
    value = value.upper()
    total = sum(_CODE.index(c) * pow(3, i, 31) for i, c in enumerate(value[:17]))
    return value[17] == _CODE[(31 - total % 31) % 31]


def _pay(value):
    return len(re.sub(r'\D', '', value.split('.')[0])) >= 3 or bool(re.search(r'[kKwW万千元¥$]', value))


# (kind, pattern, validator); group 1 when present is the sensitive part.
_RULES = [
    ('id_number', re.compile(r'(?<![\dA-Za-z])[1-9]\d{5}[ -]?\d{4}[ -]?\d{4}[ -]?\d{3}[\dXx](?![\dA-Za-z])'), _resident_id),
    ('id_number', re.compile(r'(?<![\dA-Za-z.])[1-9]\d{14}(?![\dA-Za-z])'), _resident_id),
    ('credit_code', re.compile(r'(?<![\dA-Za-z])[159Yy][1239]\d{6}[0-9A-HJ-NPQRTUWXYa-hj-npqrtuwxy]{10}(?![\dA-Za-z])'), _credit_code),
    ('bank_account', re.compile(r'(?<![\dA-Za-z.])(?:62|4\d|5[1-5])\d{2}(?:[ -]?\d{4}){3}(?:[ -]?\d{1,3})?(?![\dA-Za-z])'), _luhn),
    ('phone', re.compile(r'(?<![\dA-Za-z.])(?:\+?86[ -]?)?1[3-9]\d[ -]?\d{4}[ -]?\d{4}(?!\d)'), None),
    ('phone', re.compile(r'(?<![\d-])(?:\(0\d{2,3}\) ?|0\d{2,3}-)\d{7,8}(?:-\d{1,6})?(?![\d-])'), None),
    ('email', re.compile(r'(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}(?![A-Za-z])'), None),
    ('chat_account', re.compile(r'(?:微信号?|(?<![A-Za-z])(?:wechat|weixin))\s*[:=]\s*([A-Za-z0-9][-_A-Za-z0-9]{4,19})', re.I), None),
    ('chat_account', re.compile(r'(?<![A-Za-z])QQ号?\s*[:=]\s*([1-9]\d{4,11})(?!\d)', re.I), None),
    ('birth_date', re.compile(r'(?:出生于|生于)\s*(\d{4}[-/年.]\d{1,2}[-/月.]\d{1,2}日?)'), None),
    ('birth_date', re.compile(r'(\d{4}[-/年.]\d{1,2}[-/月.]\d{1,2}日?)\s*(?:出生|生(?=[,，。;；\s]|$))'), None),
]

# OCR can split a letter-spaced address into fragments; a whole line segment around "@" is then one address.
_LOOSE_RUN = re.compile(r'[A-Za-z0-9._%+@-]+(?:[ \t]+[A-Za-z0-9._%+@-]+)*')
_JOINED_EMAIL = re.compile(r'[A-Za-z0-9._%+-]@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]')     # OCR may cut the ending
_BROKEN_PREFIX = re.compile(r'[ \t][.@]|@[ \t]')


def _spaced_emails(clean, found):
    for run in _LOOSE_RUN.finditer(clean):
        start, end = run.span()
        while start < end and clean[start] in ' \t.-': start += 1
        while end > start and clean[end - 1] in ' \t.-': end -= 1
        piece = clean[start:end]
        joined = re.sub(r'[ \t]+', '', piece)
        if joined == piece or not _JOINED_EMAIL.search(joined): continue
        inside = [item for item in found if item[0] < end and start < item[1]]
        # An intact address next to ordinary words stays as it is.
        if any(item[2] == 'email' for item in inside) and not _BROKEN_PREFIX.search(piece): continue
        found = [item for item in found if item not in inside] + [(start, end, 'email', joined)]
    return found


_REGION = r'(?:[一-龥]{2,7}?(?:省|自治区|市|区|县|镇|乡|街道|村))'
_ROOM = r'(?:[一-龥\dA-Za-z-]{0,12}?(?:号楼|室|楼|层|单元|栋|幢|座))*'
_NAME_LABEL = (r'(?:姓 *名|联系人|负责人|经办人|审批人|申请人|候选人|收件人|签字|签名|员工|(?<![A-Za-z])(?i:name|contact|candidate))'
               r' *[:=] *')
# Surnames that are also common English words (He, Long, Song, Fan, Pan, Tan, Sun, Ma) are left out.
_PINYIN = ('Wang|Li|Zhang|Liu|Chen|Yang|Huang|Zhao|Wu|Zhou|Xu|Zhu|Hu|Guo|Lin|Gao|Luo|Zheng|Liang|Xie|Tang|Deng|Han|Feng|Cao|'
           'Peng|Zeng|Xiao|Tian|Dong|Yuan|Cai|Jiang|Yu|Ye|Cheng|Wei|Su|Lu|Ding|Ren|Shen|Yao|Zhong|Cui|Liao|Jin|Shi|Jia|Xia|'
           'Qiu|Fang|Hou|Zou|Xiong|Meng|Qin|Bai|Yan|Xue|Yin|Ouyang|Zhuang')
_DEEP = [
    ('credential', re.compile(r'(?<![A-Za-z0-9])(?:sk-[A-Za-z0-9_-]{16,}|AKIA[0-9A-Z]{16}|gh[pousr]_[A-Za-z0-9]{20,}|LTAI[A-Za-z0-9]{12,})'), None),
    ('credential', re.compile(r'(?:(?<![A-Za-z])(?i:password|passwd|pwd)|密码|口令) *[:=] *([^\s\x01,;]{4,64})'), None),
    ('address', re.compile(r'(?:地址|住址|籍贯|户籍|户口所在地) *[:=] *([^\n\x01,，。;；]{4,60})'), None),
    ('address', re.compile(_REGION + r'{0,5}[一-龥\d]{1,8}(?:路|街|大道|巷|弄|胡同) ?\d+ ?[号弄]' + _ROOM), None),
    ('address', re.compile(_REGION + r'{1,5}\d+号' + _ROOM), None),
    ('person', re.compile(_NAME_LABEL + r'([一-龥](?: {1,3}[一-龥]){1,3})(?![一-龥])'), None),
    ('person', re.compile(_NAME_LABEL + r"([A-Z][A-Za-z'-]+(?: [A-Z][A-Za-z'.-]*){0,3})"), None),
    ('person', re.compile(r'(?<![A-Za-z])(?:' + _PINYIN + r') [A-Z][a-z]{1,11}(?![A-Za-z])'), None),
    ('person', re.compile(r'[一-龥]{2,8}[·•](?=\x01)|[一-龥]{2,8}[·•][一-龥]{2,8}'), None),
    ('birth_date', re.compile(r'(?:出生年月日?|出生日期|出生时间|生日) *[:=]? *(\d{4}[-/年.]\d{1,2}月?(?:[-/.]?\d{1,2}日?)?)(?!\d)'), None),
]
_AMOUNT = r'[¥$]? ?\d[\d,]*(?:\.\d+)? ?(?:[kKwW](?![A-Za-z])|万元?|千元?|元)?'
_NOT_PAY = r'(?![\d.,]* ?(?:年|月|日|号|人|名|%|个|次|项|天|岁|级|分|周|季|期|类|种|条|薪|倍|档))'
_SALARY = [
    ('salary', re.compile(r'(?:工资|薪资|月薪|年薪|日薪|时薪|底薪|薪酬|薪水|奖金|年终奖|提成|补贴|津贴|年包|总包|待遇|税前|税后|调薪|涨薪)'
                          r'[^\d\n,，。;；¥$\x01-]{0,10}?(' + _AMOUNT + r'(?: ?[-~至到] ?' + _AMOUNT + r')?)' + _NOT_PAY), _pay),
    ('salary', re.compile(r'\x01 ?元?(?:上|下)?(?:调|涨|升|降|增|减|提高)[^\d\n,，。;；\x01]{0,4}(' + _AMOUNT + ')' + _NOT_PAY), _pay),
    ('salary', re.compile(r'\x01 ?(?:[kK万千元]{1,2})? ?[-~至到] ?(' + _AMOUNT + ')' + _NOT_PAY), _pay),
]


def _normalize(text):
    """Compatibility-normalised text without invisible characters, plus each character's source position."""
    out, origin = [], []
    for index, char in enumerate(text):
        category = unicodedata.category(char)
        if category == 'Cf': continue
        for piece in ('-' if category == 'Pd' or ord(char) == 0x2212 else unicodedata.normalize('NFKC', char)):
            out.append(piece); origin.append(index)
    return ''.join(out), origin


def find(text, deep=False, salary=False):
    """Non-overlapping (start, end, kind, canonical value) in the original text; existing tokens are ignored."""
    text = TOKEN.sub(lambda m: '\x01' * len(m.group()), str(text))
    if not deep and not salary and not re.search(r'\d{3}|[@＠]|微信|wechat|weixin|qq', text, re.I): return []
    clean, origin = _normalize(text)
    found = []
    for kind, pattern, valid in _RULES + (_DEEP if deep else []) + (_SALARY if salary else []):
        for match in pattern.finditer(clean):
            group = 1 if pattern.groups else 0
            value, (start, end) = match.group(group), match.span(group)
            if valid and not valid(value): continue
            while end > start and clean[end - 1] == ' ': end -= 1
            while start < end and clean[start] == ' ': start += 1
            if start == end or any(start < b and a < end for a, b, *_ in found): continue
            value = clean[start:end]
            if kind in {'id_number', 'bank_account'}: value = re.sub(r'[ -]', '', value).upper()
            elif kind == 'phone' and re.match(r'(?:\+?86[ -]?)?1', value): value = re.sub(r'\D', '', value)[-11:]
            elif kind == 'person' and not re.search(r'[A-Za-z]', value): value = value.replace(' ', '')
            found.append((start, end, kind, value))
    if deep and '@' in clean:
        found = _spaced_emails(clean, found)
    if deep:
        # The engine may already have replaced part of a labelled address; cover what is left around its tokens.
        for match in re.finditer(r'(?:地址|住址|籍贯|户籍|户口所在地) *[:=]([^\n,，。;；]*\x01[^\n,，。;；]*)', clean):
            for part in re.finditer(r'[^\x01\s]+', match.group(1)):
                start, end = match.start(1) + part.start(), match.start(1) + part.end()
                if not any(start < b and a < end for a, b, *_ in found):
                    found.append((start, end, 'address', part.group()))
    return [(origin[a], origin[b - 1] + 1, kind, value) for a, b, kind, value in sorted(found)]


def names_in(text, names, lengths):
    """Whether a known name occurs in the text; a set lookup keeps large tables linear."""
    return any(text[i:i + size] in names for size in lengths for i in range(len(text) - size + 1))
