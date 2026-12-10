import json

import pytest
from pydantic import ValidationError

from privacy_data_agent.models import MappingFile
from privacy_data_agent.web_helpers import restore_report_upload


def test_html_restore_accepts_unused_worksheet_mapping():
    mapping = {
        "entries": [
            {"entity_type": "department", "original": "示例部门", "token": "PDA_AAAAAAAAAAAAAAAA"},
            {"entity_type": "job_title", "original": "示例岗位", "token": "PDA_BBBBBBBBBBBBBBBB"},
            {"entity_type": "worksheet", "original": "示例工作表", "token": "PDA_CCCCCCCCCCCCCCCC"},
        ]
    }
    result = restore_report_upload(
        report_content=b"<h1>PDA_AAAAAAAAAAAAAAAA</h1><p>PDA_BBBBBBBBBBBBBBBB</p>",
        report_filename="example.html",
        mapping_filename="example.json",
        mapping_content=json.dumps(mapping).encode("utf-8"),
    )
    assert result["content"].decode("utf-8") == "<h1>示例部门</h1><p>示例岗位</p>"
    assert result["filename"] == "example.restored.html"


def test_mapping_still_rejects_unknown_entity_type():
    with pytest.raises(ValidationError):
        MappingFile.model_validate({
            "entries": [{"entity_type": "unsupported_type", "original": "示例", "token": "PDA_DDDDDDDDDDDDDDDD"}]
        })
