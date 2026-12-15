"""Trusted local-only workbook restoration. Stdout is fixed metadata, never cell contents."""
import argparse
import contextlib
import hashlib
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from uuid import uuid4
import zipfile


ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
import safe_files as safe
from openpyxl import load_workbook
from privacy_data_agent.models import MappingFile
from privacy_data_agent.restorer import restore_bytes

PRIVATE_OUTPUT_ROOT = Path.home() / '.local/share/ai-file-privacy/local-display/restored-excel'
TOKEN = re.compile(r'PDA_(?:REVIEW_)?[A-F0-9]{16}')


def job_spec(path):
    path = Path(path)
    if not path.is_absolute() or not path.name.endswith('.restore-job.json'):
        raise ValueError('INVALID_RESTORE_JOB')
    spec = json.loads(safe.source_snapshot(path))
    if (type(spec) is not dict or set(spec) not in ({'source', 'sha256'}, {'source', 'sha256', 'roster'})
            or type(spec['source']) is not str or not Path(spec['source']).is_absolute()
            or Path(spec['source']).suffix.lower() != '.xlsx'
            or type(spec['sha256']) is not str or not re.fullmatch(r'[a-f0-9]{64}', spec['sha256'])):
        raise ValueError('INVALID_RESTORE_JOB')
    if 'roster' in spec:
        roster = spec['roster']
        if (type(roster) is not dict or set(roster) != {'path', 'artifact_id'}
                or type(roster['path']) is not str or not Path(roster['path']).is_absolute()
                or Path(roster['path']).suffix.lower() != '.xlsx'
                or type(roster['artifact_id']) is not str
                or not re.fullmatch(r'[a-f0-9]{32}-[1-9][0-9]*\.csv', roster['artifact_id'])):
            raise ValueError('INVALID_RESTORE_JOB')
    return spec


def roster_names(path):
    book = load_workbook(BytesIO(safe.source_snapshot(Path(path))), read_only=True, data_only=True, keep_links=False)
    try:
        sheet = book['汇报关系']
        headers = [str(value).strip() if value is not None else '' for value in next(sheet.iter_rows(max_row=1, values_only=True))]
        if headers.count('姓名') != 1 or headers.count('工号') != 1:
            raise ValueError('INVALID_ROSTER_HEADERS')
        name_index, id_index = headers.index('姓名'), headers.index('工号')
        left, right = min(name_index, id_index), max(name_index, id_index)
        result = {}
        for row in sheet.iter_rows(min_row=2, min_col=left+1, max_col=right+1, values_only=True):
            name, number = row[name_index-left], row[id_index-left]
            name = '' if name is None else str(name).strip()
            number = str(int(number)) if type(number) is float and number.is_integer() else '' if number is None else str(number).strip()
            if re.fullmatch(r'[0-9]+\.0+', number):
                number = number.split('.')[0]
            if not name and not number:
                continue
            if not name or not number:
                raise ValueError('INVALID_ROSTER_IDENTITY')
            if result.get(number, name) != name:
                raise ValueError('ROSTER_IDENTITY_AMBIGUOUS')
            result[number] = name
        groups = {}
        for number, name in result.items():
            base = re.sub(r'[（(]?[ _-]*[1-9][0-9]*[）)]?$', '', name).strip() or name
            groups.setdefault(base, set()).add(number)
        for numbers in groups.values():
            if len(numbers) > 1:
                for number in numbers:
                    result[number] += '（' + number + '）'
        return result
    finally:
        book.close()


def unique_names(tokens, entries, people, authority=None):
    names, missing, ambiguous = {}, 0, 0
    for token in tokens:
        ids = {entry.original for entry in entries if entry.token == token and entry.entity_type.value == 'employee_id'}
        if authority is not None:
            candidates = {authority[number] for number in ids if len(ids) == 1 and number in authority}
        else:
            candidates = {alias[0].strip() for person in people if len(ids) == 1 and person.employee_id in ids
                          for alias in person.aliases if alias[0].strip()}
        if len(ids) != 1 or not candidates:
            missing += 1
        elif len(candidates) != 1:
            ambiguous += 1
        else:
            names[token] = next(iter(candidates))
    return names, {'total': len(tokens), 'unique_name': len(names), 'missing': missing, 'ambiguous': ambiguous}


