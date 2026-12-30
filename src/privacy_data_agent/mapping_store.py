from __future__ import annotations

import os
from pathlib import Path

import pandas as pd
from cryptography.fernet import Fernet, InvalidToken

from privacy_data_agent.models import EntityType, MappingEntry, MappingFile


def write_private(path: Path, content: bytes) -> None:
    """Originals are readable by the current user only, also when an older file is overwritten."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as stream:
        if os.name == "posix":
            os.fchmod(stream.fileno(), 0o600)
        stream.write(content)


def save_mapping_file(mapping: MappingFile, path: Path, key: str) -> None:
    payload = mapping.model_dump_json().encode("utf-8")
    encrypted = Fernet(key.encode("utf-8")).encrypt(payload)
    write_private(path, encrypted)


def load_mapping_file(path: Path, key: str) -> MappingFile:
    try:
        decrypted = Fernet(key.encode("utf-8")).decrypt(path.read_bytes())
    except InvalidToken as exc:
        raise ValueError("Mapping file cannot be decrypted with PRIVACY_AGENT_KEY") from exc
    return MappingFile.model_validate_json(decrypted.decode("utf-8"))


def save_plain_mapping_file(mapping: MappingFile, path: Path) -> None:
    write_private(path, mapping.model_dump_json(indent=2).encode("utf-8"))


def load_plain_mapping_file(path: Path) -> MappingFile:
    return MappingFile.model_validate_json(path.read_text(encoding="utf-8"))


def save_mapping_table(mapping: MappingFile, path: Path) -> None:
    rows = [
        {"entity_type": entry.entity_type.value, "token": entry.token, "original": entry.original}
        for entry in mapping.entries
    ]
    table = pd.DataFrame(rows, columns=["entity_type", "token", "original"]).to_csv(index=False)
    write_private(path, table.encode("utf-8"))


def load_mapping_table(path: Path) -> MappingFile:
    df = pd.read_csv(path, dtype=str).fillna("")
    entries = [
        MappingEntry(
            entity_type=EntityType(row["entity_type"]),
            token=row["token"],
            original=row["original"],
        )
        for row in df.to_dict(orient="records")
    ]
    return MappingFile(entries=entries)


def load_local_mapping(path: Path) -> MappingFile:
    suffix = path.suffix.lower()
    if suffix == ".csv":
        return load_mapping_table(path)
    if suffix == ".json":
        return load_plain_mapping_file(path)
    raise ValueError("Local restore supports .json mapping files or .csv mapping tables.")
