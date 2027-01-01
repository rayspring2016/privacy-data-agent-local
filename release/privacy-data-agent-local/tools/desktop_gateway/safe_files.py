#!/usr/bin/env python3
"""Trusted file preparation and whole-process isolated AI launchers (macOS)."""
from __future__ import annotations

import argparse
import csv
from decimal import Decimal
from datetime import datetime
import fcntl
import hashlib
import io
import importlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unicodedata
import zipfile
from uuid import uuid4

ROOT = Path(__file__).resolve().parent
ENGINE = ROOT / 'runtime' / 'v1.16.1'
sys.path.insert(0, str(ENGINE / 'src'))
if str(ROOT) not in sys.path: sys.path.insert(1, str(ROOT))
import pii_identifiers
pii_identifiers = importlib.reload(pii_identifiers)
from privacy_data_agent.anonymizer import anonymize_dataframe
from privacy_data_agent.detectors import detect_column_entity_type, detect_optional_column_entity_type
from privacy_data_agent import identity_store
# The long-lived broker already reloads this module after reviewed updates.
UnifiedIdentityStore = importlib.reload(identity_store).UnifiedIdentityStore
from privacy_data_agent.models import MappingFile
from privacy_data_agent.person_identity import is_identity_placeholder

VERSION = '1.16.1'
DEFAULT_STATE = Path.home() / '.local' / 'share' / 'ai-file-privacy'
# Keep the default page size in the hot-reloadable safety module so a long-lived
# MCP broker picks up the token-saving bound on its next call.
READ_PREPARED_DEFAULT_LIMIT = 50
PYTHON = sys.executable
NODE = shutil.which('node') or '/opt/homebrew/bin/node'
CODEX = str(Path(shutil.which('codex') or str(Path.home() / '.npm-global/bin/codex')).resolve().parents[1])
CLAUDE = str(Path(shutil.which('claude') or str(Path.home() / '.local/bin/claude')).resolve())
SRT = ROOT / 'vendor' / 'node_modules' / '@anthropic-ai' / 'sandbox-runtime' / 'dist' / 'cli.js'
HIDDEN = '[本地已隐藏]'
NUMERIC = {'金额', '数量', '销售额', '合同金额', '回款金额', '单价', '比例', '人数', 'amount', 'quantity', 'count', 'rate', 'price'}
TOKEN = re.compile(r'PDA_(?:REVIEW_)?[A-F0-9]{16}')
POLICY_FIELDS = ('salary', 'payroll_period', 'salary_labels', 'business_context')
FILE_POLICY_PATH = ROOT / 'file-policies.json'
PERIOD_HEADERS = {
    'payroll_year': {'年份', '年度', '年', '所属年份', '所属年度', '薪资年份', '薪资年度', '工资年度', 'year'},
    'payroll_month': {'月份', '月', '所属月份', '薪资月份', '工资月份', '计薪月份', '薪酬月份', 'month'},
    'payroll_period': {'年月', '所属年月', '薪资年月', '薪资所属年月', '工资年月', '工资所属年月',
                       '计薪年月', '薪酬所属年月', '薪资期间', '工资期间', 'payroll_period'},
}
PERIOD_LABELS = {'payroll_year': '所属年份', 'payroll_month': '所属月份', 'payroll_period': '薪资所属年月'}
SALARY_LABELS = {
    '预测成本', '预计成本', '预估成本', '预计优化成本', '预计补偿成本', '预测优化成本',
    'n+1', '测算n+1', '预计n+1',
    '工资', '薪资', '薪酬', '基本工资', '岗位工资', '固定工资', '标准工资', '工资标准', '计薪工资',
    '应发工资', '实发工资', '税前工资', '税后工资', '应发合计', '实发合计', '应发总额', '实发总额',
    '应付工资', '实付工资', '工资总额', '薪资总额', '薪酬总额', '月薪', '年薪', '底薪',
    '绩效工资', '绩效奖金', '奖金', '年终奖', '提成', '佣金', '加班工资', '加班费',
    '补贴', '津贴', '餐补', '交通补贴', '通讯补贴', '住房补贴', '高温补贴', '岗位补贴', '其他补贴',
    '社保', '公积金', '社保公积金', '社保基数', '公积金基数', '五险一金',
    '单位社保', '公司社保', '企业社保', '个人社保', '单位公积金', '公司公积金', '个人公积金',
    '单位承担社保', '单位承担公积金', '单位社保公积金', '个人社保公积金', '个人所得税', '个税',
    '扣款', '其他扣款', '补发工资', '补发', '扣发', '人力成本', '人工成本', '总人工成本',
    '公司总成本', '公司总人工成本', '公司人工成本', '公司成本合计', '总用工成本',
    'salary', 'wage', 'compensation', 'bonus',
}
FINANCIAL_TERMS = ('公司','企业','单位','个人','当月','本月','实际','应发','实发','应付','实付',
                   '工资','薪资','薪酬','奖金','年终奖','提成','佣金','社保','社会保险','公积金',
                   '基数','缴费','缴纳','承担','部分','金额','合计','总额','总','支出','费用','成本',
                   '人力','人工','用工','所得税','个税','税前','税后','税','补贴','津贴','福利',
                   '计提','补发','扣款','扣除','加班费','加班','元','含','不含','的','及','和')

BUSINESS_CONTEXT_LABELS = {
    '岗位', '岗位名称', '职位', '职位名称', '职务', '职级',
    '工作职责', '岗位职责', '职责', '价值产出', '工作产出', '交付物',
    '优化原因', '调整原因', '本次调整原因', '优化方式', '调整类型',
    '效率数据', '评估依据', '具体事例', '评估依据／具体事例',
    '绩效', '绩效评价', '年度绩效', '入职时间', '入职日期', '司龄', '年龄',
    '交接安排', '承接安排', '转岗原因', '转岗安排', '审批状态', '沟通状态',
    '优化理由', '优化依据', '评估意见', '调整建议', '优化建议', '说明', '备注',
    '是否优化', '人员状态', '优化时间', '调整时间', '预计离职时间', '拟离职时间',
}

FEEDBACK_HEADERS = {
    '18、请写出一个他/她最值得保留的具体行为。',
    '19、请写出一个最值得改进的具体行为，并尽量描述发生场景。',
}


def business_context_label(header):
    label = str(header).strip()
    if label in BUSINESS_CONTEXT_LABELS or re.fullmatch(
            r'(?:\d{2}|\d{4})年?(?:年度|H[12]|Q[1-4]|上半年|下半年)?绩效', label, re.I):
        return label
    return None


def table_context_policy(path, policy):
    if not isinstance(path, str) or not Path(path).is_absolute():
        raise ValueError('INVALID_DOCUMENT_RULES')
    try:
        raw = source_snapshot(resolve_system_alias(Path(path)))
        if len(raw) > 1024:
            raise ValueError('INVALID_DOCUMENT_RULES')
        profile = json.loads(raw.decode('utf-8-sig'))
    except Exception:
        raise ValueError('INVALID_DOCUMENT_RULES') from None
    if profile != {'table_profile': 'hr_business_context'}:
        raise ValueError('INVALID_DOCUMENT_RULES')
    return validate_policy({**policy, 'business_context': 'keep'})


def identifier_spans(text, mask_salary):
    """Identifiers the engine's patterns miss, as engine-style spans with a canonical original."""
    from privacy_data_agent.models import EntityType
    kinds = {'id_number': EntityType.ID_NUMBER, 'bank_account': EntityType.BANK_ACCOUNT, 'phone': EntityType.PHONE,
             'email': EntityType.EMAIL, 'person': EntityType.EMPLOYEE, 'salary': EntityType.SALARY}
    return [(start, end, kinds.get(kind, EntityType.CUSTOMER), value)
            for start, end, kind, value in pii_identifiers.find(text, deep=True, salary=mask_salary)]


def mask_missed_identifiers(text, mapping, mask_salary):
    """Second pass over engine output; repeats because one replacement can expose the next match."""
    from privacy_data_agent.anonymizer import AnonymizerState
    from privacy_data_agent.models import EntityType
    registry = AnonymizerState(seed_mapping=mapping)
    for _ in range(8):
        spans = identifier_spans(text, mask_salary)
        if not spans: break
        parts, cursor = [], 0
        for start, end, kind, original in spans:
            key = 'unverified:document:' + original if kind == EntityType.EMPLOYEE else None
            parts.extend([text[cursor:start], registry.token_for(kind, original, identity_key=key)]); cursor = end
        text = ''.join(parts) + text[cursor:]
    return text, registry.to_mapping_file()


def business_context_spans(text, mask_salary):
    from privacy_data_agent.document_preparation import _automatic_spans
    from privacy_data_agent.models import EntityType
    return [span for span in _automatic_spans(text, mask_salary)
            if not (span[2] == EntityType.EMPLOYEE and text[max(0, span[0]-1):span[0]+1] == '每周')
            ] + identifier_spans(text, mask_salary)


def audit_business_context(text, mask_salary):
    if business_context_spans(text, mask_salary):
        raise ValueError('PREPARED_VALUE_INVALID')


