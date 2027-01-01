"""Random synthetic tables through the real masking path, in memory. Usage: fuzz_tables.py [count] [seed]

Reports program errors and any protected value that reaches the output. Writes and publishes nothing.
"""
import collections
import datetime as dt
import pathlib
import random
import re
import stat
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import openpyxl
import safe_files as safe
import desktop_privacy as gateway
import excel_headers

PROGRAM_ERRORS = {'GATEWAY_INTERNAL_ERROR', 'LOCAL_PRIVACY_CHECK_FAILED', 'INPUT_PARSE_FAILED', 'PREPARED_VALUE_INVALID'}
VALUES = [None, '', 0, 1, 1.5, -3, True, '#N/A', '#REF!', dt.datetime(2026, 1, 2), dt.date(2026, 1, 2), dt.time(9),
          dt.timedelta(hours=1), '  空格 ', '多\n行', '甲、乙', '1e5', 'nan', 'None', '合计', '/', '😀', 'a' * 3000, 10 ** 20, '0012',
          '测试甲', 13800000001, '13800000001', '11010519491231000X', 'u0x@example.com', '测试部']
HEADERS = ['工号', '姓名', '部门', '岗位', '手机号', '邮箱', '身份证号', '银行卡号', '基本工资', '绩效', '入职日期', '司龄', '备注',
           '项目', '客户名称', '发薪月份', '数量', '金额', '负责人', '城市', '评分', '车牌号', '学历', 2025, dt.datetime(2026, 1, 1),
           'Name', 'a b', '直属上级', '客户联系人', '加班费', '家庭住址']


def secret(header, i):
    return {'工号': f'T{i:04d}', '姓名': '测试' + '甲乙丙丁戊己'[i], '手机号': f'1380000{i:04d}', '邮箱': f'u{i}x@example.com',
            '身份证号': f'11010519491231{i:03d}X', '银行卡号': f'62220212345678{i:05d}', '基本工资': 98760 + i}.get(header)


class Published(Exception):
    pass


class Store:
    mapping = safe.MappingFile()
    def __enter__(self): return self
    def __exit__(self, *a): pass
    def save(self, mapping): raise Published


class MemoryPath(type(pathlib.Path())):
    def lstat(self): return type('S', (), {'st_mode': stat.S_IFREG})
    def mkdir(self, *a, **k): pass
    def stat(self, **k): return type('S', (), {'st_nlink': 1})


class MemoryBook:
    """Rows as a read-only workbook would yield them, without openpyxl's temporary files."""
    sheetnames = ['S1']
    def __init__(self, rows): self.rows, self.title, self.sheet_state = rows, 'S1', 'visible'
    def __iter__(self): return iter([self])
    def iter_rows(self, values_only=True): return iter([tuple(r) for r in self.rows])
    def close(self): pass


def install(patch):
    patch(safe, 'Path', MemoryPath)
    patch(safe, 'UnifiedIdentityStore', Store)
    for name, value in {'check_layout': None, 'verify_engine': None, 'local_display_settings': None}.items():
        patch(safe, name, lambda *a, value=value: value)
    patch(safe, 'resolve_system_alias', lambda path: path)
    patch(safe, 'source_snapshot', lambda path: b'')
    patch(safe, 'coverage_warnings', lambda *a: [])
    patch(safe.os, 'chmod', lambda *a: None)
    patch(safe.importlib, 'reload', lambda module: module)
    patch(excel_headers, 'choose_header_locally', lambda *a: 0)


def run(count, seed, patch):
    install(patch)
    rng, outcomes, problems = random.Random(seed), collections.Counter(), {}
    for _ in range(count):
        columns = rng.sample(HEADERS, rng.randint(2, 8))
        size = rng.randint(1, 6)
        rows = [[secret(c, i) if secret(c, i) is not None and rng.random() < .85 else rng.choice(VALUES) for c in columns]
                for i in range(size)]
        patch(openpyxl, 'load_workbook', lambda *a, **k: MemoryBook([columns] + rows))
        names = [c for c in columns if type(c) is str]
        settings, kept = {}, set()
        if rng.random() < .4 or not names:
            settings['policy'] = {f: rng.choice(['mask', 'keep']) for f in safe.POLICY_FIELDS}
        else:
            chosen = rng.sample(names, rng.randint(1, len(names)))
            cut = rng.randint(0, len(chosen))
            kept = set(chosen[:cut])
            settings['column_rules'] = {'keep': chosen[:cut], 'mask': chosen[cut:], 'others': rng.choice(['auto', 'keep', 'mask'])}
        case = (columns, rows, settings)
        try:
            safe.prepare('/synthetic/x.xlsx', MemoryPath('/synthetic/state'), **settings)
        except Published as stop:
            staged = stop.__traceback__.tb_next.tb_frame.f_locals['staged']
            outcomes['ok'] += 1
            for _, out_rows, out_columns in staged:      # kept figures must never carry an identity
                for index, item in enumerate(out_columns):
                    if item['kind'] == 'value' and any(re.search(r'测试|1380000|@|1101051949', r[index]) for r in out_rows):
                        problems.setdefault(('LEAK', 'value column'), case)
            for column, header in enumerate(columns):
                hidden_by_name = header in settings.get('column_rules', {}).get('mask', [])
                if header in kept or (header == '基本工资' and not hidden_by_name
                                      and settings.get('policy', {}).get('salary', 'keep') == 'keep'): continue
                for i in range(size):
                    value = secret(header, i)
                    if value is not None and rows[i][column] == value and any(str(value) == r[column] for r in staged[0][1]):
                        problems.setdefault(('LEAK', str(header)), case)
        except Exception as error:
            code = gateway.error_code(error, 'prepare_file')
            outcomes[code] += 1
            if code in PROGRAM_ERRORS:
                problems.setdefault((code, type(error).__name__, str(gateway.internal_location(error)),
                                     re.sub(r'\d+', 'N', str(error))[:80]), case)
    return outcomes, problems


if __name__ == '__main__':
    count, seed = (int(sys.argv[i]) if len(sys.argv) > i else d for i, d in ((1, 2000), (2, 7)))
    result, found = run(count, seed, setattr)
    print(dict(result))
    for key, case in found.items(): print(key, str(case)[:600])
    sys.exit(bool(found))
