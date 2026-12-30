"""Sensitive wording in documents, and random tables, as standing regression checks (synthetic data only)."""
import io
import json
from pathlib import Path
import sys

from docx import Document
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import safe_files as safe
import fuzz_tables


def masked(text, mask_salary=True):
    from privacy_data_agent.document_preparation import prepare_document_text
    document, buffer = Document(), io.BytesIO()
    document.add_paragraph(text); document.save(buffer)
    result = prepare_document_text(buffer.getvalue(), '.docx', None, safe.MappingFile(), mask_salary)
    output, mapping = safe.mask_missed_identifiers(result.text, result.mapping, mask_salary)
    safe.audit_prepared([[line] for line in output.splitlines() if line.strip()], ['document_text'],
                        {'salary': 'mask' if mask_salary else 'keep'})
    assert '\x01' not in json.dumps(mapping.model_dump(mode='json'))
    return output


@pytest.mark.parametrize('text,secret', [
    ('姓 名：王 小 明', '王 小 明'), ('姓名：John Smith', 'John'), ('Wang Xiaoming 负责', 'Xiaoming'), ('买买提·艾力请假', '买买提'),
    ('家住杭州市西湖区文三路100号5幢301室', '文三路'), ('地址：浙江省某某小区', '某某小区'), ('月薪为15000元', '15000'),
    ('期望薪资：15000-20000元', '20000'), ('期望薪资：15k-20k', '20k'), ('年薪约30万', '30万'), ('工资从8,000元调到9,500元', '9,500'),
    ('出生年月：1990年1月', '1990'), ('密码：Abc12345', 'Abc12345'), ('key sk-abcdefghijklmnop1234', 'sk-abc')])
def test_document_wording_is_masked(text, secret):
    assert secret not in masked(text)


@pytest.mark.parametrize('text', [
    '工资于2025年1月发放', '奖金分3档', '薪资涨幅5%', '项目第3阶段于2026-01-02完成', '完成12个任务', 'Project Plan 已完成',
    '提成比例为10%', '补贴政策见第5条', '工资表共120人', '按月薪的1.5倍计算'])
def test_ordinary_wording_is_untouched(text):
    assert masked(text) == text


def test_salary_can_be_kept_on_request():
    assert masked('月薪为15000元', mask_salary=False) == '月薪为15000元'


@pytest.mark.parametrize('seed', [1, 2, 3])
def test_random_tables_neither_crash_nor_leak(monkeypatch, seed):
    outcomes, problems = fuzz_tables.run(300, seed, monkeypatch.setattr)
    assert outcomes['ok'] > 150 and not problems, list(problems)