def prepare_business_context(value, state, mask_salary, aliases):
    from privacy_data_agent.models import EntityType
    text = str(value)
    if not text.strip() or text == HIDDEN or TOKEN.fullmatch(text):
        return text
    known = {}
    for entry in state.entries:
        if (entry.entity_type not in {EntityType.SALARY, EntityType.JOB_TITLE, EntityType.WORKSHEET}
                and entry.original in aliases and not TOKEN.search(entry.original)):
            known.setdefault(entry.original, set()).add(entry.token)
    candidates = [(start, end, kind, original) for start, end, kind, original
                  in business_context_spans(text, mask_salary)]
    clear = TOKEN.sub(lambda match: ' ' * len(match.group()), text)
    for original in known:
        candidates.extend((*match.span(), None, original)
                          for match in re.finditer(re.escape(original), clear))
    prepared = text
    for attempt in range(4):
        if attempt:
            text = prepared
            candidates = business_context_spans(text, mask_salary)
            if not candidates:
                break
        parts, cursor = [], 0
        for start, end, kind, original in sorted(candidates, key=lambda item: (item[0], -(item[1] - item[0]))):
            if start < cursor:
                continue
            tokens = known.get(original, set())
            token = next(iter(tokens)) if len(tokens) == 1 else state.token_for(
                kind or EntityType.EMPLOYEE, original,
                identity_key='unverified:table-context:' + original
                if kind in {None, EntityType.EMPLOYEE} else None)
            parts.extend([text[cursor:start], token])
            cursor = end
        parts.append(text[cursor:])
        prepared = ''.join(parts)
    audit_business_context(prepared, mask_salary)
    return prepared


def financial_label(header):
    text = str(header).strip().lower()
    if text in SALARY_LABELS:
        return text
    pattern = '(?:' + '|'.join(re.escape(term) for term in sorted(FINANCIAL_TERMS, key=len, reverse=True)) + r'|[\s（）()＋+_\-/])+'
    if (len(text) <= 80 and re.search(r'工资|薪资|薪酬|奖金|社保|公积金|成本|支出|费用|税|补贴|津贴', text)
            and re.fullmatch(pattern, text)):
        return text
    return None


def business_number_label(header):
    text = str(header).strip().lower()
    if text in NUMERIC:
        return text
    unit = r'(?:[（(](?:元|万元|亿元)[）)])?'
    if re.fullmatch(r'(?:19|20|21)\d{2}年?' + unit, text):
        return text
    prefix = r'(?:(?:求和项[:：])|销售中心|销售|参与|部门|中心|全年|年度|累计|实际|总)*'
    metric = r'(?:(?:回款|合同|收款|签约)(?:总金额|金额|总额|额)?|金额|人数|数量|占比|比例|费用率)'
    if re.fullmatch(prefix + metric + r'(?:合计|汇总|总计)?' + unit, text):
        return text
    return None


def business_metric_value(value):
    text = str(value).strip().lower()
    if text in {'合计', '总计'} or financial_label(text):
        return text
    return text if business_number_label(text) and not re.search(r'\d', text) else HIDDEN


# A column nobody could name keeps its figures, dates and fixed choices, cell by cell. Anything else in it,
# a name or a department included, stays hidden.
_FIGURE = re.compile(r'[¥￥$]?\s*[-+]?\d[\d,]*(?:\.\d+)?\s*(?:%|‰|元|万元?|亿元?|千元?|[kKwW]|人|次|天|月|年|分|倍|个|件|单|小时)?'
                     r'|\d{1,6}\s*[-~至]\s*\d{1,6}\s*(?:%|元|万元?|千元?|[kKwW]|人|天|年|分)?')
_DATE = re.compile(r'(?:19|20)\d\d\s*[-/.年]\s*\d{1,2}(?:\s*[-/.月]\s*\d{1,2}日?)?月?(?: \d\d:\d\d(?::\d\d)?)?'
                   r'|\d{1,2}月(?:\d{1,2}日)?|(?:19|20)\d\d年')
_CHOICE = re.compile(r'是|否|有|无|男|女|[ABCDS][+-]?|优秀?|良好?|中|差|合格|不合格|待改进|达标|未达标|在职|离职|试用期?|正式|实习|'
                     r'苏州|上海|北京|深圳|[PMTL]\d{1,2}(?:-\d)?|Q[1-4]|H[12]|第?[一二三四1-4]季度|合计|小计|总计|平均|[-—/]+|True|False')
# Columns that identify a person by number stay hidden whatever their cells look like.
_IDENTIFYING_HEADER = re.compile(r'号|编码|账户|账号|银行卡|证件|身份证|护照|电话|手机|邮箱|微信|QQ|(?<![A-Za-z])id(?![A-Za-z])|code|'
                                 r'出生|生日|birth|地址|住址|籍贯|户籍|(?<![A-Za-z])(?:dob|no)(?![A-Za-z])|'
                                 r'(?:staff|emp(?:loyee)?)[ _]*(?:no|num)', re.I)
_DEPARTMENT_LIKE = re.compile(r'[一-龥A-Za-z]{2,}(?:部|中心|事业部|团队|组|公司|集团|院)(?![门类])')
_PERSON_LIKE = re.compile(r'(?!周期|周末|高温|高管|高级|高薪|任务|任职|任期|程度|苏州|黄金|何时|董事|叶子|林业|方案)'
                          r'[王李张刘陈杨黄赵吴周徐孙朱胡郭林何高罗郑梁谢宋唐韩冯邓曹彭曾肖萧董袁潘蒋蔡杜叶程苏魏吕丁任沈姚卢姜崔钟谭陆汪范'
                          r'廖贾夏韦邹孟熊秦邱薛侯顾郝龚邵戴][一-龥]{1,2}')


# Further surnames. Many of them also start ordinary column names (“金额”“时间”), so words that
# read as business terms are not taken for names.
_MORE_PERSON = re.compile(
    r'(?:马|于|许|傅|余|石|方|江|白|金|田|史|毛|康|尹|黎|易|常|武|乔|贺|赖|文|庞|万|段|汤|孔|钱|龙|严|温|童|倪|安|纪|费|颜|宁|'
    r'季|盛|牛|霍|曲|陶|雷|蓝|席|单|祝|向|古|毕|俞|邢|伍|殷|葛|鲁|莫|付|关|包|穆|凌|欧|聂|翁|章|涂|虞|柯|卞|靳|苗|冷|岳|'
    r'戚|舒|明|甘|解|柳|连|艾|齐|郁|翟|闵|晏|左|卓|冉|屠|卜|刁|华|鲍|牟|岑|芮|荣|阮|匡|吉|佟|权|祁|庄|冼|强)[一-龥]{1,2}')
_BUSINESS_CHARS = frozenset('额数率费款间期案式型类态况注项部组级岗职薪补贴奖扣税量值计价表号码编别位')
_BUSINESS_WORDS = re.compile(
    r'时长|应发|应付|应收|万元|全年|全勤|安全|安排|关系|关联|文件|明细|费用|成本|成长|完成|能力|解决|通讯|方向|常用|权重|单据|单独|'
    r'连续|向上|向下|解释|包干|包含|终端|段落|华东|华北|华南|华中|江苏|宁波|常州|武汉|齐套|白班|田野|金融|龙虎|文化|文档|'
    r'明天|明年|毕业|付现|关键|章节|曲线|舒适|易耗|强制|古典|左右|卓越|吉祥|康复|汤补|雷达|蓝领|冷热|季度|季末|季初|温度|温馨|包装|包车|石化|石油|解约|单休|纪律|安置|安保|毛利|毛重|金牌|金库|金卡|龙头|白领|白天|白名单|许可|方法|方面|方差|付出|连锁|钱包|严重|严格|易错|易用|关账|江北|江南|文员|文秘|马上|于是|余下|史料|安徽|江西|吉林|甘肃|宁夏|石家庄|温州|金华|关闭|华为|吉利')


def person_like(text):
    """Whether these words alone could be somebody's name."""
    if _PERSON_LIKE.fullmatch(text):
        return True
    return bool(_MORE_PERSON.fullmatch(text) and not set(text[1:]) & _BUSINESS_CHARS and not _BUSINESS_WORDS.search(text))


def open_value(value, known=frozenset()):
    text = str(value).strip()
    if not text:
        return ''
    if text in known or max(map(len, re.findall(r'\d+', text.replace(',', ''))), default=0) >= 11:
        return HIDDEN
    if pii_identifiers.find(text):
        return HIDDEN
    if _FIGURE.fullmatch(text) or _DATE.fullmatch(text) or _CHOICE.fullmatch(text):
        return text
    return text if business_metric_value(text) != HIDDEN else HIDDEN


# "部门不脱敏" opens columns that ARE a department field. "团队成员" or "部门经理" hold people and stay closed.
DEPARTMENT_HEADER = re.compile(r'(?:员工|客户)?(?:所属|归属|所在|直属|上级|[一二三四五]级)*'
                               r'(?:部门|组织|中心|组别|小组|团队|事业部|大区|区域|科室|业务线)(?:名称)?\d?')


def open_department(value, people=frozenset()):
    text = str(value).strip()
    if not text:
        return ''
    person = person_like(text) and not re.search(r'[部组处科室院]$|中心$', text)
    if len(text) > 60 or person or pii_identifiers.find(text) or any(name in text for name in people):
        return HIDDEN
    return text


