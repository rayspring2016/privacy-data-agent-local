"""Text outside cells that must participate in masking and restoration."""


def _replace_chart_text(node, replace, visited, replace_reference):
    if id(node) in visited or not hasattr(node, '__elements__'):
        return
    visited.add(id(node))
    # Series and chart titles also store fields outside __elements__.
    for field in dict.fromkeys((*node.__attrs__, *node.__elements__, *vars(node))):
        if field.startswith('_'):
            continue
        value = getattr(node, field, None)
        if field == 'f' and isinstance(value, str) and replace_reference:
            updated = replace_reference(value)
            if updated != value:
                setattr(node, field, updated)
                continue
        if field == 'numCache' and value is not None:
            if any(replace(str(point.v)) != str(point.v) for point in value.pt):
                setattr(node, field, None)
                continue
        if field == 'f' and isinstance(value, str) and replace(value) != value:
            raise ValueError('待核验：图表引用名称含敏感信息，请先调整引用名称。')
        if field in {'t', 'v'} and isinstance(value, str):
            setattr(node, field, replace(value))
        elif field == 'v' and isinstance(value, (int, float)) and replace(str(value)) != str(value):
            raise ValueError('待核验：图表包含独立的敏感数值，请先改为引用工作表数据。')
        elif isinstance(value, (list, tuple)):
            for item in value:
                _replace_chart_text(item, replace, visited, replace_reference)
        else:
            _replace_chart_text(value, replace, visited, replace_reference)


def replace_workbook_metadata(book, replace, replace_chart=None, replace_reference=None):
    for field in book.properties.__elements__:
        value = getattr(book.properties, field)
        if isinstance(value, str):
            setattr(book.properties, field, replace(value))
    for prop in book.custom_doc_props:
        if isinstance(prop.value, str):
            prop.value = replace(prop.value)
    for sheet in book:
        for chart in sheet._charts:
            for part in chart._charts:
                _replace_chart_text(part, replace_chart or replace, set(), replace_reference)
        for header in (sheet.oddHeader, sheet.evenHeader, sheet.firstHeader,
                       sheet.oddFooter, sheet.evenFooter, sheet.firstFooter):
            for part in (header.left, header.center, header.right):
                if part.text:
                    part.text = replace(part.text)
        for row in sheet:
            for cell in row:
                if cell.comment:
                    cell.comment.text = replace(cell.comment.text)
                    if cell.comment.author:
                        cell.comment.author = replace(cell.comment.author)


def replace_sheet_lists(sheet, replace, replace_value):
    """Links, drop-down lists, saved filters and table column names keep their own copies of cell text."""
    for row in sheet:
        for cell in row:
            if cell.hyperlink:
                for field in ('target', 'display', 'tooltip'):
                    value = getattr(cell.hyperlink, field)
                    if value:
                        setattr(cell.hyperlink, field, replace(value))
    for rule in sheet.data_validations.dataValidation:
        for field in ('formula1', 'formula2'):
            value = getattr(rule, field)
            if isinstance(value, str) and len(value) > 1 and value[0] == value[-1] == '"':
                setattr(rule, field, '"' + ','.join(replace_value(item) for item in value[1:-1].split(',')) + '"')
        for field in ('prompt', 'error', 'promptTitle', 'errorTitle'):
            value = getattr(rule, field)
            if value:
                setattr(rule, field, replace(value))
    filters = list(sheet.auto_filter.filterColumn)
    for table in sheet.tables.values():
        if table.autoFilter:
            filters += table.autoFilter.filterColumn
        for column in table.tableColumns:  # must keep matching the header cells
            column.name = replace(column.name)
    for column in filters:
        if column.filters:
            column.filters.filter = [replace_value(value) for value in column.filters.filter]
        if column.customFilters:
            for item in column.customFilters.customFilter:
                if isinstance(item.val, str):
                    item.val = replace_value(item.val)
