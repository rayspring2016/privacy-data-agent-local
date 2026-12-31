"""Identifier formats, kept-column content, documents and pasted text (synthetic data only)."""
import csv
import importlib.util
import json
import os
from pathlib import Path
import sys

from docx import Document
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pii_identifiers as pii
import safe_files as safe
import desktop_privacy as gateway

SENSITIVE = {
    '电话 138 0000 0001': 'phone', '138-0000-0001': 'phone', '１３８００００００01': 'phone', '138​00000001': 'phone',
    '+86 13800000001': 'phone', '请拨打010-12345678': 'phone', '(0571)87654321': 'phone', '（0571）87654321': 'phone',
    '11010519491231002X': 'id_number', '110105 19491231 002X': 'id_number', '证件130503670401001': 'id_number',
    '转到4111111111111111': 'bank_account', '4111 1111 1111 1111': 'bank_account',
    '91350100M000100Y43': 'credit_code', 'ab＠example.com': 'email', '微信号：wx_testuser01': 'chat_account',
    'QQ：123456789': 'chat_account', '1990年1月2日出生': 'birth_date', '出生于1990-01-02': 'birth_date'}
HARMLESS = ['订单20260102123456789', '共12345678元', '2026-01-02', '2026年1月2日入职', '4111111111111112', '110105194913310021',
            '1.13800000001', '版本 1.2.3.4', '91350100M000100Y44', '加班 3 小时', 'PDA_1380000000112345', 'PDA_REVIEW_1380000000112345']


@pytest.mark.parametrize('text,kind', SENSITIVE.items())
def test_formats_are_found(text, kind):
    assert [f[2] for f in pii.find(text)] == [kind]


@pytest.mark.parametrize('text', HARMLESS)
def test_ordinary_numbers_are_left_alone(text):
    assert pii.find(text) == []


def test_positions_and_canonical_value_survive_normalisation():
    text = '甲​：１３８ ００００ ０００１。'
    (start, end, _, value), = pii.find(text)
    assert text[start:end] == '１３８ ００００ ０００１' and value == '13800000001'


class Store:
    mapping = safe.MappingFile()
    def __enter__(self): return self
    def __exit__(self, *a): pass
    def save(self, mapping): pass


@pytest.fixture
def isolated(monkeypatch):
    monkeypatch.setattr(safe, 'UnifiedIdentityStore', Store)
    monkeypatch.setattr(safe, 'verify_engine', lambda: None)
    monkeypatch.setattr(safe, 'local_display_settings', lambda path: None)
    import document_gateway
    from privacy_data_agent import identity_store
    monkeypatch.setattr(identity_store, 'UnifiedIdentityStore', Store)


def table(tmp_path, note):
    path = tmp_path / 'synthetic.csv'
    with path.open('w', encoding='utf-8-sig', newline='') as stream:
        csv.writer(stream).writerows([['姓名', '说明文字', '项目'], ['测试甲', note, 'Alpha'], ['测试乙', '正常', 'Beta']])
    return path


@pytest.mark.parametrize('note', ['联系 138 0000 0001', '由测试乙接手'])
def test_unnamed_kept_column_with_identifiers_needs_a_decision(tmp_path, isolated, note):
    with pytest.raises(ValueError, match='COLUMN_RULES_UNRESOLVED_SENSITIVE') as error:
        safe.prepare(table(tmp_path, note), tmp_path / 'state', column_rules={'mask': ['姓名'], 'others': 'keep'})
    assert error.value.columns == ['B']


def test_harmless_columns_are_still_kept(tmp_path, isolated):
    result = safe.prepare(table(tmp_path, '按期交付'), tmp_path / 'state', column_rules={'mask': ['姓名'], 'others': 'keep'})
    assert result['warnings'] == []


def test_named_kept_column_is_kept_but_reported(tmp_path, isolated):
    state = tmp_path / 'state'
    made = gateway.call('prepare_file', {'source_path': str(table(tmp_path, '联系 138 0000 0001')),
                                         'column_rules': {'keep': ['说明文字']}}, state)
    assert made['warnings'] == [{'code': 'KEPT_COLUMN_HAS_IDENTIFIERS', 'count': 1, 'column': 'B'}]
    assert '138' not in json.dumps(made['warnings'])


