from io import BytesIO
import json
from zipfile import ZipFile, ZIP_DEFLATED

import pytest
from docx import Document

from privacy_data_agent.document_preparation import prepare_document_text, extract_document_text, validate_document_rules, audit_document_text
from privacy_data_agent.models import MappingFile, MappingEntry, EntityType
from privacy_data_agent.restorer import restore_report


def word(text):
    doc = Document(); doc.add_paragraph(text)
    out = BytesIO(); doc.save(out)
    return out.getvalue()


def pdf(text='Report phone: 13800138000; email: sample@example.test'):
    import fitz
    doc = fitz.open(); page = doc.new_page(); page.insert_text((30, 70), text)
    data = doc.tobytes(); doc.close(); return data


@pytest.mark.parametrize('suffix,content', [('.docx', word('项目目标：提高交付质量。手机号：13800138000；邮箱：sample@example.test。')), ('.pdf', pdf())])
def test_auto_preserves_body_but_removes_identifiers(suffix, content):
    result = prepare_document_text(content, suffix)
    assert '13800138000' not in result.text and 'sample@example.test' not in result.text
    assert 'PDA_' in result.text
    assert ('提高交付质量' if suffix == '.docx' else 'Report') in result.text
    audit_document_text(result.text, result.rules)


def test_word_split_runs_header_footer_nested_table_textbox_are_extracted():
    doc = Document(); p = doc.add_paragraph(); p.add_run('13800'); p.add_run('138000')
    doc.sections[0].header.paragraphs[0].text = '邮箱：header@example.test'
    doc.sections[0].footer.paragraphs[0].text = '页脚正常说明'
    cell = doc.add_table(rows=1, cols=1).cell(0, 0); cell.add_table(rows=1, cols=1).cell(0, 0).text = '嵌套内容'
    from docx.oxml import parse_xml
    p._p.append(parse_xml('<w:r xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:txbxContent><w:p><w:r><w:t>文本框：13800138000</w:t></w:r></w:p></w:txbxContent></w:r>'))
    out = BytesIO(); doc.save(out)
    result = prepare_document_text(out.getvalue(), '.docx')
    assert '13800138000' not in result.text and 'header@example.test' not in result.text
    assert all(s in result.text for s in ['页脚正常说明', '嵌套内容', '文本框'])


@pytest.mark.parametrize('mode', ['custom', 'combined'])
def test_exact_custom_terms_repeated_longest_first_and_restorable(mode):
    rules = {'mode': mode, 'terms': ['星火', '星火专项', 'Alpha Secret']}
    result = prepare_document_text(word('星火专项：推进交付；星火再次出现；Alpha Secret。'), '.docx', rules=rules)
    assert all(s not in result.text for s in rules['terms'])
    assert restore_report(result.text, result.mapping) == '星火专项：推进交付；星火再次出现；Alpha Secret。'
    audit_document_text(result.text, result.rules)


def test_custom_only_and_combined_have_different_explicit_scope():
    content = word('项目代号：ProjectSecret；手机号：13800138000。')
    custom = prepare_document_text(content, '.docx', rules={'mode': 'custom', 'terms': ['ProjectSecret']})
    combined = prepare_document_text(content, '.docx', rules={'mode': 'combined', 'terms': ['ProjectSecret']})
    assert '13800138000' in custom.text and 'ProjectSecret' not in custom.text
    assert '13800138000' not in combined.text and combined.rules['mode'] == 'combined'


def test_seed_unique_token_is_reused_but_ambiguous_names_are_not_merged():
    seed = MappingFile(entries=[MappingEntry(entity_type=EntityType.PHONE, original='13800138000', token='PDA_AAAAAAAAAAAAAAAA'),
                               MappingEntry(entity_type=EntityType.EMPLOYEE, original='张三', token='PDA_BBBBBBBBBBBBBBBB', identity_key='employee:E1'),
                               MappingEntry(entity_type=EntityType.EMPLOYEE, original='张三', token='PDA_CCCCCCCCCCCCCCCC', identity_key='employee:E2')])
    result = prepare_document_text(word('姓名：张三；手机号：13800138000。'), '.docx', seed_mapping=seed)
    assert 'PDA_AAAAAAAAAAAAAAAA' in result.text
    assert 'PDA_BBBBBBBBBBBBBBBB' not in result.text and 'PDA_CCCCCCCCCCCCCCCC' not in result.text
    assert 'PDA_REVIEW_' in result.text


