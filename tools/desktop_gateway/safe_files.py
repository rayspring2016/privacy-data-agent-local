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
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from uuid import uuid4

ROOT = Path(__file__).resolve().parent
ENGINE = ROOT / 'runtime' / 'v1.15.8'
sys.path.insert(0, str(ENGINE / 'src'))
from privacy_data_agent.anonymizer import anonymize_dataframe
from privacy_data_agent.detectors import detect_column_entity_type, detect_optional_column_entity_type
from privacy_data_agent.identity_store import UnifiedIdentityStore
from privacy_data_agent.models import MappingFile

VERSION = '1.15.8'
DEFAULT_STATE = Path.home() / '.local' / 'share' / 'ai-file-privacy'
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
        raw = source_snapshot(Path(path))
        if len(raw) > 1024:
            raise ValueError('INVALID_DOCUMENT_RULES')
        profile = json.loads(raw.decode('utf-8-sig'))
    except Exception:
        raise ValueError('INVALID_DOCUMENT_RULES') from None
    if profile != {'table_profile': 'hr_business_context'}:
        raise ValueError('INVALID_DOCUMENT_RULES')
    return validate_policy({**policy, 'business_context': 'keep'})


def business_context_spans(text, mask_salary):
    from privacy_data_agent.document_preparation import _automatic_spans
    from privacy_data_agent.models import EntityType
    return [span for span in _automatic_spans(text, mask_salary)
            if not (span[2] == EntityType.EMPLOYEE and text[max(0, span[0]-1):span[0]+1] == '每周')]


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


def validate_policy(policy):
    if type(policy) is not dict or set(policy) - {*POLICY_FIELDS, 'department'}:
        raise ValueError('INVALID_POLICY')
    result = {key: policy.get(key, 'mask') for key in POLICY_FIELDS}
    if any(type(value) is not str or value not in {'mask', 'keep'} for value in result.values()):
        raise ValueError('INVALID_POLICY')
    department = policy.get('department', 'mask')
    if department != 'mask':
        raise ValueError('INVALID_POLICY')
    result['department'] = department
    return result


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


def audit_columns(columns, headers, policy):
    if columns is None:
        return [{'field': field, 'kind': field.split('_', 2)[2], 'label': None} for field in headers]
    if type(columns) is not list or len(columns) != len(headers):
        raise ValueError('INVALID_HEADERS')
    for column, field in zip(columns, headers):
        kind = field.split('_', 2)[2]
        if kind == 'department_label':
            raise ValueError('PREPARED_VALUE_INVALID')
        if (type(column) is not dict or set(column) != {'field', 'kind', 'label'} or
                column['field'] != field or column['kind'] != kind):
            raise ValueError('INVALID_HEADERS')
        label = column['label']
        if label is None:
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


def publication_record(record):
    # Previously published artifacts used a digest string and the strict default.
    if isinstance(record, str):
        return record, validate_policy({})
    if type(record) is not dict or set(record) not in ({'sha256', 'policy'}, {'sha256', 'policy', 'columns'}, {'sha256', 'policy', 'columns', 'document_rules', 'document_mode'}):
        raise ValueError('ARTIFACT_CHANGED')
    if 'document_rules' in record:
        from privacy_data_agent.document_preparation import validate_document_rules
        if validate_document_rules(record['document_rules'])['mode'] != record['document_mode']:
            raise ValueError('ARTIFACT_CHANGED')
    return record['sha256'], validate_policy(record['policy'])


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


def audit_prepared(rows, kinds, policy=None, document_rules=None):
    policy = validate_policy({'salary': 'mask'} if policy is None else policy)
    if 'salary_number' in kinds and policy['salary'] != 'keep':
        raise ValueError('PREPARED_VALUE_INVALID')
    if any(kind in PERIOD_LABELS for kind in kinds) and policy['payroll_period'] != 'keep':
        raise ValueError('PREPARED_VALUE_INVALID')
    if 'department_label' in kinds:
        raise ValueError('PREPARED_VALUE_INVALID')
    if 'business_metric' in kinds and policy['salary_labels'] != 'keep':
        raise ValueError('PREPARED_VALUE_INVALID')
    if 'business_context' in kinds and policy['business_context'] != 'keep':
        raise ValueError('PREPARED_VALUE_INVALID')
    for row in rows:
        for value, kind in zip(row, kinds):
            if value in {'', HIDDEN} or TOKEN.fullmatch(value):
                continue
            if kind == 'document_text':
                from privacy_data_agent.document_preparation import audit_document_text
                audit_document_text(value, document_rules, policy['salary'] != 'keep')
                continue
            if kind == 'business_context':
                audit_business_context(value, policy['salary'] != 'keep')
                continue
            if kind in {'number', 'salary_number'} and re.fullmatch(r'-?\d+(?:\.\d+)?', value):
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