_POSITION_MARK = re.compile(r'^列([A-Z]{1,3})·')
_POSITION_NOTE = re.compile(r'（[A-Z]{1,3}列）$')


def plain_header(name):
    """The column name as written in the file, without the mark that told repeats apart."""
    return _POSITION_MARK.sub('', str(name))


def position_note(name):
    found = _POSITION_MARK.match(str(name))
    return f'（{found[1]}列）' if found else ''


def open_label(header, known=frozenset(), departments=False):
    """A column name the model may see: never one that could be a person or a department."""
    text = str(header).strip()
    if (not text or len(text) > 40 or text.startswith('__') or pii_identifiers.find(text, deep=True)
            or not departments and _DEPARTMENT_LIKE.search(text) or person_like(text)
            or any(name == text or len(name) >= 3 and name in text for name in known)):
        return None
    return text


def validate_policy(policy):
    if type(policy) is not dict or set(policy) - {*POLICY_FIELDS, 'department'}:
        raise ValueError('INVALID_POLICY')
    shown = 'keep' if policy.get('salary', 'keep') == 'keep' else 'mask'
    result = {key: policy.get(key, 'mask' if key == 'business_context' else shown) for key in POLICY_FIELDS}
    if any(type(value) is not str or value not in {'mask', 'keep'} for value in result.values()):
        raise ValueError('INVALID_POLICY')
    department = policy.get('department', 'mask')
    if department not in ('mask', 'keep'):
        raise ValueError('INVALID_POLICY')
    result['department'] = department
    return result


def _column_label(value):
    # Match headers regardless of width, case and stray whitespace (incl. in-word breaks).
    return re.sub(r'\s+', '', unicodedata.normalize('NFKC', str(value))).casefold()


def _column_letter(number):
    letters = ''
    while number:
        number, rest = divmod(number - 1, 26)
        letters = chr(65 + rest) + letters
    return letters


def _column_selector(item):
    """Canonical (sheet, by, value) for one user selector; anything unclear is rejected."""
    if type(item) is str:
        item = {'header': item}
    if type(item) is not dict or not item or set(item) - {'sheet', 'header', 'letter', 'index'}:
        raise ValueError('INVALID_COLUMN_RULES')
    chosen = [key for key in ('header', 'letter', 'index') if key in item]
    sheet = item.get('sheet')
    if len(chosen) != 1 or (sheet is not None and (type(sheet) is not str or not sheet.strip())):
        raise ValueError('INVALID_COLUMN_RULES')
    by, value = chosen[0], item[chosen[0]]
    if by == 'header':
        if type(value) is not str or not _column_label(value):
            raise ValueError('INVALID_COLUMN_RULES')
        value = _column_label(value)
    elif by == 'letter':
        if type(value) is not str or not re.fullmatch(r'[A-Za-z]{1,3}', value):
            raise ValueError('INVALID_COLUMN_RULES')
        value = value.upper()
    elif type(value) is not int or value < 1:
        raise ValueError('INVALID_COLUMN_RULES')
    return (sheet.strip() if sheet else None, by, value)


def validate_column_rules(rules):
    """Return None (no column rules) or the user-facing rules plus parsed selectors."""
    if rules is None:
        return None
    if type(rules) is not dict or set(rules) - {'mask', 'keep', 'identity', 'others'}:
        raise ValueError('INVALID_COLUMN_RULES')
    others = rules.get('others', 'auto')
    if type(others) is not str or others not in {'auto', 'keep', 'mask'}:
        raise ValueError('INVALID_COLUMN_RULES')
    echo, parsed, id_authority = {'others': others}, {}, set()
    feedback_selectors = set()
    for action in ('mask', 'keep', 'identity'):
        items = rules.get(action, [])
        if type(items) is not list or len(items) > 200:
            raise ValueError('INVALID_COLUMN_RULES')
        echo[action] = items
        parsed[action] = []
        for item in items:
            sanitize = item.get('sanitize') if type(item) is dict else None
            authority = item.get('authority') if type(item) is dict else None
            if sanitize is not None:
                if action != 'keep' or sanitize != 'questionnaire_feedback' or authority is not None:
                    raise ValueError('INVALID_COLUMN_RULES')
                selector = _column_selector({key: value for key, value in item.items() if key != 'sanitize'})
                if selector[1] != 'header' or selector[2] not in {_column_label(header) for header in FEEDBACK_HEADERS}:
                    raise ValueError('INVALID_COLUMN_RULES')
                feedback_selectors.add(selector)
            elif authority is not None:
                if action != 'identity' or authority != 'employee_id':
                    raise ValueError('INVALID_COLUMN_RULES')
                selector = _column_selector({key: value for key, value in item.items() if key != 'authority'})
                id_authority.add(selector)
            else:
                selector = _column_selector(item)
            parsed[action].append(selector)
    if not any(parsed.values()):
        raise ValueError('INVALID_COLUMN_RULES')
    return {'echo': echo, 'parsed': parsed, 'id_authority': id_authority, 'feedback_selectors': feedback_selectors}


IDENTITY_SEPARATORS = r'\s()（）\[\]【】/\\,，、;；:：|+＋\-_—–'
IDENTITY_ID = re.compile(r'(?=[A-Za-z0-9]*\d)[A-Za-z0-9]{1,20}')
IDENTITY_NAME = re.compile(r'[\u4e00-\u9fff]+(?:·[\u4e00-\u9fff]+)*\d*|[A-Za-z]{2,30}')


def parse_identity_cell(text):
    """Split a "姓名 + 工号" cell into groups of one name and one employee id.

    Returns None for blanks/placeholders (left as is), otherwise a list of groups
    ({'name': span, 'id': span}); a single name-only or id-only cell is one group with one key. Several people
    in one cell are accepted only when every group is a complete name+id pair in the same order. Any other
    shape raises ValueError: an identity is never guessed from an ambiguous cell."""
    if not text.strip() or is_identity_placeholder(text.strip()):
        return None
    english = re.fullmatch(r'\s*([A-Za-z]+(?: [A-Za-z]+)+)(?:\s*[（(]\s*([A-Za-z0-9]{1,20})\s*[）)])?\s*', text)
    if english and len(english[1]) <= 80:
        group = {'name': (*english.span(1), english[1])}
        if english[2]:
            if not IDENTITY_ID.fullmatch(english[2]):
                raise ValueError('COLUMN_IDENTITY_UNPARSEABLE')
            group['id'] = (*english.span(2), english[2])
        return [group]
    joined = re.fullmatch(r'\s*([0-9]{1,20})([\u4e00-\u9fff]+(?:·[\u4e00-\u9fff]+)*\d*)\s*', text)
    if joined and 2 <= len(joined[2]) <= 12:
        return [{'id': (*joined.span(1), joined[1]), 'name': (*joined.span(2), joined[2])}]
    parts = []
    for part in re.finditer(r'[^' + IDENTITY_SEPARATORS + r']+', text):
        value = part.group()
        decimal_id = re.fullmatch(r'([0-9]{1,20})(\.0+)', value)
        if decimal_id:
            parts.append(('id', (part.start(), part.start() + len(decimal_id[1]), decimal_id[1])))
            continue
        if IDENTITY_ID.fullmatch(value):
            kind = 'id'
        elif IDENTITY_NAME.fullmatch(value) and 2 <= len(value) <= 12:
            kind = 'name'
        else:
            raise ValueError('COLUMN_IDENTITY_UNPARSEABLE')
        parts.append((kind, (part.start(), part.end(), value)))
    if not parts:
        raise ValueError('COLUMN_IDENTITY_UNPARSEABLE')
    if len(parts) == 1:
        return [{parts[0][0]: parts[0][1]}]
    first, second = parts[0][0], 'id' if parts[0][0] == 'name' else 'name'
    if len(parts) % 2 or any(kind != (first if i % 2 == 0 else second) for i, (kind, _) in enumerate(parts)):
        raise ValueError('COLUMN_IDENTITY_UNPARSEABLE')
    return [{first: parts[i][1], second: parts[i + 1][1]} for i in range(0, len(parts), 2)]


def rebuild_identity_cell(text, groups, name_tokens, id_tokens):
    """name_tokens/id_tokens are per group, in order."""
    if groups is None:
        return text
    spans = []
    for group, name_token, id_token in zip(groups, name_tokens, id_tokens):
        spans += [(group[k][0], group[k][1], token) for k, token in (('name', name_token), ('id', id_token)) if k in group]
    for start, end, token in sorted(spans, reverse=True):
        text = text[:start] + token + text[end:]
    return text


def identity_value_ok(value):
    """After tokens are removed only separators may remain: no name or id text can survive."""
    remainder = re.sub(TOKEN.pattern + r'\.0+(?!\d)', '', value)
    return (re.fullmatch(r'[' + IDENTITY_SEPARATORS + r'·]*', TOKEN.sub('', remainder)) is not None
            or is_identity_placeholder(value.strip()))


