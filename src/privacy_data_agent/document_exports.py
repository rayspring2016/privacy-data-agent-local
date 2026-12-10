"""Local exports for document text, rules, and matching data (separate files)."""
import json
from pathlib import Path

from privacy_data_agent.document_preparation import prepare_document_text, TOKEN
from privacy_data_agent.identity_store import UnifiedIdentityStore
from privacy_data_agent.models import MappingFile
from privacy_data_agent.web_helpers import _batch_id


def prepare_document_upload(filename, content, rules=None, consistent_ids=True, mask_salary=True):
    if consistent_ids:
        with UnifiedIdentityStore() as identities:
            result = prepare_document_text(content, Path(filename).suffix.lower(), rules, identities.mapping, mask_salary)
            identities.save(result.mapping)
    else:
        result = prepare_document_text(content, Path(filename).suffix.lower(), rules, mask_salary=mask_salary)
    used = set(TOKEN.findall(result.text))
    entries = [entry for entry in result.mapping.entries if entry.token in used]
    keys = {entry.identity_key for entry in entries}
    mapping = MappingFile(entries=entries, people=[p for p in result.mapping.people if p.key in keys])
    stem = Path(filename).stem + '_' + _batch_id()
    return {'text': result.text, 'content': result.text.encode('utf-8'),
            'download_name': stem + '_anonymized.txt', 'mapping_name': stem + '_mapping.local.json',
            'mapping_json': mapping.model_dump_json(indent=2).encode(),
            'rules_name': stem + '_rules.local.json', 'rules_json': json.dumps(result.rules, ensure_ascii=False, indent=2).encode(),
            'mode': result.rules['mode'], 'entity_count': len(entries), 'review_count': result.review_count}
