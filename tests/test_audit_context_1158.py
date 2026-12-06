from io import BytesIO
from docx import Document
from privacy_data_agent.document_preparation import prepare_document_text, audit_document_text

def word(text):
    d=Document();d.add_paragraph(text);o=BytesIO();d.save(o);return o.getvalue()

def test_standalone_department_is_masked_before_per_row_audit():
    r=prepare_document_text(word('Public intro\nSMB 苏州 1 组\nPublic end'),'.docx')
    assert 'SMB 苏州 1 组' not in r.text
    for line in r.text.splitlines():audit_document_text(line)

def test_overlapping_name_is_not_partially_published():
    r=prepare_document_text(word('Intro\n万俟明华强\nEnd'),'.docx')
    assert '万俟明' not in r.text
    for line in r.text.splitlines():audit_document_text(line)