def resolve_columns(rules, headers, positions, sheet, matched, lower=False):
    """Map column index -> 'mask'/'keep' for one table; never pick a column silently."""
    chosen = {}
    labels = [_column_label(plain_header(header)) for header in headers]
    for action in ('mask', 'keep', 'identity'):
        for selector in rules['parsed'][action]:
            wanted_sheet, by, value = selector
            if wanted_sheet is not None and wanted_sheet != sheet:
                continue
            # A column letter was chosen looking at the upper table; under a second header it may hold names.
            if lower and by != 'header' and action != 'mask':
                continue
            if by == 'header':
                hits = [i for i, label in enumerate(labels) if label == value]
            elif by == 'letter':
                hits = [i for i, number in enumerate(positions) if _column_letter(number) == value]
            else:
                hits = [i for i, number in enumerate(positions) if number == value]
            if len(hits) > 1 and not (by == 'header' and action == 'mask'):
                raise ValueError('COLUMN_AMBIGUOUS')
            if not hits:
                continue
            matched.add(selector)
            for hit in hits:
                if hit in chosen:
                    raise ValueError('INVALID_COLUMN_RULES')
                if selector in rules.get('feedback_selectors', set()):
                    chosen[hit] = 'questionnaire_feedback'
                elif action == 'identity' and selector in rules.get('id_authority', set()):
                    chosen[hit] = 'identity_by_id'
                else:
                    chosen[hit] = action
    return chosen


def local_display_settings(source):
    if not FILE_POLICY_PATH.exists():
        return None
    if FILE_POLICY_PATH.is_symlink() or FILE_POLICY_PATH.stat().st_nlink != 1:
        raise ValueError('INVALID_POLICY')
    config = json.loads(FILE_POLICY_PATH.read_text())
    if type(config) is not dict or set(config) != {'files'} or type(config['files']) is not dict:
        raise ValueError('INVALID_POLICY')
    selected = config['files'].get(str(source.absolute()))
    if selected is None:
        return None
    if (type(selected) is not dict or set(selected) != {'department', 'dashboard_dir'} or
            selected['department'] != 'local_only' or not Path(selected['dashboard_dir']).is_absolute()):
        raise ValueError('INVALID_POLICY')
    return selected


def identities_by_employee_id(texts, cells, mapping):
    """Explicit id authority: return anonymous employee ids without registering possibly mistyped names."""
    from privacy_data_agent.anonymizer import AnonymizerState
    from privacy_data_agent.models import EntityType
    current, historical = {}, {}
    for groups in cells:
        for group in groups or []:
            if 'id' in group and 'name' in group:
                current.setdefault(group['name'][2], set()).add(group['id'][2])
    for person in mapping.people:
        if person.employee_id:
            for name, _ in person.aliases:
                historical.setdefault(name, set()).add(person.employee_id)
    state, rebuilt = AnonymizerState(seed_mapping=mapping), []
    for text, groups in zip(texts, cells):
        if groups is None:
            rebuilt.append(text)
            continue
        if len(groups) != 1:
            raise ValueError('COLUMN_IDENTITY_UNPARSEABLE')
        group = groups[0]
        employee_id = group.get('id', (0, 0, ''))[2]
        name = group.get('name', (0, 0, ''))[2]
        if not employee_id:
            candidates = current.get(name, historical.get(name, set()))
            if len(candidates) == 1:
                employee_id = next(iter(candidates))
        if employee_id:
            rebuilt.append(state.token_for(EntityType.EMPLOYEE_ID, employee_id))
        else:
            rebuilt.append(state.token_for(EntityType.EMPLOYEE, name, identity_key='unverified:' + uuid4().hex))
    return rebuilt, state.to_mapping_file()


def department_name(value, originals):
    text = str(value).strip()
    seen = set()
    while TOKEN.fullmatch(text) and text in originals and text not in seen:
        seen.add(text)
        text = originals[text].strip()
    if text in {'', HIDDEN} or TOKEN.fullmatch(text):
        return text
    if (len(text) <= 100 and re.fullmatch(r'[\w\s（）()【】\[\]·&/＋+—–.\-]+', text) and
            not re.search(r'\d{11,}|https?\b|www\b', text, re.I)):
        return text
    return HIDDEN


def payroll_kind(header):
    header = str(header).strip().lower()
    return next((kind for kind, names in PERIOD_HEADERS.items() if header in names), None)


def payroll_value(value, kind):
    text = str(value).strip()
    if not text:
        return ''
    if kind in {'payroll_year', 'payroll_month'}:
        pattern = r'(19\d{2}|20\d{2}|21\d{2})(?:\.0+)?年?' if kind == 'payroll_year' else r'(0?[1-9]|1[0-2])(?:\.0+)?月?'
        matched = re.fullmatch(pattern, text)
        if matched:
            return str(int(matched[1]))
        return payroll_value(text, 'payroll_period') if kind == 'payroll_month' else HIDDEN
    if kind == 'payroll_period':
        text = re.sub(r'^((?:19|20|21)\d{2}(?:0[1-9]|1[0-2]))\.0+$', r'\1', text)
        matched = re.fullmatch(r'((?:19|20|21)\d{2})(?:[-/.年]?)(0?[1-9]|1[0-2])月?', text)
        if matched:
            return f'{matched[1]}-{int(matched[2]):02d}'
        try:
            # A full date is accepted only in an explicitly identified payroll-period column.
            parsed = datetime.fromisoformat(text)
            if 1900 <= parsed.year <= 2199:
                return parsed.strftime('%Y-%m')
        except ValueError:
            pass
    return HIDDEN


def audit_columns(columns, headers, policy, column_rules=None):
    if columns is None:
        return [{'field': field, 'kind': field.split('_', 2)[2], 'label': None} for field in headers]
    if type(columns) is not list or len(columns) != len(headers):
        raise ValueError('INVALID_HEADERS')
    for column, field in zip(columns, headers):
        kind = field.split('_', 2)[2]
        if kind == 'department_label':
            raise ValueError('PREPARED_VALUE_INVALID')
        if kind in {'kept', 'identity'} and column_rules is None:
            raise ValueError('PREPARED_VALUE_INVALID')
        if (type(column) is not dict or set(column) != {'field', 'kind', 'label'} or
                column['field'] != field or column['kind'] != kind):
            raise ValueError('INVALID_HEADERS')
        label = column['label']
        if type(label) is str and kind not in {'kept', 'questionnaire_feedback'}:
            label = _POSITION_NOTE.sub('', label)
        if kind == 'value':
            if policy['salary'] != 'keep' or label is not None and (
                    type(label) is not str or open_label(label, departments=policy['department'] == 'keep') != label):
                raise ValueError('INVALID_HEADERS')
            continue
        if kind == 'department_open':
            if policy['department'] != 'keep' or label is not None and (
                    type(label) is not str or not DEPARTMENT_HEADER.fullmatch(_column_label(label))):
                raise ValueError('INVALID_HEADERS')
            continue
        if kind == 'questionnaire_feedback':
            approved = validate_column_rules(column_rules) if column_rules is not None else None
            if (type(label) is not str or label not in FEEDBACK_HEADERS or not approved
                    or _column_label(label) not in {selector[2] for selector in approved['feedback_selectors']}):
                raise ValueError('INVALID_HEADERS')
            continue
        if label is None:
            continue
        if kind == 'kept':
            if type(label) is not str or not label or len(label) > 100:
                raise ValueError('INVALID_HEADERS')
            continue
        salary_label = (policy['salary_labels'] == 'keep' and kind in {'salary', 'salary_number'} and
                        type(label) is str and financial_label(label) == label)
        period_label = (policy['payroll_period'] == 'keep' and kind in PERIOD_LABELS and label == PERIOD_LABELS[kind])
        business_label = (policy['salary'] == 'keep' and policy['salary_labels'] == 'keep'
                          and kind == 'number' and type(label) is str and business_number_label(label) == label
                          and (not re.search(r'\d', label) or policy['payroll_period'] == 'keep'))
        metric_label = policy['salary_labels'] == 'keep' and kind == 'business_metric' and label == '指标'
        context_label = (policy['business_context'] == 'keep' and kind == 'business_context'
                         and type(label) is str and business_context_label(label) == label)
        if not salary_label and not period_label and not business_label and not metric_label and not context_label:
            raise ValueError('INVALID_HEADERS')
    return columns


def salary_number(value):
    text = value.strip()
    if not text or TOKEN.fullmatch(text):
        return text
    text = re.sub(r'^[￥¥]\s*', '', text)
    if not re.fullmatch(r'[+-]?(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d+)?(?:[eE][+-]?\d{1,3})?', text):
        return HIDDEN
    return format(Decimal(text.replace(',', '')), 'f')


def require_privacy_settings(policy, column_rules=None, document_rules_path=None):
    """Caller authentication never substitutes for explicit privacy settings; no default is applied."""
    if policy is not None:
        validate_policy(policy)
    # A non-None column_rules without any selector is rejected by validate_column_rules.
    if validate_column_rules(column_rules) is None and not policy and document_rules_path is None:
        raise ValueError('PRIVACY_POLICY_REQUIRED')