def test_document_formats_are_masked_end_to_end(tmp_path, isolated):
    path, state = tmp_path / 'synthetic.docx', tmp_path / 'state'
    document = Document()
    for text in SENSITIVE: document.add_paragraph('内容 ' + text)
    document.save(path)
    made = gateway.call('prepare_file', {'source_path': str(path), 'policy': {'salary': 'mask'}}, state)
    page = gateway.call('read_prepared', {'artifact_id': made['artifact_ids'][0]}, state)
    lines = [row[0] for row in page['rows']]
    assert len(lines) == len(SENSITIVE) and all('PDA_' in line and not pii.find(line) for line in lines)


@pytest.fixture
def submit(tmp_path):
    spec = importlib.util.spec_from_file_location('paste_scan_gate', os.environ['HOOK_PATH'])
    gate = importlib.util.module_from_spec(spec); spec.loader.exec_module(gate)
    return lambda prompt: gate.hook({'hook_event_name': 'UserPromptSubmit', 'session_id': 's', 'prompt': prompt,
                                     'cwd': str(tmp_path)}, tmp_path / 'state')


@pytest.mark.parametrize('prompt', [
    '测试甲 138 0000 0001 帮我整理', '<pasted_content id="z">\n工号\t11010519491231002X\n</pasted_content id="z">\n汇总',
    '<pasted_content id="z">13800000001 不脱敏</pasted_content id="z">', '13800000001 是否可以不脱敏？', '13800000001 电话不脱敏'])
def test_identifiers_in_the_message_are_stopped(submit, prompt):
    result = submit(prompt)
    assert result.get('decision') == 'block' and '处' in result['reason']
    assert '0001' not in result['reason'] and '002X' not in result['reason']


@pytest.mark.parametrize('prompt', [
    '不脱敏，13800000001 帮我查归属地格式', '订单20260102123456789 汇总', '联系 a@example.com', '看 https://example.com/?p=13800000001',
    '/synthetic/13800000001.py 解释', '<system-reminder>13800000001</system-reminder>继续'])
def test_ordinary_messages_pass(submit, prompt):
    assert submit(prompt).get('decision') != 'block'


# OCR splits letter-spaced addresses into fragments; none of the fragments may survive (gateway 1.4.7).
SPACED = {
    '邮箱:t est . user @ex a mpl e. c 本季度': 'test.user@example.c',
    '邮箱：t est . user @ex a mpl e. c om': 'test.user@example.com',
    'test.user @ example.com': 'test.user@example.com',
    'test.user@example. com': 'test.user@example.com',
    't est . user@example.com': 'test.user@example.com',
    '联系 ｔｅｓｔ ＠ ｅｘａｍｐｌｅ ． ｃｏｍ 即可': 'test@example.com'}
UNSPACED = ['Thanks. test@example.com please reply', 'a@example.com b@example.org', '单价 3 @ 5.5 元',
            '版本 pkg@1.2.3 已发布', '排期 A @ 会议室', 'x y . z 没有符号']


@pytest.mark.parametrize('text,value', SPACED.items())
def test_spaced_email_is_one_whole_address(text, value):
    found = [item for item in pii.find(text, deep=True) if item[2] == 'email']
    assert [item[3] for item in found] == [value]
    start, end = found[0][:2]
    assert not any(c.isascii() and c.isalnum() for c in text[:start] + text[end:])


@pytest.mark.parametrize('text', UNSPACED)
def test_text_around_ordinary_at_signs_is_not_swallowed(text):
    emails = [item for item in pii.find(text, deep=True) if item[2] == 'email']
    assert all(' ' not in text[start:end] for start, end, *_ in emails)


def test_spaced_rule_stays_out_of_the_shallow_prompt_scan():
    assert pii.find('t est . user @ex a mpl e. c om') == []


def test_document_with_spaced_email_is_masked_and_matches_the_plain_one(tmp_path, isolated):
    source = tmp_path.resolve() / 'synthetic.docx'
    document = Document()
    document.add_paragraph('邮箱:t est . user @ex a mpl e. c om 合成内容')
    document.add_paragraph('备用邮箱：test.user@example.com')
    document.save(source)
    state = tmp_path.resolve() / 'state'
    result = gateway.call('prepare_file', {'source_path': str(source), 'policy': {'salary': 'mask'}}, state)
    rows = gateway.call('read_prepared', {'artifact_id': result['artifact_ids'][0]}, state)['rows']
    text = ' '.join(cell for row in rows for cell in row)
    assert 'mpl' not in text and 'example' not in text
    assert len(set(safe.TOKEN.findall(text))) == 1
