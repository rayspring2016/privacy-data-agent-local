"""Find field rows before anonymization; never export titles or sheet names."""

import json
import subprocess


def choose_header_locally(sheet_name, candidates):
    # Raw labels stay in a native local dialog; stdout contains only an index.
    items = [f'第 {number} 行 | ' + ' | '.join(h[:40] for h in headers[:12])
             for number, headers in candidates]
    quoted = lambda value: json.dumps(value, ensure_ascii=False)
    script = ('set choices to {' + ', '.join(quoted(item) for item in items) + '}\n'
              'set picked to choose from list choices with title "本机表头确认" '
              'with prompt ' + quoted('工作表：' + sheet_name + '\n请选择真正的列标题行；内容仅在本机显示。取消将停止脱敏。') +
              ' multiple selections allowed false empty selection allowed false\n'
              'if picked is false then return 0\n'
              'repeat with n from 1 to count of choices\n'
              'if item 1 of picked is item n of choices then return n\n'
              'end repeat\nreturn 0\n')
    try:
        result = subprocess.run(['/usr/bin/osascript', '-'], input=script,
                                capture_output=True, text=True, timeout=180)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode or not result.stdout.strip().isdigit():
        return None
    selected = int(result.stdout.strip()) - 1
    return selected if 0 <= selected < len(items) else None


def blank(value):
    return value is None or isinstance(value, str) and not value.strip()


def label(value):
    return '' if blank(value) else str(value).strip()


def workbook_tables(workbook, known_header):
    for sheet in workbook:
        if sheet.sheet_state != 'visible':
            continue
        numbered = [(number, tuple(row)) for number, row in enumerate(sheet.iter_rows(values_only=True), 1)
                    if any(not blank(v) for v in row)]
        rows = [row for _, row in numbered]
        if not rows:
            continue
        used = sorted({i for row in rows for i, v in enumerate(row) if not blank(v)})
        # Only wholly empty columns disappear; unlabeled columns with data stay hidden.
        rows = [tuple(row[i] if i < len(row) else None for i in used) for row in rows]
        if len(rows) == 1 and sum(not blank(v) for v in rows[0]) == 1 and not known_header(label(rows[0][0])):
            continue
        candidates = []
        for index, row in enumerate(rows[:50]):
            headers = tuple(label(value) for value in row)
            count = sum(bool(h) for h in headers)
            recognized = sum(bool(h) and bool(known_header(h)) for h in headers)
            if recognized and (count >= 2 or len(used) == 1):
                candidates.append(((recognized, count), index, headers))
        missing = not candidates
        if missing:
            winners = [((0, 0), index, tuple(label(v) for v in row))
                       for index, row in enumerate(rows[:50])]
        else:
            best = max(item[0] for item in candidates)
            winners = [item for item in candidates if item[0] == best]
        if missing or len({item[2] for item in winners}) > 1:
            chosen = choose_header_locally(sheet.title,
                [(numbered[item[1]][0], item[2]) for item in winners])
            if type(chosen) is not int or not 0 <= chosen < len(winners):
                raise ValueError('EXCEL_HEADER_NOT_FOUND' if missing else 'AMBIGUOUS_INPUT_HEADERS')
            winners = [winners[chosen]]
        _, index, selected = winners[0]
        named = [h for h in selected if h]
        if len(set(named)) != len(named):
            raise ValueError('DUPLICATE_INPUT_HEADERS')
        headers = [h or f'__unlabeled_column_{used[i]+1}' for i, h in enumerate(selected)]
        if len(set(headers)) != len(headers):
            raise ValueError('DUPLICATE_INPUT_HEADERS')
        data = [row for row in rows[index+1:] if tuple(label(v) for v in row) != selected]
        # Original 1-based sheet columns let column rules use letters/indexes without drift.
        yield headers, data, {'sheet': sheet.title, 'columns': [i + 1 for i in used]}