def restore_job(path, names=False):
    spec = job_spec(path)
    source = Path(spec['source'])
    content = safe.source_snapshot(source)
    if hashlib.sha256(content).hexdigest() != spec['sha256']:
        raise ValueError('RESTORE_INPUT_CHANGED')
    safe.verify_engine()
    with zipfile.ZipFile(BytesIO(content)) as archive:
        tokens = {token for name in archive.namelist() if name.endswith(('.xml', '.rels'))
                  for token in TOKEN.findall(archive.read(name).decode('utf-8'))}
    if not tokens:
        raise ValueError('RESTORE_NO_TOKENS')
    disambiguated = 0
    with safe.UnifiedIdentityStore() as store:
        entries = [entry for entry in store.mapping.entries if entry.token in tokens]
        if names:
            authority = roster_names(spec['roster']['path']) if 'roster' in spec else None
            display, coverage = unique_names(tokens, entries, store.mapping.people, authority)
            if coverage['missing'] or coverage['ambiguous']:
                return {'status': 'names_need_review', 'name_coverage': coverage, 'contents_returned': False}
            disambiguated = len({entry.token for entry in entries
                                 if display[entry.token].endswith('（' + entry.original + '）')})
            entries = [entry.model_copy(update={'original': display[entry.token]}) for entry in entries]
        selected = MappingFile(entries=entries)
        restored = restore_bytes(content, source.name, selected)
        kinds = sorted({entry.entity_type.value for entry in entries})
    before = load_workbook(BytesIO(content), read_only=True)
    after = load_workbook(BytesIO(restored), read_only=True)
    if len(before.worksheets) != len(after.worksheets):
        raise ValueError('RESTORE_STRUCTURE_CHANGED')
    cells = 0
    for original_sheet, restored_sheet in zip(before, after):
        if (original_sheet.max_row, original_sheet.max_column, original_sheet.sheet_state) != (
                restored_sheet.max_row, restored_sheet.max_column, restored_sheet.sheet_state):
            raise ValueError('RESTORE_STRUCTURE_CHANGED')
        for original_row, restored_row in zip(original_sheet.iter_rows(), restored_sheet.iter_rows()):
            for original_cell, restored_cell in zip(original_row, restored_row):
                if isinstance(original_cell.value, str) and TOKEN.search(original_cell.value):
                    cells += 1
                elif original_cell.value != restored_cell.value:
                    raise ValueError('RESTORE_NONIDENTITY_CHANGED')
                if isinstance(restored_cell.value, str) and TOKEN.search(restored_cell.value):
                    raise ValueError('RESTORE_RESIDUAL_TOKENS')
    sheets = len(after.worksheets)
    before.close()
    after.close()
    folder = PRIVATE_OUTPUT_ROOT / uuid4().hex
    if any(parent.is_symlink() for parent in [folder, *folder.parents]):
        raise ValueError('RESTORE_UNSAFE_OUTPUT')
    folder.mkdir(parents=True, mode=0o700)
    os.chmod(PRIVATE_OUTPUT_ROOT, 0o700)
    suffix = '_姓名工号区分版.xlsx' if names and disambiguated else '_姓名版.xlsx' if names else '_还原工号.xlsx' if kinds == ['employee_id'] else '_本机还原.xlsx'
    target = folder / (source.stem + suffix)
    descriptor, temporary = tempfile.mkstemp(dir=folder, prefix='.restore-')
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, 'wb') as stream:
            stream.write(restored)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return {'status': 'restored_local_only', 'output_path': str(target), 'worksheets': sheets,
            'restored_cells': cells, 'unique_tokens': len(tokens), 'entity_types': kinds,
            'residual_tokens': 0, 'nonidentity_values_unchanged': True, 'display': 'name' if names else 'original',
            'disambiguated_objects': disambiguated}