def publication_record(record):
    # Records without their own policy (bare digest strings included) are never completed with a default.
    if isinstance(record, str) or type(record) is dict and record.get('policy') in (None, {}):
        raise ValueError('REPUBLISH_REQUIRED')
    if type(record) is not dict or set(record) not in ({'sha256', 'policy'}, {'sha256', 'policy', 'columns'}, {'sha256', 'policy', 'columns', 'column_rules'}, {'sha256', 'policy', 'columns', 'document_rules', 'document_mode'}):
        raise ValueError('ARTIFACT_CHANGED')
    if 'document_rules' in record:
        from privacy_data_agent.document_preparation import validate_document_rules
        if validate_document_rules(record['document_rules'])['mode'] != record['document_mode']:
            raise ValueError('ARTIFACT_CHANGED')
    return record['sha256'], validate_policy(record['policy'])


def record_column_rules(record):
    """User-facing column rules bound to a published artifact (None when absent)."""
    if not isinstance(record, dict) or 'column_rules' not in record:
        return None
    return validate_column_rules(record['column_rules'])['echo']


def verify_engine():
    manifest = json.loads((ENGINE / 'manifest.json').read_text())
    if manifest['version'] != VERSION:
        raise ValueError('ENGINE_VERSION_MISMATCH')
    for name, expected in manifest['files'].items():
        if hashlib.sha256((ENGINE / 'src' / name).read_bytes()).hexdigest() != expected:
            raise ValueError('ENGINE_INTEGRITY_FAILED')
    import privacy_data_agent.anonymizer as loaded
    if not Path(loaded.__file__).resolve().is_relative_to((ENGINE / 'src').resolve()):
        raise ValueError('WRONG_ENGINE_LOADED')


def audit_prepared(rows, kinds, policy=None, document_rules=None, column_rules=None):
    policy = validate_policy({'salary': 'mask'} if policy is None else policy)
    if {'kept', 'identity'} & set(kinds) and column_rules is None:
        raise ValueError('PREPARED_VALUE_INVALID')
    if 'salary_number' in kinds and policy['salary'] != 'keep':
        raise ValueError('PREPARED_VALUE_INVALID')
    if any(kind in PERIOD_LABELS for kind in kinds) and policy['payroll_period'] != 'keep':
        raise ValueError('PREPARED_VALUE_INVALID')
    if 'department_label' in kinds:
        raise ValueError('PREPARED_VALUE_INVALID')
    if 'value' in kinds and policy['salary'] != 'keep':
        raise ValueError('PREPARED_VALUE_INVALID')
    if 'department_open' in kinds and policy['department'] != 'keep':
        raise ValueError('PREPARED_VALUE_INVALID')
    if 'business_metric' in kinds and policy['salary_labels'] != 'keep':
        raise ValueError('PREPARED_VALUE_INVALID')
    if 'business_context' in kinds and policy['business_context'] != 'keep':
        raise ValueError('PREPARED_VALUE_INVALID')
    if 'questionnaire_feedback' in kinds and (column_rules is None or not validate_column_rules(column_rules)['feedback_selectors']):
        raise ValueError('PREPARED_VALUE_INVALID')
    for row in rows:
        for value, kind in zip(row, kinds):
            if value in {'', HIDDEN} or TOKEN.fullmatch(value) or kind == 'kept':
                continue
            if kind == 'identity':
                if identity_value_ok(value):
                    continue
                raise ValueError('PREPARED_VALUE_INVALID')
            if kind == 'document_text':
                from privacy_data_agent.document_preparation import audit_document_text
                audit_document_text(value, document_rules, policy['salary'] != 'keep')
                from privacy_data_agent.document_preparation import validate_document_rules
                missed = (identifier_spans(value, policy['salary'] != 'keep')
                          if validate_document_rules(document_rules)['mode'] != 'custom' else [])
                if missed:
                    error = ValueError('DOCUMENT_AUDIT_FAILED')
                    error.diagnostics = {kind: sum(str(s[2]) == kind for s in missed) for kind in {str(s[2]) for s in missed}}
                    raise error
                continue
            if kind in {'business_context', 'questionnaire_feedback'}:
                audit_business_context(value, policy['salary'] != 'keep')
                continue
            if kind in {'number', 'salary_number'} and re.fullmatch(r'-?\d+(?:\.\d+)?', value):
                continue
            if kind == 'value' and open_value(value) == value:
                continue
            if kind == 'department_open' and open_department(value) == value:
                continue
            if kind in PERIOD_LABELS and payroll_value(value, kind) == value:
                continue
            if kind == 'business_metric' and business_metric_value(value) == value:
                continue
            raise ValueError('PREPARED_VALUE_INVALID')


def check_layout(state):
    critical = [state, state/'private', state/'policy', state/'workspace', state/'workspace'/'prepared',
                state/'workspace'/'reports',state/'workspace'/'.codex',state/'workspace'/'.codex'/'config.toml',
                state/'workspace'/'AGENTS.md',state/'workspace'/'CLAUDE.md',
                state/'clients',state/'clients'/'codex',state/'clients'/'claude']
    for client in ['codex','claude']:
        critical.extend(state/'clients'/client/name for name in ['tmp','.codex','.claude'])
    for path in critical:
        for component in [path,*path.parents]:
            if component.is_symlink():raise ValueError('LINKED_STATE_DIRECTORY')


def source_snapshot(source):
    parts = source.absolute().parts
    directory = os.open('/', os.O_RDONLY | os.O_DIRECTORY)
    denied_component = None
    try:
        try:
            for part in parts[1:-1]:
                next_fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
                os.close(directory);directory=next_fd
            fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW, dir_fd=directory)
        except PermissionError:
            denied_component = part if 'part' in locals() else source.name
            raise
        with os.fdopen(fd,'rb') as stream:
            before=os.fstat(stream.fileno())
            if not stat.S_ISREG(before.st_mode) or before.st_nlink!=1:raise ValueError('UNSAFE_INPUT_FILE')
            content=stream.read()
            after=os.fstat(stream.fileno())
            if (before.st_size,before.st_mtime_ns)!=(after.st_size,after.st_mtime_ns):raise ValueError('INPUT_CHANGED')
            return content
    except OSError as error:
        if isinstance(error, PermissionError):
            raise ValueError(f'INPUT_PATH_PERMISSION_DENIED: {denied_component}') from None
        raise ValueError('UNSAFE_INPUT_PATH') from None
    finally:os.close(directory)


def coverage_warnings(snapshot, suffix):
    """Content this pipeline does not process, so a prepared result is never read as 'whole file safe'."""
    if suffix not in {'.xlsx', '.docx'}:
        return []
    try:
        with zipfile.ZipFile(io.BytesIO(snapshot)) as archive:
            names = archive.namelist()
            workbook = archive.read('xl/workbook.xml').decode('utf-8', 'replace') if suffix == '.xlsx' and 'xl/workbook.xml' in names else ''
    except zipfile.BadZipFile:
        return []
    prefix = 'xl/' if suffix == '.xlsx' else 'word/'
    label = suffix[1:].upper()
    found = []
    hidden = len(re.findall(r'<sheet\b[^>]*\bstate="(?:hidden|veryHidden)"', workbook))
    if hidden:
        found.append({'code': 'XLSX_HIDDEN_SHEETS_SKIPPED', 'count': hidden})
    for folder, code in ((('media/', f'{label}_IMAGES_NOT_PROCESSED')), (('charts/', f'{label}_CHARTS_NOT_PROCESSED')),
                         (('diagrams/', f'{label}_SMARTART_NOT_PROCESSED'))):
        count = sum(1 for n in names if n.startswith(prefix + folder) and not n.endswith('/'))
        if count:
            found.append({'code': code, 'count': count})
    return found


def resolve_system_alias(source):
    """Spell macOS's own /tmp and /var links as their targets; every other link stays and is rejected."""
    source = source.absolute()
    parts = source.parts
    if len(parts) > 2 and parts[1] in {'tmp', 'var'}:
        target = f'/private/{parts[1]}'
        if os.path.islink(f'/{parts[1]}') and os.path.realpath(f'/{parts[1]}') == target:
            return Path(target, *parts[2:])
    return source