def prepare(source, state=DEFAULT_STATE, policy=None, document_rules_path=None):
    import pandas as pd
    policy = validate_policy({'salary': 'mask'} if policy is None else policy)
    source = Path(source).expanduser()
    display_settings = local_display_settings(source)
    if source.is_symlink() or source.suffix.lower() not in {'.csv', '.xlsx', '.docx', '.pdf'} or not source.is_file():
        raise ValueError('UNSUPPORTED_OR_LINKED_INPUT')
    if any(parent.is_symlink() for parent in source.parents):
        raise ValueError('LINKED_INPUT_PARENT')
    if source.stat().st_nlink != 1:
        raise ValueError('HARDLINKED_INPUT')
    check_layout(state)
    snapshot=source_snapshot(source)
    verify_engine()
    if source.suffix.lower() in {'.docx', '.pdf'}:
        from document_gateway import prepare_document
        return prepare_document(source, snapshot, state, policy, document_rules_path)
    if document_rules_path is not None:
        policy = table_context_policy(document_rules_path, policy)
    tables = []
    if source.suffix.lower() == '.csv':
        tables.append(pd.read_csv(io.BytesIO(snapshot), dtype=str, keep_default_na=False))
    else:
        from openpyxl import load_workbook
        workbook = load_workbook(io.BytesIO(snapshot), read_only=True, data_only=True, keep_links=False)
        try:
            import importlib
            import excel_headers
            workbook_tables = importlib.reload(excel_headers).workbook_tables
            def known_header(header):
                return (detect_column_entity_type(header) or detect_optional_column_entity_type(header)
                        or financial_label(header) or payroll_kind(header) or business_number_label(header)
                        or policy['business_context'] == 'keep' and business_context_label(header))
            for headers, values in workbook_tables(workbook, known_header):
                tables.append(pd.DataFrame(values, columns=headers).fillna('').astype(str))
        finally:
            workbook.close()
    private = state / 'private'
    private.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(private, 0o700)
    staged = []
    with UnifiedIdentityStore() as identities:
        combined = identities.mapping
        for table in tables:
            if table.columns.duplicated().any():
                raise ValueError('DUPLICATE_INPUT_HEADERS')
            aliases = set()
            for header in table.columns:
                entity = detect_column_entity_type(str(header))
                if entity and entity.value not in {'salary', 'job_title'}:
                    for value in table[header]:
                        aliases.update(part.strip() for part in re.split(r'[、,，;；]', str(value)) if part.strip())
            kinds = []
            labels, preserved = [], {}
            for column_index, header in enumerate(table.columns):
                label = str(header).strip().lower()
                confirmed_label = financial_label(header)
                business_label = business_number_label(header)
                period = payroll_kind(header)
                if period == 'payroll_month' and policy['payroll_period'] == 'keep' and any(
                        payroll_value(value, 'payroll_period') not in {'', HIDDEN} for value in table[header]):
                    period = 'payroll_period'
                kind = detect_column_entity_type(str(header)) or detect_optional_column_entity_type(str(header))
                context_label = business_context_label(header)
                if context_label and policy['business_context'] == 'keep' and not confirmed_label:
                    kinds.append('business_context')
                    labels.append(context_label)
                    preserved[column_index] = table[header].astype(str).tolist()
                    table[header] = HIDDEN
                elif period and policy['payroll_period'] == 'keep':
                    kinds.append(period)
                    labels.append(PERIOD_LABELS[period])
                    preserved[column_index] = [payroll_value(value, period) for value in table[header]]
                elif kind or confirmed_label:
                    entity = 'salary' if confirmed_label else kind.value
                    keep_amount = (entity == 'salary' and policy['salary'] == 'keep' and not re.search(
                        r'卡|账号|账户|标识|证件|手机号|电话|邮箱|编号|工号|account|card|phone|email|(?:^|_)id(?:$|_)', str(header), re.I))
                    kinds.append('salary_number' if keep_amount else entity)
                    labels.append(confirmed_label if policy['salary_labels'] == 'keep' and entity == 'salary' else None)
                    if keep_amount:
                        preserved[column_index] = [salary_number(str(value)) for value in table[header]]
                elif str(header).strip().lower() in NUMERIC:
                    kinds.append('number')
                    labels.append(None)
                elif business_label and policy['salary'] == 'keep':
                    kinds.append('number')
                    labels.append(business_label if policy['salary_labels'] == 'keep' and
                                  (not re.search(r'\d', business_label) or policy['payroll_period'] == 'keep') else None)
                    preserved[column_index] = [salary_number(str(value)) for value in table[header]]
                elif policy['salary_labels'] == 'keep' and any(business_metric_value(v) != HIDDEN for v in table[header]):
                    kinds.append('business_metric')
                    labels.append('指标')
                    preserved[column_index] = [business_metric_value(v) for v in table[header]]
                else:
                    kinds.append('hidden')
                    labels.append(None)
                    table[header] = HIDDEN
            masked = anonymize_dataframe(table, seed_mapping=combined, require_unique_people=True,
                                         allow_unverified_people=True, anonymize_job_title=True,
                                         anonymize_salary=policy['salary'] != 'keep')
            combined = masked.mapping
            from privacy_data_agent.anonymizer import AnonymizerState
            context_state = AnonymizerState(seed_mapping=combined)
            rows = []
            for row_index, row in enumerate(masked.dataframe.fillna('').astype(str).values.tolist()):
                row = [preserved[index][row_index] if index in preserved else value for index, value in enumerate(row)]
                row = [prepare_business_context(value, context_state, policy['salary'] != 'keep', aliases)
                       if kind == 'business_context' else value for value, kind in zip(row, kinds)]
                rows.append([value if not value or TOKEN.fullmatch(value) or kind in {'number', 'salary_number'} and re.fullmatch(r'-?\d+(?:\.\d+)?', value)
                             or kind in PERIOD_LABELS and payroll_value(value, kind) == value
                             or kind == 'business_metric' and business_metric_value(value) == value
                             or kind == 'business_context'
                             else HIDDEN for value, kind in zip(row, kinds)])
            combined = context_state.to_mapping_file()
            audit_prepared(rows, kinds, policy)
            headers = [f'field_{index+1}_{kind}' for index, kind in enumerate(kinds)]
            columns = [{'field': field, 'kind': kind, 'label': label} for field, kind, label in zip(headers, kinds, labels)]
            audit_columns(columns, headers, policy)
            staged.append((headers, rows, columns))
        if not staged:
            raise ValueError('NO_VISIBLE_TABLE')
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
                                        'policy':policy, 'columns':columns}
                         for name, (_, _, columns) in zip(outputs, staged)})
        fd, pending = tempfile.mkstemp(dir=private)
        with os.fdopen(fd, 'w') as stream: json.dump(manifest, stream)
        os.replace(pending, index)
    if display_settings:
        from local_dashboard import migrate_dashboard
        migrate_dashboard(display_settings['dashboard_dir'], state)
    return {'status':'prepared', 'anonymizer_version':VERSION, 'applied_policy':policy, 'prepared_files':outputs,
            'data_rows':sum(len(rows) for _, rows, _ in staged)}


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
    item = sub.add_parser('launch'); item.add_argument('client', choices=['codex','claude']); item.add_argument('args', nargs=argparse.REMAINDER)
    item = sub.add_parser('login'); item.add_argument('client', choices=['codex','claude'])
    args = parser.parse_args()
    try:
        if args.action == 'prepare':
            result = prepare(args.source, args.state, {
                'salary':'keep' if args.keep_salary else 'mask',
                'payroll_period':'keep' if args.keep_payroll_period else 'mask',
                'salary_labels':'keep' if args.keep_salary_labels else 'mask'})
        elif args.action == 'init': init_state(args.state); result = {'status':'initialized','workspace':str(args.state / 'workspace')}
        elif args.action=='login':return launch(args.client,args.state,[],login=True)
        else: return launch(args.client, args.state, args.args)
        print(json.dumps(result, ensure_ascii=False)); return 0
    except Exception:
        print('{"status":"blocked","reason":"LOCAL_PRIVACY_CHECK_FAILED"}'); return 1


if __name__ == '__main__':
    raise SystemExit(main())
