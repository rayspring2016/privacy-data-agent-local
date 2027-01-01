"""Find field rows before anonymization; never export titles or sheet names."""

import datetime
import json
import re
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


LABEL_LIMIT = 20      # longer cells and sentences are content, not field names


def label_cell(text):
    return len(text) <= LABEL_LIMIT and '。' not in text


NUMBER = re.compile(r'-?\d[\d,]*(?:\.\d+)?%?')


def data_like(headers):
    filled = [h for h in headers if h]
    return sum(bool(NUMBER.fullmatch(h)) for h in filled) * 5 >= len(filled) * 2


# Field names that mark a lower row as the header of a second table on the same sheet.
FIELD_NAME = re.compile(r'(?:员工|客户|所属|一级|二级|三级|直属)?(?:姓名|名字|工号|员工号|员工编号|编号|序号|部门|组织|中心|团队|小组|'
                        r'组别|岗位|职位|职级|项目|类别|类型|名称|月份|金额|合计|备注|状态|公司|城市|地区)(?:名称)?')


def figure(value):
    return (isinstance(value, (int, float, datetime.date)) and not isinstance(value, bool)
            or bool(NUMBER.fullmatch(label(value))))


def lower_tables(numbered, rows, known_header, start):
    """Rows that open another table under the one beginning at `start`: [(index, header is certain)].

    Such a row follows a blank row, is words only and has rows under it. When it names too few fields to be
    trusted as a header it still ends the upper table, whose column names must not describe what follows.
    """
    found, first = [], start
    for index in range(start + 1, len(rows) - 1):
        if numbered[index][0] - numbered[index-1][0] < 2 or numbered[index+1][0] - numbered[index][0] > 1:
            continue
        cells = [(column, label(value)) for column, value in enumerate(rows[index]) if not blank(value)]
        if len(cells) < 2 or not all(label_cell(text) for _, text in cells):
            continue
        # Years as column names are figures; such a row counts only when it also names two real fields.
        if (any(figure(rows[index][column]) for column, _ in cells)
                and sum(bool(FIELD_NAME.fullmatch(text)) for _, text in cells) < 2):
            continue
        if sum(sum(not blank(v) for v in row) >= 3 for row in rows[first:index]) < 3:
            continue            # nothing above that could already be a table
        certain = sum(bool(FIELD_NAME.fullmatch(text) or known_header(text)) for _, text in cells) >= 2
        if not certain:
            # A blank line inside a list repeats departments and job titles; a header does not.
            seen = sum(any(label(row[column]) == text for row in rows[first+1:index]) for column, text in cells)
            if seen * 2 >= len(cells):
                continue
        found.append((index, certain))
        first = index
    return found


def column_name(number):
    name = ''
    while number:
        number, rest = divmod(number - 1, 26)
        name = chr(65 + rest) + name
    return name


def distinct(headers, letters):
    """Tell repeated column names apart by position: "金额" in E becomes "列E·金额".

    The mark goes in front so name, department and identity rules keep matching the words themselves.
    """
    return [f'列{letters[i]}·{name}' if name and headers.count(name) > 1 else name
            for i, name in enumerate(headers)]


def header_error(code, reason, sheet, rows=(), **extra):
    """Structure only (sheet ordinal, row numbers, counts): never titles or cell text."""
    error = ValueError(code)
    error.header_diagnostics = {'sheet': sheet, 'reason': reason, 'rows': list(rows)[:20], **extra}
    return error


def validate_table_selection(tables):
    """Return None, or [(sheet name | 1-based ordinal | None, header row | None)]."""
    if tables is None:
        return None
    if type(tables) is not list or not 0 < len(tables) <= 50:
        raise ValueError('INVALID_TABLE_SELECTION')
    parsed = []
    for item in tables:
        if type(item) is not dict or not item or set(item) - {'sheet', 'header_row'}:
            raise ValueError('INVALID_TABLE_SELECTION')
        sheet, row = item.get('sheet'), item.get('header_row')
        if 'sheet' in item and not (type(sheet) is str and sheet or type(sheet) is int and sheet > 0):
            raise ValueError('INVALID_TABLE_SELECTION')
        if 'header_row' in item and not (type(row) is int and 0 < row <= 1048576):
            raise ValueError('INVALID_TABLE_SELECTION')
        parsed.append((sheet, row))
    return parsed


