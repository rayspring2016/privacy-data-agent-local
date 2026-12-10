"""Local Streamlit controls; custom sensitive terms never become MCP arguments."""
import hashlib
import json

import streamlit as st

from privacy_data_agent.document_exports import prepare_document_upload


def render_document_privacy():
    st.markdown('### Word / PDF 局部脱敏')
    st.caption('在本机处理，生成供 AI 分析的匿名 TXT；原文件版式不转换。支持 DOCX 和可提取文字的 PDF。含图片、扫描页或嵌入对象时停止，需要先完成本地 OCR。')
    upload = st.file_uploader('选择 Word 或 PDF', type=['docx', 'pdf'], key='document_local_file')
    choices = {'自动识别': 'auto', '自动识别 + 指定词语': 'combined', '仅指定词语': 'custom'}
    label = st.radio('处理方式', list(choices), key='document_local_mode')
    terms = st.text_area('本地指定词语（每行一个）', key='document_local_terms',
                         disabled=choices[label] == 'auto', help='填写姓名、客户、项目代号等完整词语；只在本机使用，不要复制到 AI 对话。')
    if choices[label] == 'custom':
        st.warning('仅替换下方词表，不自动保护其他敏感内容。该结果可能仍含个人信息。')
    else:
        st.caption('自动识别常见姓名、电话、邮箱、证件、部门，以及带标签的工号、客户、银行账号、薪资和个人日期。识别可能遗漏，请在本机核查；未检出不代表没有敏感信息。')
    mask_salary = st.checkbox('隐藏识别到的薪资金额', value=True, key='document_local_salary',
                              disabled=choices[label] == 'custom', help='仅在自动识别或组合模式生效；仅词表模式只替换指定词语。')
    consistent = st.checkbox('沿用本机已有唯一编号', value=True, key='document_local_consistent')
    st.caption('无法唯一确认的姓名使用 PDA_REVIEW_ 待核验编号，不并入统一人员库。自定义词表与匹配文件都只留本机。')
    rules = {'mode': choices[label], 'terms': [] if choices[label] == 'auto' else [term.strip() for term in terms.splitlines() if term.strip()]}
    content = upload.getvalue() if upload else b''
    signature = hashlib.sha256(content + json.dumps([rules, mask_salary, consistent], ensure_ascii=False).encode()).hexdigest()
    if st.session_state.get('document_local_signature') != signature:
        st.session_state.document_local_signature = signature
        st.session_state.document_local_result = None
    if st.button('生成匿名文本', key='document_local_start', disabled=upload is None, type='primary'):
        st.session_state.document_local_result = None
        try:
            st.session_state.document_local_result = prepare_document_upload(upload.name, content, rules, consistent, mask_salary)
        except Exception as error:
            from privacy_data_agent.document_preparation import ERRORS
            code = error.args[0] if type(error) is ValueError and error.args and error.args[0] in ERRORS else 'DOCUMENT_PREPARATION_FAILED'
            messages = {'DOCUMENT_OCR_REQUIRED': '含图片、扫描页或嵌入对象，请先进行本地 OCR。',
                        'DOCUMENT_EMPTY': '没有可处理的文字。', 'DOCUMENT_ENCRYPTED': '文件已加密，请在本机解密后重试。',
                        'INVALID_DOCUMENT_RULES': '请检查词表：每行一个有效词语，仅词表模式不能为空。'}
            st.error(messages.get(code, '文档处理未通过，未生成可交给 AI 的结果。') + f'（{code}）')
    result = st.session_state.get('document_local_result')
    if result:
        st.success(f'匿名文本已生成：{label}，使用 {result["entity_count"]} 个匹配项。')
        if result['review_count']: st.warning(f'{result["review_count"]} 个姓名待核验，不能据此合并人员身份。')
        st.download_button('下载供 AI 使用的匿名文本', result['content'], result['download_name'], 'text/plain', key='document_local_text_download')
        with st.expander('本地核查匿名文本'):
            st.text(result['text'])
        st.warning('以下匹配文件和词表含敏感信息，仅保存在本机，不要上传给 AI。')
        st.download_button('保存本地匹配文件', result['mapping_json'], result['mapping_name'], 'application/json', key='document_local_mapping_download')
        st.download_button('保存本地词表规则（可供本机网关复用）', result['rules_json'], result['rules_name'], 'application/json', key='document_local_rules_download')
