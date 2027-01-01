"""Engine 1.16.1: role headers, names in CSV remarks and in running text. Every value is synthetic."""
import pandas as pd
import pytest

from privacy_data_agent.anonymizer import anonymize_dataframe
from privacy_data_agent.detectors import detect_column_entity_type
from privacy_data_agent.models import EntityType
from privacy_data_agent.text_anonymizer import anonymize_text


@pytest.mark.parametrize('header', ['直属上级', '主管', '直接主管', '面试官', '导师', '师傅', '销售员', '业务员', '户名',
                                    '开户名', '名字', '直属Leader'])
def test_role_headers_name_people(header):
    assert detect_column_entity_type(header) == EntityType.EMPLOYEE


@pytest.mark.parametrize('header', ['是否主管', '是否导师', '主管部门', '主管单位', '客户名', '商户名', '项目名字', '主管级别'])
def test_other_headers_do_not(header):
    assert detect_column_entity_type(header) != EntityType.EMPLOYEE


def test_a_name_column_covers_mentions_in_csv_remarks():
    frame = pd.DataFrame({'姓名': ['张测甲', '王测乙'], '备注': ['王测乙协助', '联系张测甲']})
    result = anonymize_dataframe(frame).dataframe
    assert result['备注'].tolist() == [result['姓名'][1] + '协助', '联系' + result['姓名'][0]]


def people(text):
    return {entry.original for entry in anonymize_text(text).mapping.entries if entry.entity_type == EntityType.EMPLOYEE}


@pytest.mark.parametrize('text,name', [
    ('程晓东已提交离职申请。', '程晓东'), ('于海洋的合同到期。', '于海洋'), ('方志强负责交付。', '方志强'),
    ('万佳怡入职满一年。', '万佳怡'), ('张测甲本月绩效为A', '张测甲'), ('王小明本月绩效为A', '王小明'),
    ('高建国主持会议', '高建国'), ('陈思远负责交付', '陈思远'), ('请确认，于海洋已离职。', '于海洋'),
    ('张三加薪到25000', '张三'), ('张三说明天提交', '张三'), ('赵丽经理反馈', '赵丽')])
def test_names_in_running_text_are_replaced_whole(text, name):
    found = people(text)
    assert name in found and not any(len(item) > len(name) and name in item for item in found)


@pytest.mark.parametrize('text', [
    '付款人负责确认金额。', '程序员已提交代码。', '高风险岗位负责人待定。', '方案由各部门提交。', '高级经理主持本次会议。',
    '安全部本月完成检查。', '单位已提交材料。', '高管们表示同意。', '解决方提交了报告。', '董事会主持审议。'])
def test_business_sentences_gain_no_names(text):
    assert not people(text)
