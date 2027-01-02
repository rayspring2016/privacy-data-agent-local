"""Synthetic regression for an explicit PDF release followed by OCR failure."""
import importlib.util
import json
import os
from pathlib import Path
import pytest

@pytest.fixture
def flow(tmp_path):
    spec = importlib.util.spec_from_file_location('qa_hook_pdf_ocr', os.environ['HOOK_PATH'])
    gate = importlib.util.module_from_spec(spec); spec.loader.exec_module(gate)
    gate.DISPLAY_MARKER = tmp_path / 'display.json'
    state = tmp_path / 'state'
    pdf = tmp_path / '扫描 件 (A).pdf'; pdf.write_bytes(b'%PDF-1.4 synthetic scan only')
    def event(kind, **args):
        return gate.hook(dict(hook_event_name=kind, session_id='pdf-ocr-release', cwd=str(tmp_path), **args), state)
    def prompt(text): return event('UserPromptSubmit', prompt=text)
    def read(): return event('PreToolUse', tool_name='Read', tool_input={'file_path': str(pdf)})
    def failed():
        return event('PostToolUse', tool_name='mcp__local_privacy__prepare_file', tool_input={'source_path': str(pdf)},
                     tool_response={'isError': True, 'content': [{'type': 'text', 'text': '错误码：DOCUMENT_OCR_REQUIRED'}]})
    def value(): return json.loads(next(state.glob('*.json')).read_text())
    return pdf, prompt, read, failed, value

def denied(result): return result.get('hookSpecificOutput', {}).get('permissionDecision') == 'deny'

def test_explicit_release_survives_ocr_failure(flow):
    pdf, prompt, read, failed, value = flow
    prompt(f'指定扫描 PDF {pdf}'); prompt('放行')
    assert not denied(read())
    failed(); state = value()
    assert state['inputs'][0]['role'] == 'safe'
    assert state['failed'] is False and state['failed_inputs'] == []
    assert state['prepare_failures'][str(pdf)] == 'DOCUMENT_OCR_REQUIRED'
    assert not denied(read())
