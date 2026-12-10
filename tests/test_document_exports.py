from io import BytesIO
import json
from pathlib import Path

from docx import Document
from streamlit.testing.v1 import AppTest
import streamlit as st

from privacy_data_agent import identity_store
from privacy_data_agent.document_exports import prepare_document_upload


def source():
    doc = Document(); doc.add_paragraph('项目代号：PrivateProject；手机号：13800138000；交付8个项目。')
    out = BytesIO(); doc.save(out); out.name = 'synthetic.docx'; out.size = len(out.getvalue()); return out


def test_local_export_subset_pair_names_repeated_ids_and_unverified_names(tmp_path, monkeypatch):
    registry = tmp_path / 'identity/mapping.local.json'
    monkeypatch.setattr(identity_store, 'identity_mapping_path', lambda: registry)
    a = prepare_document_upload('synthetic.docx', source().getvalue(), {'mode': 'combined', 'terms': ['PrivateProject']})
    b = prepare_document_upload('synthetic.docx', source().getvalue(), {'mode': 'combined', 'terms': ['PrivateProject']})
    assert a['text'] == b['text'] and a['download_name'] != b['download_name']
    assert a['download_name'].removesuffix('_anonymized.txt') == a['mapping_name'].removesuffix('_mapping.local.json')
    assert 'PrivateProject' not in a['text'] and '13800138000' not in a['text']
    assert '交付8个项目' in a['text']
    assert registry.is_file()
    assert all(e['token'] in a['text'] for e in json.loads(a['mapping_json'])['entries'])


def test_word_pdf_tab_processes_local_terms_and_exposes_only_text_download(tmp_path, monkeypatch):
    monkeypatch.setattr(identity_store, 'identity_mapping_path', lambda: tmp_path / 'identity.json')
    original = st.file_uploader
    def upload(*args, **kwargs):
        if kwargs.get('key') == 'document_local_file': return source()
        return original(*args, **kwargs)
    monkeypatch.setattr(st, 'file_uploader', upload)
    app = AppTest.from_file(str(Path(__file__).parents[1] / 'src/privacy_data_agent/web_app.py')).run()
    assert any('Word/PDF' in tab.label for tab in app.tabs)
    app.radio(key='document_local_mode').set_value('自动识别 + 指定词语')
    app.text_area(key='document_local_terms').set_value('PrivateProject')
    app.button(key='document_local_start').click().run()
    assert not app.exception and not app.error
    result = app.session_state.document_local_result
    assert 'PrivateProject' not in result['text'] and '13800138000' not in result['text']
    assert result['mode'] == 'combined' and result['download_name'].endswith('_anonymized.txt')
    app.text_area(key='document_local_terms').set_value('different').run()
    assert app.session_state.document_local_result is None
    app.radio(key='document_local_mode').set_value('仅指定词语').run()
    assert app.checkbox(key='document_local_salary').disabled


def test_cli_document_command_uses_local_rules_file(tmp_path):
    from typer.testing import CliRunner
    from privacy_data_agent.cli import app
    raw = tmp_path / 'input.docx'; raw.write_bytes(source().getvalue())
    rules = tmp_path / 'rules.local.json'; rules.write_text(json.dumps({'mode': 'combined', 'terms': ['PrivateProject']}))
    output = tmp_path / 'out'
    result = CliRunner().invoke(app, ['prepare-document', str(raw), '--rules', str(rules), '--new-ids', '-o', str(output)])
    assert result.exit_code == 0, result.output
    files = list(output.glob('*_anonymized.txt')); assert len(files) == 1
    assert 'PrivateProject' not in files[0].read_text() and '13800138000' not in files[0].read_text()
    assert 'PrivateProject' not in result.output and '13800138000' not in result.output


def test_keep_salary_does_not_reapply_old_amount_mapping(tmp_path, monkeypatch):
    monkeypatch.setattr(identity_store, 'identity_mapping_path', lambda: tmp_path / 'identity.json')
    doc = Document(); doc.add_paragraph('工资：18000元；交付8个项目。'); out = BytesIO(); doc.save(out)
    a = prepare_document_upload('salary.docx', out.getvalue())
    b = prepare_document_upload('salary.docx', out.getvalue(), mask_salary=False)
    assert '18000' not in a['text'] and '18000' in b['text']
