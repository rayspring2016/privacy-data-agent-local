"""Many label words in one paragraph must not make the final audit fail (synthetic only)."""
from io import BytesIO

from docx import Document

from privacy_data_agent.document_preparation import prepare_document_text


def docx_bytes(text):
    doc = Document(); doc.add_paragraph(text)
    buf = BytesIO(); doc.save(buf)
    return buf.getvalue()


def test_five_labelled_fields_pass_the_audit():
    text = '联系人 张三丰 手机 13800138001 邮箱 zsf@example.com 电话 13800138002 微信 13800138003 传真 13800138004'
    prepared = prepare_document_text(docx_bytes(text), '.docx')
    for secret in ('张三丰', '13800138001', 'zsf@example.com', '13800138004'):
        assert secret not in prepared.text


def test_three_labelled_fields_unchanged():
    prepared = prepare_document_text(docx_bytes('联系人 张三丰 手机 13800138001 邮箱 zsf@example.com'), '.docx')
    assert '13800138001' not in prepared.text and 'zsf@example.com' not in prepared.text
