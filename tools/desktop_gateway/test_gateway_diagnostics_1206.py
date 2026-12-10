import importlib.util
import json
from pathlib import Path

def test_broker_publishes_no_error_text_or_unapproved_diagnostic_fields(monkeypatch):
    spec=importlib.util.spec_from_file_location('broker',Path(__file__).parent/'desktop_privacy.py')
    broker=importlib.util.module_from_spec(spec); spec.loader.exec_module(broker)
    def fail(*args):
        error=ValueError('DOCUMENT_AUDIT_FAILED'); error.diagnostics={'phone':2,'private text': 'secret', 'employee':-1}; raise error
    monkeypatch.setattr(broker,'call',fail)
    result=broker.rpc({'id':1,'method':'tools/call','params':{'name':'prepare_file'}})['result']
    assert result['isError']
    text=result['content'][0]['text']
    assert 'secret' not in text and 'private text' not in text
    assert '"phone": 2' in text
