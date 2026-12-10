from io import BytesIO
import pytest
from docx import Document
from privacy_data_agent.models import MappingFile, MappingEntry, EntityType
from privacy_data_agent.document_preparation import prepare_document_text, audit_document_text

def word(text):
    d=Document(); d.add_paragraph(text); out=BytesIO(); d.save(out); return out.getvalue()

def test_polluted_history_does_not_destroy_business_text():
    seed=MappingFile(entries=[MappingEntry(entity_type=EntityType.EMPLOYEE,original=s,token='PDA_'+f'{i:016X}') for i,s in enumerate(['1','f','，','主','招聘'],1)])
    text='offer 12人，招聘入口上线，主要目标完成。'
    result=prepare_document_text(word(text),'.docx',seed_mapping=seed)
    assert 'offer 12人，招聘入口上线，主要' in result.text

def test_audit_diagnostics_contain_only_category_and_count():
    with pytest.raises(ValueError) as caught: audit_document_text('phone: 13800138000')
    assert caught.value.args == ('DOCUMENT_AUDIT_FAILED',)
    assert caught.value.diagnostics == {'phone': 1}

def test_pdf_image_ocr_is_anonymized():
    import fitz
    d=fitz.open(); p=d.new_page(); p.insert_text((30,70),'Contact sample@example.test',fontsize=22)
    image=p.get_pixmap(matrix=fitz.Matrix(2,2)).tobytes('png'); d.close()
    d=fitz.open(); p=d.new_page(); p.insert_image(p.rect,stream=image)
    result=prepare_document_text(d.tobytes(),'.pdf'); d.close()
    assert 'sample@example.test' not in result.text
    assert 'PDA_' in result.text

def test_word_image_ocr_is_anonymized():
    import fitz
    d=fitz.open(); p=d.new_page(); p.insert_text((30,70),'Contact sample@example.test',fontsize=22)
    image=p.get_pixmap(matrix=fitz.Matrix(2,2)).tobytes('png'); d.close()
    doc=Document(); doc.add_paragraph('Public body'); doc.add_picture(BytesIO(image))
    out=BytesIO(); doc.save(out)
    result=prepare_document_text(out.getvalue(),'.docx')
    assert 'sample@example.test' not in result.text and 'PDA_' in result.text
