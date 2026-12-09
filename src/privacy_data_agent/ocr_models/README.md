# Bundled offline OCR models

RapidOCR 3.10.0, ONNX Runtime CPU. Model files match RapidOCR 3.10.0
`default_models.yaml` and the models used in the local synthetic benchmark.

| File | SHA-256 |
|---|---|
| PP-OCRv6_det_small.onnx | 090f04abcd9d9a7498bc4ebf677e4cb9bdce1fe4197ddb7e529f1ef44e1ff94f |
| PP-OCRv6_rec_small.onnx | 6f327246b50388f3c176ae304bd95767ea6dc0c9ae92153ef8cbe210b3c14884 |
| ch_ppocr_mobile_v2.0_cls_mobile.onnx | e47acedf663230f8863ff1ab0e64dd2d82b838fceb5957146dab185a89d6215c |

Official distribution prefix:
`https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.10.0/onnx/`
Detection and recognition files are under `PP-OCRv6/det/` and `PP-OCRv6/rec/`;
the classification file is under `PP-OCRv4/cls/`.
All three hashes are checked before initializing the OCR engine. Business
document processing never downloads models. See LICENSE and MODEL_LICENSES.md
for upstream licensing and attribution.
