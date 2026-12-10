from pathlib import Path
from io import BytesIO
import importlib.util
import sys
from docx import Document


def test_prepare_and_repeated_read_share_context(tmp_path, monkeypatch):
    sys.path.insert(0,str(Path(__file__).parent))
    import document_gateway
    import safe_files
    from privacy_data_agent import identity_store
    monkeypatch.setattr(identity_store,'identity_mapping_path',lambda:tmp_path/'synthetic-identities.json')
    # All data and the identity store belong to this synthetic test.
    d=Document();d.add_paragraph('Intro\n万俟明华强\nSMB 苏州 1 组\nCompleted 12 tasks.\nphone: 13800138000')
    stream=BytesIO();d.save(stream)
    result=document_gateway.prepare_document(tmp_path/'synthetic.docx',stream.getvalue(),tmp_path/'state',safe_files.validate_policy({}))
    import csv
    with open(result['prepared_files'][0],encoding='utf-8-sig') as f:rows=list(csv.reader(f))[1:]
    text='\n'.join(row[0] for row in rows)
    assert '13800138000' not in text and 'SMB 苏州 1 组' not in text and '万俟明' not in text
    assert '12 tasks' in text
    safe_files.audit_prepared(rows,['document_text'],document_rules={'mode':'auto','terms':[]})