def test_salary_and_account_are_masked_without_masking_business_quantity():
    result = prepare_document_text(word('工资：18000元；银行卡号：6222000012345678901；计划交付8个项目。'), '.docx')
    assert '18000' not in result.text and '6222000012345678901' not in result.text
    assert '交付8个项目' in result.text


def test_inline_business_word_task_is_not_masked_as_person_name():
    result = prepare_document_text(word('处理任务不够及时；主要承担金融维度分配的常规任务。'), '.docx')
    assert '任务' in result.text and 'PDA_' not in result.text
    audit_document_text(result.text, result.rules)


@pytest.mark.parametrize('rules', [{'mode': 'bad'}, {'mode': 'custom', 'terms': []}, {'mode': 'auto', 'terms': ['x']},
                                  {'mode': 'combined', 'terms': [1]}, {'mode': 'combined', 'terms': ['PDA_']},
                                  {'mode': 'auto', 'unknown': True}])
def test_invalid_rules_fail_closed(rules):
    with pytest.raises(ValueError, match='INVALID_DOCUMENT_RULES'): validate_document_rules(rules)


def test_image_only_pdf_and_mixed_scan_stop_without_partial_result():
    import fitz
    doc = fitz.open(); page = doc.new_page(); page.insert_text((20, 50), 'Public page')
    page = doc.new_page(); pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 20, 20)); pix.clear_with(255)
    page.insert_image(fitz.Rect(0, 0, 100, 100), pixmap=pix)
    with pytest.raises(ValueError, match='DOCUMENT_OCR_REQUIRED'): prepare_document_text(doc.tobytes(), '.pdf')
    doc.close()


def test_word_images_require_ocr_instead_of_silent_omission():
    doc = Document(); doc.add_paragraph('Public text')
    out = BytesIO(); doc.save(out); packed = BytesIO()
    with ZipFile(out) as old, ZipFile(packed, 'w', ZIP_DEFLATED) as new:
        for n in old.namelist(): new.writestr(n, old.read(n))
        new.writestr('word/media/image1.png', b'synthetic image marker')
    with pytest.raises(ValueError, match='DOCUMENT_OCR_REQUIRED'): prepare_document_text(packed.getvalue(), '.docx')


@pytest.mark.parametrize('suffix,content', [('.doc', b'old Word'), ('.pdf', b'broken'), ('.docx', b'broken'), ('.docx', word(''))])
def test_unsupported_corrupt_or_empty_documents_fail(suffix, content):
    with pytest.raises(ValueError): prepare_document_text(content, suffix)


def test_automatic_audit_rejects_unsanitized_identifiers():
    with pytest.raises(ValueError, match='DOCUMENT_AUDIT_FAILED'):
        audit_document_text('phone: 13800138000', validate_document_rules(None))


def test_explicit_salary_keep_and_new_names_do_not_pollute_people_registry(tmp_path, monkeypatch):
    from privacy_data_agent import identity_store
    from privacy_data_agent.document_exports import prepare_document_upload
    registry = tmp_path / 'identities/mapping.local.json'
    monkeypatch.setattr(identity_store, 'identity_mapping_path', lambda: registry)
    result = prepare_document_upload('example.docx', word('姓名：张三；工资：18000元；手机号：13800138000。'), mask_salary=False)
    assert '18000' in result['text'] and '张三' not in result['text'] and '13800138000' not in result['text']
    stored = json.loads(registry.read_text())
    assert stored['people'] == [] and not any(entry['entity_type'] == 'employee' for entry in stored['entries'])


def test_pdf_repeated_terms_all_removed_from_text():
    content = pdf('SecretX phone: 13800138000; SecretX 13800138000')
    result = prepare_document_text(content, '.pdf', rules={'mode': 'combined', 'terms': ['SecretX']})
    assert 'SecretX' not in result.text and '13800138000' not in result.text
    assert result.text.count('PDA_') == 4
