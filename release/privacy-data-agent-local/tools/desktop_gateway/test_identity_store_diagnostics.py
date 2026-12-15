import importlib.util
from pathlib import Path


def broker():
    root = Path(__file__).parent
    import sys
    sys.path.insert(0, str(root))
    spec = importlib.util.spec_from_file_location('staged_broker', Path(__file__).with_name('desktop_privacy.py'))
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    return module


def test_identity_errors_have_fixed_codes_without_exception_text():
    module = broker()
    for message, expected in module.IDENTITY_ERRORS.items():
        assert module.error_code(ValueError(message)) == expected
    assert module.error_code(ValueError('private employee name or path')) == 'LOCAL_PRIVACY_CHECK_FAILED'
    assert module.error_code(RuntimeError('private employee name')) == 'LOCAL_PRIVACY_CHECK_FAILED'
    assert module.error_code(ValueError('private', 'multiple args')) == 'LOCAL_PRIVACY_CHECK_FAILED'


def test_rpc_never_publishes_identity_exception_text(monkeypatch):
    module = broker()
    for message, code in module.IDENTITY_ERRORS.items():
        def fail(*args): raise ValueError(message)
        monkeypatch.setattr(module, 'call', fail)
        response = module.rpc({'id': 1, 'method': 'tools/call', 'params': {'name': 'prepare_file'}})
        text = response['result']['content'][0]['text']
        assert response['result']['isError'] and code in text and message not in text
