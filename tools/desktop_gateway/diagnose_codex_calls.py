"""Replay recent Codex prepare_file calls locally; prints no paths, headers, cell values or exception text."""
import json
from pathlib import Path
import re
import sys
import traceback

APP = Path.home() / '.local/share/ai-file-privacy-app'
ALLOWED = {'source_path', 'policy', 'document_rules_path', 'column_rules'}


def find_calls(node):
    """Yield every prepare_file argument object nested in a session record, including JSON strings."""
    if isinstance(node, str):
        if 'source_path' in node and node.lstrip()[:1] in {'{', '['}:
            try:
                yield from find_calls(json.loads(node))
            except ValueError:
                pass
    elif isinstance(node, list):
        for item in node:
            yield from find_calls(item)
    elif isinstance(node, dict):
        if type(node.get('source_path')) is str and not set(node) - ALLOWED:
            yield node
        else:
            for item in node.values():
                yield from find_calls(item)


def shape(arguments):
    """Describe settings without naming columns."""
    rules = arguments.get('column_rules')
    if isinstance(rules, dict):
        rules = {key: value if key == 'others' else
                 [sorted(item) if isinstance(item, dict) else type(item).__name__ for item in value]
                 if isinstance(value, list) else type(value).__name__ for key, value in rules.items()}
    elif rules is not None:
        rules = type(rules).__name__
    return {'policy': arguments.get('policy', '未传'), 'column_rules': rules or '未传',
            'document_rules_path': '有' if arguments.get('document_rules_path') else '未传',
            '扩展名': Path(arguments['source_path']).suffix}


def main():
    sys.path.insert(0, str(APP))
    import desktop_privacy as gateway
    files = sorted((Path.home() / '.codex/sessions').rglob('*.jsonl'), key=lambda p: p.stat().st_mtime)[-5:]
    calls, mentions = {}, 0
    for path in files:
        with path.open(encoding='utf-8', errors='replace') as stream:
            for line in stream:
                if 'source_path' not in line:
                    continue
                mentions += 1
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                for call in find_calls(record):
                    key = json.dumps(call, sort_keys=True)
                    calls.pop(key, None)
                    calls[key] = call
    print(f'会话文件 {len(files)} 个，提到 source_path 的记录 {mentions} 条，不同调用 {len(calls)} 个')
    for number, call in enumerate(list(calls.values())[-5:], 1):
        print(f'\n[{number}]', json.dumps(shape(call), ensure_ascii=False))
        try:
            gateway.call('prepare_file', call)
            print('结果 OK')
        except Exception as error:
            print('结果', gateway.error_code(error, 'prepare_file'), type(error).__name__)
            for frame in traceback.extract_tb(error.__traceback__)[-6:]:
                print('   ', Path(frame.filename).name, frame.lineno, re.sub(r'\W', '', frame.name))


if __name__ == '__main__':
    main()
