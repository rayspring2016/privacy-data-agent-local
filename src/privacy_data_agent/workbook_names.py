"""Rename sheet labels together with their references in a saved XLSX."""
from io import BytesIO
from xml.etree import ElementTree as ET
from zipfile import ZIP_DEFLATED, ZipFile

from openpyxl.formula.tokenizer import Tokenizer
from openpyxl.utils.cell import quote_sheetname


def _sheet_reference(value):
    prefix = '#' if value.startswith('#') else ''
    qualifier, bang, address = value[len(prefix):].rpartition('!')
    if not bang or '[' in qualifier:
        return None
    if qualifier.startswith("'") and qualifier.endswith("'"):
        qualifier = qualifier[1:-1].replace("''", "'")
    return prefix, qualifier.split(':'), address


def is_local_sheet_reference(value, titles):
    reference = _sheet_reference(value)
    available = {title.casefold() for title in titles}
    return reference is not None and all(title.casefold() in available for title in reference[1])


def rename_reference(value, names):
    reference = _sheet_reference(value)
    if reference is None:
        return value
    prefix, titles, address = reference
    by_name = {old.casefold(): new for old, new in names.items()}
    updated = [by_name.get(title.casefold(), title) for title in titles]
    if updated == titles:
        return value
    return prefix + quote_sheetname(':'.join(updated)) + '!' + address


def rename_formula(value, names):
    has_equals = value.startswith('=')
    formula = Tokenizer(value if has_equals else '=' + value)
    # Fold literal-only reference fragments before identity text is anonymized.
    items = []
    functions = []
    index = 0
    while index < len(formula.items):
        token = formula.items[index]
        if token.type == 'FUNC':
            if token.subtype == 'OPEN':
                functions.append(token.value.upper())
            elif functions:
                functions.pop()
        if token.subtype == 'TEXT' and 'INDIRECT(' in functions:
            end = index + 1
            literal = token.value[1:-1].replace('""', '"')
            while end < len(formula.items):
                operator = end
                while operator < len(formula.items) and formula.items[operator].type == 'WHITE-SPACE':
                    operator += 1
                part = operator + 1
                while part < len(formula.items) and formula.items[part].type == 'WHITE-SPACE':
                    part += 1
                if part >= len(formula.items) or formula.items[operator].value != '&' or formula.items[part].subtype != 'TEXT':
                    break
                literal += formula.items[part].value[1:-1].replace('""', '"')
                end = part + 1
            if end > index + 1 and _sheet_reference(literal):
                token.value = '"' + literal.replace('"', '""') + '"'
                index = end - 1
        items.append(token)
        index += 1
    formula.items = items
    for token in formula.items:
        if token.subtype == 'RANGE':
            token.value = rename_reference(token.value, names)
        elif token.subtype == 'TEXT':
            literal = token.value[1:-1].replace('""', '"')
            replaced = rename_reference(literal, names)
            if replaced != literal:
                token.value = '"' + replaced.replace('"', '""') + '"'
    rendered = formula.render()
    return rendered if has_equals else rendered[1:]


def rename_xlsx_sheets(content, names):
    if not names:
        return content
    formula_nodes = {'f', 'formula', 'formula1', 'formula2', 'definedName',
                     'calculatedColumnFormula', 'totalsRowFormula'}
    output = BytesIO()
    with ZipFile(BytesIO(content)) as source, ZipFile(output, 'w', ZIP_DEFLATED) as target:
        for item in source.infolist():
            data = source.read(item.filename)
            if item.filename.startswith('xl/') and item.filename.endswith(('.xml', '.rels')):
                root = ET.fromstring(data)
                changed = False
                for node in root.iter():
                    tag = node.tag.rsplit('}', 1)[-1]
                    if tag == 'sheet' and node.get('name') in names:
                        node.set('name', names[node.get('name')])
                        changed = True
                    if tag in formula_nodes and node.text:
                        updated = rename_formula(node.text, names)
                        if updated != node.text:
                            node.text = updated
                            changed = True
                    for attribute in ('location', 'Target'):
                        value = node.get(attribute)
                        if value and (attribute == 'location' or value.startswith('#')):
                            updated = rename_reference(value, names)
                            if updated != value:
                                node.set(attribute, updated)
                                changed = True
                if changed:
                    data = ET.tostring(root, encoding='utf-8', xml_declaration=True)
            target.writestr(item, data)
    return output.getvalue()
