from contextlib import nullcontext
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
import sys

import fitz
import pytest
from docx import Document

from privacy_data_agent import document_preparation as dp
from privacy_data_agent.models import MappingFile


def scanned_document(suffix, native='Native body'):
    with fitz.open() as source:
        page = source.new_page(width=450, height=100)
        page.insert_text((20, 50), 'Synthetic image text', fontsize=22)
        image = page.get_pixmap().tobytes('png')
    if suffix == '.pdf':
        with fitz.open() as document:
            page = document.new_page(width=500, height=220)
            page.insert_text((20, 30), native)
            page.insert_image(fitz.Rect(20, 80, 470, 180), stream=image)
            return document.tobytes()
    document = Document()
    document.add_paragraph(native)
    document.add_picture(BytesIO(image))
    output = BytesIO(); document.save(output)
    return output.getvalue()


@pytest.fixture
def rapid(monkeypatch):
    calls = []
    output = SimpleNamespace(txts=['RapidOCR synthetic', 'Phone: 13800138000'])

    class Engine:
        def __init__(self, **kwargs):
            calls.append(kwargs)

        def __call__(self, content):
            assert isinstance(content, bytes)
            if getattr(output, 'error', None):
                raise output.error
            return output

    monkeypatch.setitem(sys.modules, 'rapidocr', SimpleNamespace(RapidOCR=Engine))
    module = sys.modules.get('privacy_data_agent.local_ocr')
    if module and hasattr(module._get_ocr_engine, 'cache_clear'):
        module._get_ocr_engine.cache_clear()
    yield output, calls
    module = sys.modules.get('privacy_data_agent.local_ocr')
    if module and hasattr(module._get_ocr_engine, 'cache_clear'):
        module._get_ocr_engine.cache_clear()


@pytest.mark.parametrize('suffix', ['.pdf', '.docx'])
def test_image_text_uses_rapidocr_before_anonymization(suffix, rapid, monkeypatch):
    def forbid_tesseract(*args, **kwargs):
        pytest.fail('Tesseract must not be used as fallback')
    monkeypatch.setattr(fitz.Page, 'get_textpage_ocr', forbid_tesseract)
    result = dp.prepare_document_text(scanned_document(suffix), suffix)
    assert 'Native body' in result.text
    assert 'RapidOCR synthetic' in result.text
    assert '13800138000' not in result.text and 'PDA_' in result.text
    assert len(rapid[1]) == 1


@pytest.mark.parametrize('suffix', ['.pdf', '.docx'])
def test_native_text_does_not_import_ocr(suffix, monkeypatch):
    monkeypatch.setitem(sys.modules, 'rapidocr', None)
    if suffix == '.pdf':
        with fitz.open() as document:
            document.new_page().insert_text((20, 50), 'Native body')
            content = document.tobytes()
    else:
        document = Document(); document.add_paragraph('Native body')
        output = BytesIO(); document.save(output); content = output.getvalue()
    assert dp.extract_document_text(content, suffix) == 'Native body'


def test_model_paths_are_local_and_cpu_threads_match_benchmark(rapid):
    dp.prepare_document_text(scanned_document('.pdf'), '.pdf')
    params = rapid[1][0]['params']
    for stage in ['Det', 'Cls', 'Rec']:
        assert Path(params[stage + '.model_path']).is_file()
    assert params['EngineConfig.onnxruntime.intra_op_num_threads'] == 4
    assert params['EngineConfig.onnxruntime.inter_op_num_threads'] == 1


def test_missing_models_block_before_engine_creation(rapid, tmp_path, monkeypatch):
    from privacy_data_agent import local_ocr
    monkeypatch.setattr(local_ocr, 'MODEL_DIR', tmp_path)
    with pytest.raises(ValueError, match='^DOCUMENT_OCR_REQUIRED$'):
        dp.prepare_document_text(scanned_document('.pdf'), '.pdf')
    assert not rapid[1]


def test_corrupt_model_blocks_before_engine_creation(rapid, tmp_path, monkeypatch):
    from privacy_data_agent import local_ocr
    for filename, _ in local_ocr.MODELS.values():
        (tmp_path / filename).write_bytes(b'not a model')
    monkeypatch.setattr(local_ocr, 'MODEL_DIR', tmp_path)
    with pytest.raises(ValueError, match='^DOCUMENT_OCR_REQUIRED$'):
        dp.prepare_document_text(scanned_document('.pdf'), '.pdf')
    assert not rapid[1]


def test_missing_dependency_blocks_instead_of_falling_back(monkeypatch):
    from privacy_data_agent import local_ocr
    local_ocr._get_ocr_engine.cache_clear()
    monkeypatch.setitem(sys.modules, 'rapidocr', None)
    with pytest.raises(ValueError, match='^DOCUMENT_OCR_REQUIRED$'):
        dp.prepare_document_text(scanned_document('.pdf'), '.pdf')


@pytest.mark.parametrize('failure', ['exception', 'empty'])
def test_gateway_ocr_failure_publishes_no_partial_document(failure, rapid, tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / 'tools/desktop_gateway'))
    import document_gateway
    import safe_files
    identities = SimpleNamespace(mapping=MappingFile(), save=lambda mapping: None)
    monkeypatch.setattr(document_gateway, 'UnifiedIdentityStore', lambda: nullcontext(identities))
    if failure == 'empty':
        rapid[0].txts = None
    else:
        rapid[0].error = RuntimeError('synthetic private engine error')
    state = tmp_path / 'state'
    with pytest.raises(ValueError, match='^DOCUMENT_OCR_REQUIRED$'):
        document_gateway.prepare_document(tmp_path / 'synthetic.pdf', scanned_document('.pdf'), state,
                                          safe_files.validate_policy({}))
    assert not list((state / 'workspace/prepared').glob('*'))
    assert not (state / 'private/published.json').exists()