def selected_sheets(workbook, selection):
    """Map visible sheet title -> requested header row (None means detect)."""
    names = list(workbook.sheetnames)
    visible = [sheet.title for sheet in workbook if sheet.sheet_state == 'visible']
    chosen = {}
    for sheet, row in selection:
        if sheet is None:
            if len(visible) != 1:
                raise ValueError('INVALID_TABLE_SELECTION')
            title = visible[0]
        elif type(sheet) is int:
            title = names[sheet-1] if sheet <= len(names) else None
        else:
            title = sheet
        if title not in visible:
            raise ValueError('SHEET_NOT_FOUND')
        if title in chosen:
            raise ValueError('INVALID_TABLE_SELECTION')
        chosen[title] = row
    return chosen


def workbook_tables(workbook, known_header, selection=None):
    chosen_sheets = None if selection is None else selected_sheets(workbook, selection)
    for sheet in workbook:
        if sheet.sheet_state != 'visible' or chosen_sheets is not None and sheet.title not in chosen_sheets:
            continue
        ordinal = list(workbook.sheetnames).index(sheet.title) + 1
        wanted = chosen_sheets[sheet.title] if chosen_sheets is not None else None
        numbered = [(number, tuple(row)) for number, row in enumerate(sheet.iter_rows(values_only=True), 1)
                    if any(not blank(v) for v in row)]
        rows = [row for _, row in numbered]
        if not rows:
            continue
        used = sorted({i for row in rows for i, v in enumerate(row) if not blank(v)})
        # Only wholly empty columns disappear; unlabeled columns with data stay hidden.
        rows = [tuple(row[i] if i < len(row) else None for i in used) for row in rows]
        if wanted is None and len(rows) == 1 and sum(not blank(v) for v in rows[0]) == 1 and not known_header(label(rows[0][0])):
            continue
        widths = [sum(not blank(v) for v in row) for row in rows]
        start = (0 if wanted is None else
                 next((i for i, (number, _) in enumerate(numbered) if number == wanted), 0))
        lower = lower_tables(numbered, rows, known_header, start)
        end = lower[0][0] if lower else len(rows)
        widest = max(widths[:min(50, end)])

        def headers_at(index):
            return tuple(label(value) for value in rows[index])

        def broad(index):
            return widths[index] * 2 >= widest

        def rival_above(index):
            # A header is the first row that is about as wide as itself; titles and short notes are narrower.
            wide = max(min(2, len(used)), widths[index] * 0.6)
            return next((i for i in range(index) if widths[i] >= wide), None)

        def plausible(index):
            return broad(index) and rival_above(index) is None

        def words_only(index):
            return (all(map(label_cell, headers_at(index)))
                    and not any(figure(v) for v in rows[index] if not blank(v)))

        def data_row(index):
            # Mostly figures that could not themselves be column names (years, dates, 1-2-3).
            cells = [v for v in rows[index] if not blank(v)]
            figures = [v for v in cells if figure(v)]
            if len(figures) * 5 < len(cells) * 2 or len({h for h in headers_at(index) if h and known_header(h)}) >= 2:
                return False
            numbers = [float(label(v).replace(',', '').rstrip('%')) for v in figures if NUMBER.fullmatch(label(v))]
            if not numbers or all(n.is_integer() and 1990 <= n <= 2100 for n in numbers):
                return False
            return len(numbers) < 2 or any(later - earlier != 1 for earlier, later in zip(numbers, numbers[1:]))

        def plain_header(index):
            if widths[index] < 2 or index + 1 >= end or not words_only(index) or not data_row(index + 1):
                return False
            # A second row of field names further down (a summary block above the real header) still asks.
            return not any(broad(i) and words_only(i)
                           and len({h for h in headers_at(i) if h and known_header(h)}) >= 2
                           for i in range(index + 1, min(50, end)))

        def recognized(index):
            return sum(bool(h) and label_cell(h) and bool(known_header(h)) for h in headers_at(index))

        def summary(indexes):
            return [{'row': numbered[i][0], 'filled': widths[i], 'recognized': recognized(i)} for i in indexes]

        if wanted is not None:
            index = next((i for i, (number, _) in enumerate(numbered) if number == wanted), None)
            if index is None:
                raise header_error('HEADER_ROW_NOT_FOUND', 'ROW_BLANK_OR_OUT_OF_RANGE', ordinal, [{'row': wanted}])
            # A wrong row would hide which columns are sensitive, so an unusual one is confirmed on this Mac.
            if not plausible(index):
                answer = choose_header_locally(sheet.title, [(wanted, headers_at(index))])
                if type(answer) is not int or answer != 0:
                    raise header_error('HEADER_ROW_UNCONFIRMED', 'SPECIFIED_ROW_NOT_FIRST_WIDE_ROW', ordinal,
                                       summary([index]))
            selected = headers_at(index)
        else:
            candidates = []
            for index in range(min(50, end)):
                headers = headers_at(index)
                count, hits = widths[index], recognized(index)
                # Rows below the first wide row only compete when every cell still looks like a field name.
                if (hits and (count >= 2 or len(used) == 1)
                        and (plausible(index) or broad(index) and all(map(label_cell, headers))
                             # The row right under a group title may still be the header (years as column names).
                             and (not data_like(headers) or rival_above(index) == index - 1))):
                    candidates.append(((hits, count), index, headers))
            missing = not candidates
            if missing:
                winners = [((0, 0), index, headers_at(index)) for index in range(min(50, end))]
                reason = 'NO_RECOGNIZED_HEADER'
            else:
                best = max(item[0] for item in candidates)
                winners = [item for item in candidates if item[0] == best]
                if len({item[2] for item in winners}) > 1:
                    reason = 'TIED_CANDIDATES'
                elif not plausible(winners[0][1]):
                    reason = 'BEST_MATCH_BELOW_FIRST_WIDE_ROW'
                else:
                    reason = None
                if reason:
                    # The window must also offer the likely real header, not only the best scoring rows.
                    offered = {item[1] for item in winners}
                    offered |= {next(i for i in range(end) if broad(i)), rival_above(winners[0][1])}
                    winners = [((0, 0), i, headers_at(i)) for i in sorted(offered - {None})]
            if reason:
                # A first wide row of words with figures right under it is the header: item names in the
                # rows below ("基本工资", "合计") are data and no longer make it a question.
                first = next((i for i in range(end) if broad(i) and widths[i] >= 2), None)
                if first is not None and plausible(first) and plain_header(first):
                    winners, reason = [((0, 0), first, headers_at(first))], None
            if reason and missing and lower:
                # Offer rows that could name columns, not every row of the upper table.
                likely = [((0, 0), i, headers_at(i)) for i in range(end)
                          if broad(i) and all(map(label_cell, headers_at(i))) and not data_like(headers_at(i))]
                winners = likely[:5] or winners
            if reason:
                chosen = choose_header_locally(sheet.title,
                    [(numbered[item[1]][0], item[2]) for item in winners])
                if type(chosen) is not int or not 0 <= chosen < len(winners):
                    raise header_error('EXCEL_HEADER_NOT_FOUND' if missing else 'AMBIGUOUS_INPUT_HEADERS', reason,
                                       ordinal, summary(item[1] for item in (winners[:5] if missing else winners)))
                winners = [winners[chosen]]
            _, index, selected = winners[0]
        letters = [column_name(number+1) for number in used]
        headers = [h or f'__unlabeled_column_{used[i]+1}'
                   for i, h in enumerate(distinct(list(selected), letters))]
        if len(set(headers)) != len(headers):
            raise ValueError('DUPLICATE_INPUT_HEADERS')
        data = [row for row in rows[index+1:end] if tuple(label(v) for v in row) != selected]
        # Original 1-based sheet columns let column rules use letters/indexes without drift.
        columns = [i + 1 for i in used]
        yield headers, data, {'sheet': sheet.title, 'columns': columns}
        for part, (top, certain) in enumerate(lower):
            bottom = lower[part+1][0] if part + 1 < len(lower) else len(rows)
            own = headers_at(top)
            # An uncertain second table keeps no column names, so every column of it stays hidden.
            headers = [h if h and certain else f'__unlabeled_column_{used[i]+1}'
                       for i, h in enumerate(distinct(list(own), letters))]
            data = [row for row in rows[top+1 if certain else top:bottom]
                    if not certain or tuple(label(v) for v in row) != own]
            yield headers, data, {'sheet': sheet.title, 'columns': columns, 'part': part + 2, 'hidden': not certain}
