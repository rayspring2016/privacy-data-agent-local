from __future__ import annotations

import codecs
import csv
import json
from io import StringIO
from itertools import islice
from pathlib import Path
from uuid import uuid4

import pandas as pd

from privacy_data_agent.anonymizer import anonymize_dataframe
from privacy_data_agent.detectors import detect_table_header_row
from privacy_data_agent.llm_client import ModelProvider
from privacy_data_agent.mapping_store import save_mapping_file
from privacy_data_agent.models import RunArtifacts
from privacy_data_agent.restorer import restore_report


def read_input_table(input_path: str | Path, header_row: int | None = None) -> pd.DataFrame:
    path = Path(input_path)
    suffix = path.suffix.lower()
    if suffix == ".csv":
        return _read_csv(path, header_row)
    if suffix == ".xlsx":
        return _read_excel(path, header_row)
    if suffix == ".docx":
        return _read_docx(path)
    raise ValueError(f"Unsupported input file type: {path.suffix}")


def decode_csv_bytes(content: bytes) -> str:
    if content.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return content.decode("utf-16")
    for encoding in ("utf-8-sig", "gb18030", "big5"):
        try:
            return content.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ValueError("无法识别 CSV 编码，请另存为 UTF-8 后重试。")


def read_csv_bytes(content: bytes, header_row: int | None = None) -> pd.DataFrame:
    text = decode_csv_bytes(content)
    if header_row is None:
        rows = (row for row in csv.reader(StringIO(text)) if row)  # pandas also skips blank lines
        header_row = detect_table_header_row(list(islice(rows, 50)))
    return pd.read_csv(StringIO(text), header=max(0, header_row - 1), dtype=object)


def _read_csv(path: Path, header_row: int | None) -> pd.DataFrame:
    return read_csv_bytes(path.read_bytes(), header_row)


def _read_excel(path: Path, header_row: int | None) -> pd.DataFrame:
    if header_row is None:
        raw = pd.read_excel(path, header=None, nrows=50, dtype=object)
        header_row = detect_table_header_row(
            [["" if pd.isna(value) else str(value) for value in row] for row in raw.itertuples(index=False)])
    return pd.read_excel(path, header=max(0, header_row - 1))


def _read_docx(path: Path) -> pd.DataFrame:
    from docx import Document
    doc = Document(path)
    texts = [para.text.strip() for para in doc.paragraphs if para.text.strip()]
    return pd.DataFrame({"text": texts})


def build_artifacts(output_dir: Path) -> RunArtifacts:
    run_id = uuid4().hex[:12]
    return RunArtifacts(
        run_id=run_id,
        output_dir=output_dir,
        anonymized_data_path=output_dir / "anonymized.csv",
        mapping_path=output_dir / "mapping.enc.json",
        anonymized_report_path=output_dir / "model_report.anonymized.md",
        restored_report_path=output_dir / "model_report.restored.md",
        manifest_path=output_dir / "run_manifest.json",
    )


def run_analysis(
    input_path: str | Path,
    output_dir: str | Path,
    mapping_key: str,
    provider: ModelProvider,
    instruction: str,
) -> RunArtifacts:
    artifacts = build_artifacts(Path(output_dir))
    artifacts.output_dir.mkdir(parents=True, exist_ok=True)

    source_df = read_input_table(input_path)
    anonymized = anonymize_dataframe(source_df)
    anonymized.dataframe.to_csv(artifacts.anonymized_data_path, index=False)
    save_mapping_file(anonymized.mapping, artifacts.mapping_path, mapping_key)

    anonymized_csv = anonymized.dataframe.to_csv(index=False)
    analysis = provider.analyze(anonymized_csv=anonymized_csv, instruction=instruction)
    artifacts.anonymized_report_path.write_text(analysis.anonymized_report, encoding="utf-8")

    restored_report = restore_report(analysis.anonymized_report, anonymized.mapping)
    artifacts.restored_report_path.write_text(restored_report, encoding="utf-8")

    artifacts.manifest_path.write_text(
        json.dumps(
            {
                "run_id": artifacts.run_id,
                "input_path": str(input_path),
                "anonymized_data_path": str(artifacts.anonymized_data_path),
                "mapping_path": str(artifacts.mapping_path),
                "anonymized_report_path": str(artifacts.anonymized_report_path),
                "restored_report_path": str(artifacts.restored_report_path),
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return artifacts
