"""Trusted document branch; only anonymized text can leave the local process."""
import csv
import fcntl
import hashlib
import json
import os
from pathlib import Path
import tempfile
from uuid import uuid4

from privacy_data_agent.document_preparation import prepare_document_text, validate_document_rules
from privacy_data_agent.identity_store import UnifiedIdentityStore


def prepare_document(source, snapshot, state, policy, rules_path=None):
    import safe_files as safe
    rules = None
    if rules_path is not None:
        if not isinstance(rules_path, str) or not Path(rules_path).is_absolute():
            raise ValueError('INVALID_DOCUMENT_RULES')
        try:
            rules = json.loads(safe.source_snapshot(safe.resolve_system_alias(Path(rules_path))).decode('utf-8-sig'))
        except Exception:
            raise ValueError('INVALID_DOCUMENT_RULES') from None
    rules = validate_document_rules(rules)
    private = state / 'private'; private.mkdir(parents=True, exist_ok=True, mode=0o700)
    public = state / 'workspace/prepared'; public.mkdir(parents=True, exist_ok=True, mode=0o700)
    run = uuid4().hex
    destination = public / f'{run}-1.csv'
    with UnifiedIdentityStore() as identities:
        result = prepare_document_text(snapshot, source.suffix.lower(), rules, identities.mapping, policy['salary'] != 'keep')
        text, mapping = result.text, result.mapping
        if rules['mode'] != 'custom':
            # Second pass for formats the engine misses; the audit below re-checks the final text.
            text, mapping = safe.mask_missed_identifiers(text, mapping, policy['salary'] != 'keep')
        rows = [[line] for line in text.splitlines() if line.strip()]
        safe.audit_prepared(rows, ['document_text'], policy, document_rules=rules)
        mapping_path = private / f'{run}.mapping.json'
        with mapping_path.open('x', encoding='utf-8') as stream:
            os.chmod(mapping_path, 0o600); stream.write(mapping.model_dump_json(indent=2))
        identities.save(mapping)
    headers = ['field_1_document_text']
    columns = [{'field': headers[0], 'kind': 'document_text', 'label': None}]
    fd, pending = tempfile.mkstemp(dir=private, prefix='.document-')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8-sig', newline='') as stream:
            writer = csv.writer(stream); writer.writerow(headers); writer.writerows(rows)
        record = {'sha256': hashlib.sha256(Path(pending).read_bytes()).hexdigest(), 'policy': policy,
                  'columns': columns, 'document_rules': rules, 'document_mode': rules['mode']}
        with (private / 'published.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            index = private / 'published.json'
            manifest = json.loads(index.read_text()) if index.exists() else {}
            manifest[destination.name] = record
            fd, index_pending = tempfile.mkstemp(dir=private, prefix='.published-')
            try:
                with os.fdopen(fd, 'w') as stream: json.dump(manifest, stream)
                os.replace(pending, destination)
                try: os.replace(index_pending, index)
                except BaseException:
                    destination.unlink(missing_ok=True); raise
            finally:
                if os.path.exists(index_pending): os.unlink(index_pending)
    finally:
        if os.path.exists(pending): os.unlink(pending)
    return {'status': 'prepared', 'anonymizer_version': safe.VERSION, 'applied_policy': policy,
            'prepared_files': [str(destination)], 'data_rows': len(rows), 'document_mode': rules['mode']}
