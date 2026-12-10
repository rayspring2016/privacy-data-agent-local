"""Offline RapidOCR with bundled, verified models and no fallback engine."""
from functools import lru_cache
import hashlib
from pathlib import Path


MODEL_DIR = Path(__file__).with_name('ocr_models')
MODELS = {
    'Det': ('PP-OCRv6_det_small.onnx', '090f04abcd9d9a7498bc4ebf677e4cb9bdce1fe4197ddb7e529f1ef44e1ff94f'),
    'Cls': ('ch_ppocr_mobile_v2.0_cls_mobile.onnx', 'e47acedf663230f8863ff1ab0e64dd2d82b838fceb5957146dab185a89d6215c'),
    'Rec': ('PP-OCRv6_rec_small.onnx', '6f327246b50388f3c176ae304bd95767ea6dc0c9ae92153ef8cbe210b3c14884'),
}


@lru_cache(maxsize=1)
def _get_ocr_engine():
    params = {'EngineConfig.onnxruntime.intra_op_num_threads': 4,
              'EngineConfig.onnxruntime.inter_op_num_threads': 1,
              'Global.log_level': 'error'}
    for stage, (filename, digest) in MODELS.items():
        path = MODEL_DIR / filename
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError('DOCUMENT_OCR_REQUIRED')
        params[stage + '.model_path'] = str(path)
    from rapidocr import RapidOCR
    return RapidOCR(params=params)


def ocr_image(content):
    try:
        result = _get_ocr_engine()(content)
        text = '\n'.join(line.strip() for line in (result.txts or []) if line.strip())
        if not text:
            raise ValueError('DOCUMENT_OCR_REQUIRED')
        return text
    except Exception:
        raise ValueError('DOCUMENT_OCR_REQUIRED') from None
