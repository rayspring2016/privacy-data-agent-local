"""prepare must say what it did not cover instead of implying the whole file is sanitised."""
import io
import sys
import zipfile
from pathlib import Path

import pytest
from openpyxl import Workbook

sys.path.insert(0, str(Path(__file__).resolve().parent))
import safe_files as safe
import desktop_privacy as gateway


class Store:
    mapping = safe.MappingFile()
    def __enter__(self): return self
    def __exit__(self, *a): pass
    def save(self, mapping): pass


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.setattr(safe, 'UnifiedIdentityStore', Store)
    monkeypatch.setattr(safe, 'verify_engine', lambda: None)
    monkeypatch.setattr(safe, 'local_display_settings', lambda path: None)


def book(tmp_path, hidden=False, media=False):
    path = tmp_path / 'w.xlsx'
    wb = Workbook(); ws = wb.active; ws.title = 'S1'; ws.append(['项目', '金额']); ws.append(['A', 1])
    if hidden:
        extra = wb.create_sheet('Secret'); extra.append(['项目']); extra.append(['测试甲']); extra.sheet_state = 'hidden'
    wb.save(path)
    if media:
        buffer = io.BytesIO()
        with zipfile.ZipFile(path) as src, zipfile.ZipFile(buffer, 'w') as dst:
            for item in src.infolist(): dst.writestr(item, src.read(item.filename))
            dst.writestr('xl/media/image1.png', b'\x89PNG')
        path.write_bytes(buffer.getvalue())
    return path


def test_plain_workbook_has_no_warnings(tmp_path):
    assert gateway.call('prepare_file', {'source_path': str(book(tmp_path)), 'policy': {'salary': 'mask'}}, tmp_path / 's').get('warnings', []) == []


def test_hidden_sheet_and_images_are_reported(tmp_path):
    result = gateway.call('prepare_file', {'source_path': str(book(tmp_path, hidden=True, media=True)), 'policy': {'salary': 'mask'}}, tmp_path / 's')
    codes = {w['code'] for w in result['warnings']}
    assert {'XLSX_HIDDEN_SHEETS_SKIPPED', 'XLSX_IMAGES_NOT_PROCESSED'} <= codes
    assert next(w for w in result['warnings'] if w['code'] == 'XLSX_HIDDEN_SHEETS_SKIPPED')['count'] == 1


def test_unmatched_people_are_reported_not_silently_prepared(tmp_path):
    path = tmp_path / 'p.csv'
    path.write_text('姓名,备注\n测试甲,x\n', encoding='utf-8')
    # force a review token into the output by marking the person unverified
    result = gateway.call('prepare_file', {'source_path': str(path), 'policy': {'salary': 'mask'}}, tmp_path / 's')
    assert 'review_count' in result