def prepare(source, state=DEFAULT_STATE, policy=None, document_rules_path=None, column_rules=None,
            table_selection=None):
    require_privacy_settings(policy, column_rules, document_rules_path)   # before the original is touched
    import pandas as pd
    policy = validate_policy({} if policy is None else policy)
    rules = validate_column_rules(column_rules)
    import excel_headers
    selection = excel_headers.validate_table_selection(table_selection)
    source = Path(source).expanduser()
    canonical = resolve_system_alias(source)
    # A local-only policy may be registered under either spelling.
    display_settings = local_display_settings(source) or local_display_settings(canonical)
    source = canonical
    try:
        mode = source.lstat().st_mode
    except (FileNotFoundError, NotADirectoryError):
        raise ValueError('INPUT_NOT_FOUND') from None
    if stat.S_ISLNK(mode):
        raise ValueError('LINKED_INPUT')
    if source.suffix.lower() not in {'.csv', '.xlsx', '.docx', '.pdf'} or not stat.S_ISREG(mode):
        raise ValueError('UNSUPPORTED_INPUT_FORMAT')
    if selection is not None and source.suffix.lower() != '.xlsx':
        raise ValueError('INVALID_TABLE_SELECTION')
    if any(parent.is_symlink() for parent in source.parents):
        raise ValueError('LINKED_INPUT_PARENT')
    if source.stat().st_nlink != 1:
        raise ValueError('HARDLINKED_INPUT')
    check_layout(state)
    snapshot=source_snapshot(source)
    verify_engine()
    if source.suffix.lower() in {'.docx', '.pdf'}:
        if rules is not None:
            raise ValueError('INVALID_COLUMN_RULES')
        import document_gateway
        result = importlib.reload(document_gateway).prepare_document(source, snapshot, state, policy, document_rules_path)
        warnings = coverage_warnings(snapshot, source.suffix.lower())
        if result.get('document_mode') == 'custom':
            warnings.append({'code': 'DOCUMENT_CUSTOM_TERMS_ONLY', 'count': 1})   # no automatic detection ran
        return {**result, 'warnings': warnings}
    if document_rules_path is not None:
        policy = table_context_policy(document_rules_path, policy)
    tables, table_info, skipped_sheets = [], [], 0
    if source.suffix.lower() == '.csv':
        # pandas silently renames duplicate headers ("项目" -> "项目.1"); check the raw header row.
        records = list(csv.reader(io.StringIO(snapshot.decode('utf-8-sig'), newline='')))
        # A title above the header would become the header, and the real header and numbers would be data.
        skip = next((i for i, record in enumerate(records[:10]) if sum(bool(cell.strip()) for cell in record) >= 2), 0)
        content = snapshot
        if skip:
            buffer = io.StringIO()
            csv.writer(buffer).writerows(records[skip:])
            content = buffer.getvalue().encode('utf-8')
        raw_headers = records[skip] if records else []
        frame = pd.read_csv(io.BytesIO(content), dtype=str, keep_default_na=False)
        named = [h.strip() for h in raw_headers]
        if len({h for h in named if h}) != len([h for h in named if h]):
            if len(named) != len(frame.columns):
                raise ValueError('DUPLICATE_INPUT_HEADERS')
            import excel_headers
            frame.columns = [new if new != old else column for column, old, new in zip(
                frame.columns, named,
                excel_headers.distinct(named, [excel_headers.column_name(i+1) for i in range(len(named))]))]
        tables.append(frame)
        table_info.append({'sheet': None, 'columns': list(range(1, len(frame.columns) + 1))})
    else:
        from openpyxl import load_workbook
        workbook = load_workbook(io.BytesIO(snapshot), read_only=True, data_only=True, keep_links=False)
        try:
            import excel_headers
            workbook_tables = importlib.reload(excel_headers).workbook_tables
            def known_header(header):
                return (detect_column_entity_type(header) or detect_optional_column_entity_type(header)
                        or financial_label(header) or payroll_kind(header) or business_number_label(header)
                        or policy['business_context'] == 'keep' and business_context_label(header))
            if selection is not None:
                skipped_sheets = sum(sheet.sheet_state == 'visible' for sheet in workbook) - len(selection)
            for headers, values, info in workbook_tables(workbook, known_header, selection):
                # Blank dates (NaT) ignore the first fill and survive astype(str) as NaN; fill again as text.
                tables.append(pd.DataFrame(values, columns=headers).fillna('').astype(str).fillna(''))
                table_info.append(info)
        finally:
            workbook.close()
    private = state / 'private'
    private.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(private, 0o700)
    staged, review_tokens, kept_warnings = [], set(), []
    matched = set()
    with UnifiedIdentityStore() as identities:
        combined = identities.mapping
        known, persons = set(), set()
        for table in tables:
            for header in table.columns:
                entity = detect_column_entity_type(plain_header(header))
                if entity and entity.value not in {'salary', 'job_title'}:
                    parts = {part.strip() for value in table[header].astype(str)
                             for part in re.split(r'[、,，;；]', value) if len(part.strip()) >= 2}
                    known.update(parts)
                    if entity.value == 'employee':
                        persons.update(parts)
        for table, info in zip(tables, table_info):
            if table.columns.duplicated().any():
                raise ValueError('DUPLICATE_INPUT_HEADERS')
            overrides = (resolve_columns(rules, list(table.columns), info['columns'], info['sheet'], matched,
                                         lower=info.get('part', 1) > 1)
                         if rules else {})
            unresolved, unparseable, virtual = [], set(), {}
            identity_error_locations = []
            identity_error_count = 0
            aliases, people = set(), set()
            for header in table.columns:
                entity = detect_column_entity_type(plain_header(header))
                if entity and entity.value not in {'salary', 'job_title'}:
                    for value in table[header]:
                        parts = [part.strip() for part in re.split(r'[、,，;；]', str(value)) if part.strip()]
                        aliases.update(parts)
                        if entity.value == 'employee': people.update(p for p in parts if 2 <= len(p) <= 20)
            name_lengths = sorted({len(name) for name in people})
            kinds = []
            labels, preserved = [], {}
            for column_index, header in enumerate(table.columns):
                name, note = plain_header(header), position_note(header)
                label = name.strip().lower()
                confirmed_label = financial_label(name)
                business_label = business_number_label(name)
                period = payroll_kind(name)
                if period == 'payroll_month' and policy['payroll_period'] == 'keep' and any(
                        payroll_value(value, 'payroll_period') not in {'', HIDDEN} for value in table[header]):
                    period = 'payroll_period'
                kind = detect_column_entity_type(name) or detect_optional_column_entity_type(name)
                context_label = business_context_label(name)
                sensitive = bool(kind or confirmed_label)
                mode = overrides.get(column_index) or (rules['echo']['others'] if rules else 'auto')
                if info.get('hidden'):
                    mode = 'mask'          # a second table nobody could name: no rule opens any of it
                department_field = bool(policy['department'] == 'keep' and kind and kind.value == 'department'
                                        and DEPARTMENT_HEADER.fullmatch(_column_label(name)))
                if department_field and column_index not in overrides and mode == 'keep':
                    mode = 'auto'          # already decided by the department setting
                if mode == 'keep' and not sensitive:
                    # A harmless header can still hold names or numbers: named columns warn, the rest need a decision.
                    exposed = sum(bool(pii_identifiers.find(value, deep=True)) or pii_identifiers.names_in(value, people, name_lengths)
                                  for value in table[header].astype(str))
                    if exposed and column_index in overrides:
                        kept_warnings.append({'code': 'KEPT_COLUMN_HAS_IDENTIFIERS', 'count': exposed,
                                              'column': _column_letter(info['columns'][column_index])})
                    sensitive = bool(exposed)
                if mode == 'keep' and column_index not in overrides and sensitive:
                    # Never keep an auto-detected sensitive column by default: the user must decide.
                    unresolved.append(_column_letter(info['columns'][column_index]))
                    kinds.append('hidden')
                    labels.append(None)
                    table[header] = HIDDEN
                elif mode in {'identity', 'identity_by_id'}:
                    texts = table[header].astype(str).tolist()
                    cells = []
                    for row_number, text in enumerate(texts):
                        try:
                            cells.append(parse_identity_cell(text))
                        except ValueError:
                            cells.append(None)
                            unparseable.add(_column_letter(info['columns'][column_index]))
                            identity_error_count += 1
                            if len(identity_error_locations) < 100:
                                identity_error_locations.append({
                                    'column': _column_letter(info['columns'][column_index]),
                                    'data_row': row_number + 1,
                                })
                    virtual[column_index] = (texts, cells, mode == 'identity_by_id')
                    kinds.append('identity')
                    labels.append(None)
                    table[header] = HIDDEN
                elif mode == 'questionnaire_feedback':
                    kinds.append('questionnaire_feedback')
                    labels.append(name.strip() + note)
                    preserved[column_index] = table[header].astype(str).tolist()
                    table[header] = HIDDEN
                elif mode == 'keep':
                    kinds.append('kept')
                    labels.append(name.strip()[:100] + note or None)
                    preserved[column_index] = table[header].astype(str).tolist()
                    # The kept text comes back from `preserved`. Ids, emails and id numbers stay for person matching;
                    # a shared placeholder here would make every row look like the same employee.
                    if not kind or kind.value not in {'employee_id', 'email', 'id_number'}:
                        table[header] = ''
                elif mode == 'mask' and not sensitive:
                    kinds.append('hidden')
                    labels.append(None)
                    table[header] = HIDDEN
                elif mode == 'mask':
                    kinds.append(confirmed_label and 'salary' or kind.value)
                    labels.append(None)
                elif department_field:
                    kinds.append('department_open')
                    labels.append(name.strip()[:100] + note)
                    preserved[column_index] = [open_department(v, persons) for v in table[header]]
                elif context_label and policy['business_context'] == 'keep' and not confirmed_label:
                    kinds.append('business_context')
                    labels.append(context_label + note)
                    preserved[column_index] = table[header].astype(str).tolist()
                    table[header] = HIDDEN
                elif period and policy['payroll_period'] == 'keep':
                    kinds.append(period)
                    labels.append(PERIOD_LABELS[period])
                    preserved[column_index] = [payroll_value(value, period) for value in table[header]]
                elif kind or confirmed_label:
                    entity = 'salary' if confirmed_label else kind.value
                    keep_amount = (entity == 'salary' and policy['salary'] == 'keep' and not re.search(
                        r'卡|账号|账户|标识|证件|手机号|电话|邮箱|编号|工号|account|card|phone|email|(?:^|_)id(?:$|_)', name, re.I))
                    kinds.append('salary_number' if keep_amount else entity)
                    labels.append(confirmed_label + note if confirmed_label and policy['salary_labels'] == 'keep'
                                  and entity == 'salary' else None)
                    if keep_amount:
                        preserved[column_index] = [salary_number(str(value)) for value in table[header]]
                elif label in NUMERIC and policy['salary'] != 'keep':     # otherwise shown by name below
                    kinds.append('number')
                    labels.append(None)
                elif business_label and policy['salary'] == 'keep':
                    kinds.append('number')
                    labels.append(business_label + note if policy['salary_labels'] == 'keep' and
                                  (not re.search(r'\d', business_label) or policy['payroll_period'] == 'keep') else None)
                    preserved[column_index] = [salary_number(str(value)) for value in table[header]]
                elif (policy['salary'] == 'keep' and not name.startswith('__unlabeled_column_')
                      and not _IDENTIFYING_HEADER.search(name)
                      and any(open_value(v, known) not in {'', HIDDEN} for v in table[header])):
                    kinds.append('value')
                    shown = open_label(name, known, policy['department'] == 'keep')
                    labels.append(shown and shown + note)
                    preserved[column_index] = [open_value(v, known) for v in table[header]]
                elif policy['salary_labels'] == 'keep' and any(business_metric_value(v) != HIDDEN for v in table[header]):
                    kinds.append('business_metric')
                    labels.append('指标')
                    preserved[column_index] = [business_metric_value(v) for v in table[header]]
                else:
                    kinds.append('hidden')
                    labels.append(None)
                    table[header] = HIDDEN
            if unresolved:
                error = ValueError('COLUMN_RULES_UNRESOLVED_SENSITIVE')
                error.columns = unresolved
                raise error
            if unparseable:
                error = ValueError('COLUMN_IDENTITY_UNPARSEABLE')
                error.columns = sorted(unparseable, key=lambda letter: (len(letter), letter))
                error.locations = identity_error_locations
                error.location_count = identity_error_count
                raise error
            # Feed the parts through the same person/employee-id resolver as separate 姓名/工号 columns, on an
            # isolated two-column frame (the engine only treats the exact headers as identity columns), seeded
            # with the unified mapping, so tokens equal those of any other file. The cumulative mapping then
            # seeds the main pass.
            for column_index, (texts, cells, by_id) in virtual.items():
                if by_id:
                    preserved[column_index], combined = identities_by_employee_id(texts, cells, combined)
                    continue
                flat = [group for c in cells for group in (c or [])]
                part = pd.DataFrame({'工号': [g.get('id', (0, 0, ''))[2] for g in flat],
                                     '姓名': [g.get('name', (0, 0, ''))[2] for g in flat]}, dtype=object)
                identity_pass = anonymize_dataframe(part, seed_mapping=combined, require_unique_people=True,
                                                    allow_unverified_people=True, anonymize_job_title=True,
                                                    anonymize_salary=policy['salary'] != 'keep')
                combined = identity_pass.mapping
                id_tokens = identity_pass.dataframe['工号'].fillna('').astype(str).tolist()
                name_tokens = identity_pass.dataframe['姓名'].fillna('').astype(str).tolist()
                rebuilt, cursor = [], 0
                for text, groups in zip(texts, cells):
                    count = len(groups or [])
                    rebuilt.append(rebuild_identity_cell(text, groups, name_tokens[cursor:cursor + count],
                                                         id_tokens[cursor:cursor + count]))
                    cursor += count
                preserved[column_index] = rebuilt
            # Neutral headers: a placeholder column called "员工信息" must not be mistaken for a name column.
            table.columns = [f'__pda_identity_{i}' if i in virtual else header for i, header in enumerate(table.columns)]
            masked = anonymize_dataframe(table, seed_mapping=combined, require_unique_people=True,
                                         allow_unverified_people=True, anonymize_job_title=True,
                                         anonymize_salary=policy['salary'] != 'keep')
            combined = masked.mapping
            from privacy_data_agent.anonymizer import AnonymizerState
            context_state = AnonymizerState(seed_mapping=combined)
            rows = []
            for row_index, row in enumerate(masked.dataframe.fillna('').astype(str).values.tolist()):
                row = [preserved[index][row_index] if index in preserved else value for index, value in enumerate(row)][:len(kinds)]
                row = [prepare_business_context(value, context_state, policy['salary'] != 'keep', aliases)
                       if kind in {'business_context', 'questionnaire_feedback'} else value for value, kind in zip(row, kinds)]
                rows.append([value if not value or TOKEN.fullmatch(value) or kind == 'kept' or kind == 'identity' and identity_value_ok(value) or kind in {'number', 'salary_number'} and re.fullmatch(r'-?\d+(?:\.\d+)?', value)
                             or kind in PERIOD_LABELS and payroll_value(value, kind) == value
                             or kind == 'business_metric' and business_metric_value(value) == value
                             or kind == 'value' and open_value(value) == value
                             or kind == 'department_open' and open_department(value) == value
                             or kind in {'business_context', 'questionnaire_feedback'}
                             else HIDDEN for value, kind in zip(row, kinds)])
            combined = context_state.to_mapping_file()
            audit_prepared(rows, kinds, policy, column_rules=rules and rules['echo'])
            headers = [f'field_{index+1}_{kind}' for index, kind in enumerate(kinds)]
            columns = [{'field': field, 'kind': kind, 'label': label} for field, kind, label in zip(headers, kinds, labels)]
            audit_columns(columns, headers, policy, column_rules=rules and rules['echo'])
            staged.append((headers, rows, columns))
            review_tokens.update(v for row in rows for v in row if v.startswith('PDA_REVIEW_'))
        if not staged:
            raise ValueError('NO_VISIBLE_TABLE')
        if rules and any(s not in matched for action in ('mask', 'keep', 'identity') for s in rules['parsed'][action]):
            raise ValueError('COLUMN_NOT_FOUND')
        identities.save(combined)
        run = uuid4().hex
        (private / f'{run}.mapping.json').write_text(combined.model_dump_json(indent=2), encoding='utf-8')
        os.chmod(private / f'{run}.mapping.json', 0o600)
    public = state / 'workspace' / 'prepared'
    public.mkdir(parents=True, exist_ok=True, mode=0o700)
    outputs = []
    try:
        for index, (headers, rows, _) in enumerate(staged, 1):
            fd, pending = tempfile.mkstemp(dir=private, prefix='.prepared-')
            try:
                with os.fdopen(fd, 'w', encoding='utf-8-sig', newline='') as stream:
                    writer = csv.writer(stream); writer.writerow(headers); writer.writerows(rows)
                destination = public / f'{run}-{index}.csv'
                os.replace(pending, destination)
                outputs.append(str(destination))
            finally:
                if os.path.exists(pending): os.unlink(pending)
    except BaseException:
        for name in outputs: Path(name).unlink(missing_ok=True)
        raise
    lock_fd = os.open(private / 'published.lock', os.O_CREAT | os.O_RDWR, 0o600)
    with os.fdopen(lock_fd, 'w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        index = private / 'published.json'
        manifest = json.loads(index.read_text()) if index.exists() else {}
        # Retire previously published restored artifacts without returning their contents.
        retired = private / 'retired-restored'
        if retired.is_symlink():
            raise ValueError('INVALID_POLICY')
        for name, record in list(manifest.items()):
            if (isinstance(record, dict) and record.get('policy', {}).get('department') == 'restore'):
                if not re.fullmatch(r'[a-f0-9]{32}-[1-9][0-9]*\.csv', name):
                    raise ValueError('INVALID_POLICY')
                path = public / name
                if path.exists():
                    retired.mkdir(exist_ok=True, mode=0o700)
                    os.replace(path, retired / name)
                del manifest[name]
        manifest.update({Path(name).name:{'sha256':hashlib.sha256(Path(name).read_bytes()).hexdigest(),
                                        'policy':policy, 'columns':columns, **({'column_rules': rules['echo']} if rules else {})}
                         for name, (_, _, columns) in zip(outputs, staged)})
        fd, pending = tempfile.mkstemp(dir=private)
        with os.fdopen(fd, 'w') as stream: json.dump(manifest, stream)
        os.replace(pending, index)
    if display_settings:
        from local_dashboard import migrate_dashboard
        migrate_dashboard(display_settings['dashboard_dir'], state)
    return {'status':'prepared', 'anonymizer_version':VERSION, 'applied_policy':policy, 'prepared_files':outputs,
            'data_rows':sum(len(rows) for _, rows, _ in staged),
            'review_count': len(review_tokens), 'warnings': coverage_warnings(snapshot, source.suffix.lower()) + kept_warnings + [
                    {'code': code, 'count': count} for code, count in (
                        ('LOWER_TABLE_FOUND', sum(not item.get('hidden', True) for item in table_info if 'part' in item)),
                        ('LOWER_TABLE_HIDDEN', sum(bool(item.get('hidden')) for item in table_info))) if count]
                        + ([{'code': 'XLSX_SHEETS_NOT_SELECTED', 'count': skipped_sheets}] if skipped_sheets else []),
            **({'applied_column_rules': rules['echo']} if rules else {})}


def clean_environment(state, client, inherited=None):
    inherited = os.environ if inherited is None else inherited
    home = state / 'clients' / client
    return {'HOME':str(home), 'CODEX_HOME':str(home / '.codex'), 'CLAUDE_CONFIG_DIR':str(home / '.claude'),
            'PATH':'/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin', 'TERM':inherited.get('TERM','xterm-256color'),
            'LANG':'en_US.UTF-8', 'TMPDIR':str(home / 'tmp'), 'SHELL':'/bin/sh',
            'SSL_CERT_FILE':'/opt/homebrew/etc/ca-certificates/cert.pem',
            'DISABLE_AUTOUPDATER':'1', 'CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC':'1'}


def sandbox_settings(state, client, network=True):
    home = state / 'clients' / client
    runtime = ['/System', '/usr/bin', '/usr/lib', '/usr/share', '/bin', '/sbin', '/dev/null', '/dev/tty', '/dev/urandom',
               '/dev/random', '/etc', '/private/etc', '/Library/Apple', '/opt/homebrew/Cellar', '/opt/homebrew/opt',
               '/opt/homebrew/bin/python3', '/opt/homebrew/bin/node', '/opt/homebrew/bin/rg',
               '/opt/homebrew/etc/openssl@3/openssl.cnf', '/opt/homebrew/etc/openssl@3/cert.pem', '/opt/homebrew/etc/ca-certificates/cert.pem',
               CODEX, CLAUDE, str(ROOT / 'vendor')]
    # A glob ending in [e] opens only the directory vnode, not its descendants.
    workspace_vnode = str(state/'workspace')[:-1]+'[e]'
    return {'filesystem':{'denyRead':['/'], 'allowRead':runtime + [workspace_vnode,str(state/'workspace'/'prepared'),str(state/'workspace'/'reports'),str(state/'workspace'/'AGENTS.md'),str(state/'workspace'/'CLAUDE.md'),str(state/'workspace'/'.codex'/'config.toml'),str(home)],
                           'allowWrite':[str(home), str(state / 'workspace' / 'reports')], 'denyWrite':[str(state / 'workspace' / 'prepared')]},
            'network':{'allowedDomains':['api.openai.com','chatgpt.com','auth.openai.com','api.anthropic.com','claude.ai','console.anthropic.com','platform.claude.com'] if network else [],
                       'deniedDomains':[], 'allowAllUnixSockets':False, 'allowUnixSockets':[], 'allowLocalBinding':False},
            'allowPty':True, 'allowAppleEvents':False, 'enableWeakerNetworkIsolation':False, 'enableWeakerNestedSandbox':False}


def client_command(client, state):
    if client == 'codex':
        return [NODE, CODEX + '/bin/codex.js', '--no-daemon', '-a', 'never', '-C', str(state / 'workspace'),
                '-c', 'features.memories=false', '-c', 'project_root_markers=[]', '-c', 'project_doc_max_bytes=0',
                '-c', 'model_instructions_file="' + str(state / 'workspace' / 'AGENTS.md') + '"']
    if client == 'claude':
        return [CLAUDE, '--safe-mode', '--disable-slash-commands', '--strict-mcp-config', '--mcp-config', '{"mcpServers":{}}',
                '--setting-sources', '', '--append-system-prompt', '只读取prepared/脱敏副本，保留完整PDA编号，报告写reports/；不读取原件、映射或还原文件。',
                '--tools', 'Read,Write,Edit,Glob,Grep,Bash']
    raise ValueError('UNKNOWN_CLIENT')


def init_state(state):
    check_layout(state)
    for folder in [state / 'private', state / 'policy', state / 'workspace' / 'prepared', state / 'workspace' / 'reports']:
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    instructions = ('只分析 prepared/ 内经本地处理的脱敏文件。不得读取或索取原始文件、映射、还原文件、旧会话或凭证。'
                    '报告保留完整PDA编号，写入reports/。未知格式先拒绝，不联网获取原始业务数据。'
                    '外部文件需用户在本机先执行 ai-safe-files prepare 文件路径。\n')
    (state / 'workspace' / 'AGENTS.md').write_text(instructions)
    (state / 'workspace' / 'CLAUDE.md').write_text(instructions)
    (state/'workspace'/'.codex').mkdir(exist_ok=True,mode=0o700)
    (state/'workspace'/'.codex'/'config.toml').write_text('[features]\nmemories = false\n')
    for client in ['codex','claude']:
        env = clean_environment(state, client)
        for name in ['HOME','CODEX_HOME','CLAUDE_CONFIG_DIR','TMPDIR']:
            Path(env[name]).mkdir(parents=True, exist_ok=True, mode=0o700)
        (state / 'policy' / f'{client}.json').write_text(json.dumps(sandbox_settings(state, client), indent=2))
    codex_config = state / 'clients' / 'codex' / '.codex' / 'config.toml'
    if not codex_config.exists():
        codex_config.write_text('[features]\nmemories = false\n')


def check_workspace(state):
    check_layout(state)
    if any(path.name not in {'prepared','reports','AGENTS.md','CLAUDE.md','.codex'} for path in (state/'workspace').iterdir()):
        raise ValueError('UNAPPROVED_WORKSPACE_FILE')
    project=state/'workspace'/'.codex'
    if project.is_symlink() or any(p.name!='config.toml' or p.is_symlink() for p in project.iterdir()):
        raise ValueError('UNAPPROVED_PROJECT_CONFIG')
    public = state / 'workspace' / 'prepared'
    index = state / 'private' / 'published.json'
    manifest = json.loads(index.read_text()) if index.exists() else {}
    for path in public.iterdir():
        if path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1:
            raise ValueError('UNAPPROVED_FILE')
        digest, _ = publication_record(manifest.get(path.name))
        if digest != hashlib.sha256(path.read_bytes()).hexdigest():
            raise ValueError('UNAPPROVED_FILE')


def preflight(state, client):
    result = subprocess.run([PYTHON,str(ROOT/'verify_isolation.py')],env=clean_environment(state,client),
                            capture_output=True,text=True,timeout=40)
    if result.returncode:
        raise ValueError('ISOLATION_PREFLIGHT_FAILED')
    report=json.loads(result.stdout)
    if not all(item['status']=='passed' and all(item['checks'].values()) for item in report['offline_isolation_checks']):
        raise ValueError('ISOLATION_PREFLIGHT_FAILED')


def launch(client, state, extra, login=False):
    init_state(state)
    check_workspace(state)
    preflight(state,client)
    settings = state / 'policy' / f'{client}.json'
    binary=([NODE,CODEX+'/bin/codex.js','login','--device-auth'] if client=='codex' else [CLAUDE,'auth','login']) if login else client_command(client,state)
    command = [NODE, str(SRT), '--settings', str(settings), '--', *binary, *extra]
    return subprocess.call(command, cwd=state / 'workspace', env=clean_environment(state, client), close_fds=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--state', type=Path, default=DEFAULT_STATE)
    sub = parser.add_subparsers(dest='action', required=True)
    sub.add_parser('init')
    item = sub.add_parser('prepare'); item.add_argument('source', type=Path)
    item.add_argument('--keep-salary', action='store_true', help='本次保留数字薪资金额；身份字段仍脱敏')
    item.add_argument('--keep-payroll-period', action='store_true', help='本次保留薪资所属年月；个人日期仍隐藏')
    item.add_argument('--keep-salary-labels', action='store_true', help='本次保留白名单内薪资项目列名')
    item.add_argument('--mask-all', action='store_true', help='明确选择全部脱敏；未给任何策略参数时拒绝处理')
    item = sub.add_parser('launch'); item.add_argument('client', choices=['codex','claude']); item.add_argument('args', nargs=argparse.REMAINDER)
    item = sub.add_parser('login'); item.add_argument('client', choices=['codex','claude'])
    args = parser.parse_args()
    try:
        if args.action == 'prepare':
            chosen = args.mask_all or args.keep_salary or args.keep_payroll_period or args.keep_salary_labels
            result = prepare(args.source, args.state, {
                'salary':'keep' if args.keep_salary else 'mask',
                'payroll_period':'keep' if args.keep_payroll_period else 'mask',
                'salary_labels':'keep' if args.keep_salary_labels else 'mask'} if chosen else None)
        elif args.action == 'init': init_state(args.state); result = {'status':'initialized','workspace':str(args.state / 'workspace')}
        elif args.action=='login':return launch(args.client,args.state,[],login=True)
        else: return launch(args.client, args.state, args.args)
        print(json.dumps(result, ensure_ascii=False)); return 0
    except Exception as error:
        # Only these two fixed tokens are echoed; other exception text may carry paths or values.
        token = error.args[0] if type(error) is ValueError and len(error.args) == 1 else None
        reason = token if token in ('PRIVACY_POLICY_REQUIRED', 'REPUBLISH_REQUIRED') else 'LOCAL_PRIVACY_CHECK_FAILED'
        print(json.dumps({'status': 'blocked', 'reason': reason}, separators=(',', ':'))); return 1


if __name__ == '__main__':
    raise SystemExit(main())