def role_snapshot(path):
    spec = job_spec(path)
    if 'roster' not in spec:
        raise ValueError('ROSTER_REQUIRED')
    content = safe.source_snapshot(Path(spec['source']))
    if hashlib.sha256(content).hexdigest() != spec['sha256']:
        raise ValueError('RESTORE_INPUT_CHANGED')
    safe.verify_engine()
    with zipfile.ZipFile(BytesIO(content)) as archive:
        subjects = {token for name in archive.namelist() if name.endswith(('.xml', '.rels'))
                    for token in TOKEN.findall(archive.read(name).decode('utf-8'))}
    book = load_workbook(BytesIO(safe.source_snapshot(Path(spec['roster']['path']))),
                         read_only=True, data_only=True, keep_links=False)
    try:
        sheet = book['汇报关系']
        headers = [str(value).strip() if value is not None else '' for value in next(sheet.iter_rows(max_row=1, values_only=True))]
        labels = ['姓名', '工号', '直线上级', '业务线上级']
        if any(headers.count(label) != 1 for label in labels):
            raise ValueError('INVALID_ROSTER_HEADERS')
        indices = [headers.index(label) for label in labels]
        rows, by_id, by_name = [], {}, {}
        for index, row in enumerate(sheet.iter_rows(min_row=2, max_col=max(indices)+1, values_only=True), 1):
            name, number, direct, business = [row[column] for column in indices]
            name = '' if name is None else str(name).strip()
            number = str(int(number)) if type(number) is float and number.is_integer() else '' if number is None else str(number).strip()
            if re.fullmatch(r'[0-9]+\.0+', number):
                number = number.split('.')[0]
            if not name and not number:
                continue
            if not name or not number or by_id.get(number, name) != name:
                raise ValueError('INVALID_ROSTER_IDENTITY')
            by_id[number] = name
            by_name.setdefault(name, set()).add(number)
            rows.append((index, number, direct, business))
    finally:
        book.close()
    with safe.UnifiedIdentityStore() as store:
        tokens_by_id = {}
        for entry in store.mapping.entries:
            if entry.entity_type.value == 'employee_id' and entry.original in by_id:
                if not TOKEN.fullmatch(entry.token) or entry.token.startswith('PDA_REVIEW_'):
                    raise ValueError('ROSTER_TOKEN_INVALID')
                tokens_by_id.setdefault(entry.original, set()).add(entry.token)
    if any(len(candidates) != 1 for candidates in tokens_by_id.values()):
        raise ValueError('ROSTER_TOKEN_AMBIGUOUS')
    tokens_by_id = {number: next(iter(candidates)) for number, candidates in tokens_by_id.items()}
    relations, unresolved, leaders = [], [], set()
    for index, employee, direct, business in rows:
        for kind, manager in [('direct', direct), ('business', business)]:
            if manager is None or not str(manager).strip() or str(manager).strip() in {'-', '/', '无', '无上级', '不适用'}:
                continue
            value = str(int(manager)) if type(manager) is float and manager.is_integer() else str(manager).strip()
            candidates = {value} if value in by_id else by_name.get(value, set())
            if len(candidates) != 1:
                unresolved.append({'data_row': index, 'relation': kind, 'reason': 'ambiguous' if candidates else 'not_in_roster'})
                continue
            target = next(iter(candidates))
            if target == employee or target not in tokens_by_id or employee not in tokens_by_id:
                unresolved.append({'data_row': index, 'relation': kind, 'reason': 'invalid_link'})
                continue
            leaders.add(tokens_by_id[target])
            relations.append({'subject': tokens_by_id[employee], 'manager': tokens_by_id[target], 'relation': kind})
    return {'status': 'sanitized_roles', 'roster_rows': len(rows), 'leaders': sorted(leaders),
            'rated_leaders': sorted(leaders & subjects), 'relations': relations, 'unresolved': unresolved,
            'raw_identity_values_returned': False}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--job', required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--names', action='store_true')
    mode.add_argument('--roles', action='store_true')
    arguments = parser.parse_args()
    try:
        with contextlib.redirect_stdout(StringIO()), contextlib.redirect_stderr(StringIO()):
            result = role_snapshot(arguments.job) if arguments.roles else restore_job(arguments.job, names=True) if arguments.names else restore_job(arguments.job)
    except Exception:
        result = {'status': 'failed', 'error': 'LOCAL_RESTORE_FAILED', 'contents_returned': False}
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result['status'] in {'restored_local_only', 'names_need_review', 'sanitized_roles'} else 1


if __name__ == '__main__':
    raise SystemExit(main())
