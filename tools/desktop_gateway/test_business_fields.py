import sys
import unittest
import csv
import tempfile
from pathlib import Path
from unittest.mock import patch

from openpyxl import Workbook

sys.path.insert(0, str(Path(__file__).resolve().parent))
import safe_files as safe


class BusinessFieldTests(unittest.TestCase):
    def test_business_amount_headers_are_recognized(self):
        for label in ('回款额', '销售参与回款额', '销售中心合同总金额', '求和项:合同金额', '回款金额（万元）'):
            with self.subTest(label=label):
                self.assertIsNotNone(safe.business_number_label(label))

    def test_year_column_headers_are_recognized(self):
        for label in ('2024', '2025年', '2026年（元）'):
            self.assertEqual(safe.business_number_label(label), label.lower())

    def test_identity_or_arbitrary_headers_are_not_passed_through(self):
        for label in ('客户名称', '员工姓名', '合同编号', '回款账号', 'Synthetic公司回款额', '说明', '13800138000'):
            with self.subTest(label=label):
                self.assertIsNone(safe.business_number_label(label))

    def test_metric_text_requires_explicit_label_policy(self):
        keep = safe.validate_policy({'salary_labels': 'keep'})
        safe.audit_prepared([['回款额']], ['business_metric'], keep)
        with self.assertRaisesRegex(ValueError, 'PREPARED_VALUE_INVALID'):
            safe.audit_prepared([['回款额']], ['business_metric'], safe.validate_policy({'salary': 'mask'}))

    def test_metric_text_cannot_contain_identity_or_unrecognized_text(self):
        keep = safe.validate_policy({'salary_labels': 'keep'})
        for value in ('Synthetic公司回款额', '员工姓名', '2024', '备注文字'):
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError, 'PREPARED_VALUE_INVALID'):
                    safe.audit_prepared([[value]], ['business_metric'], keep)

    def test_numeric_header_labels_require_keep_and_year_policy(self):
        columns = [{'field': 'field_1_number', 'kind': 'number', 'label': '2024'}]
        with self.assertRaisesRegex(ValueError, 'INVALID_HEADERS'):
            safe.audit_columns(columns, ['field_1_number'], safe.validate_policy({'salary': 'keep', 'payroll_period': 'mask'}))
        safe.audit_columns(columns, ['field_1_number'], safe.validate_policy({'salary': 'keep', 'payroll_period': 'keep', 'salary_labels': 'keep'}))

    def test_year_matrix_is_prepared_without_real_identity_store(self):
        class SyntheticStore:
            mapping = safe.MappingFile()
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def save(self, mapping): self.mapping = mapping

        with tempfile.TemporaryDirectory(dir='/private/tmp') as directory:
            root = Path(directory)
            source = root/'synthetic.xlsx'
            book = Workbook()
            book.active.append(['部门', '2024年', '2025年'])
            book.active.append(['合成测试部门', 111, 222])
            sheet = book.create_sheet('Synthetic metrics')
            sheet.append(['分类', '2024年', '2025年'])
            sheet.append(['回款额', 10000, 20000])
            sheet.append(['合同额', 12000, 25000])
            book.save(source)
            with patch.object(safe, 'check_layout'), patch.object(safe, 'verify_engine'), \
                 patch.object(safe, 'local_display_settings', return_value=None), \
                 patch.object(safe, 'UnifiedIdentityStore', SyntheticStore):
                result = safe.prepare(source, root/'state', {'salary':'keep', 'salary_labels':'keep', 'payroll_period':'keep'})
            self.assertEqual(len(result['prepared_files']), 2)
            with open(result['prepared_files'][0], encoding='utf-8-sig') as stream:
                departments = list(csv.reader(stream))
            self.assertRegex(departments[1][0], r'^PDA_')
            self.assertEqual(departments[1][1:], ['111', '222'])
            with open(result['prepared_files'][1], encoding='utf-8-sig') as stream:
                metrics = list(csv.reader(stream))
            self.assertEqual(metrics[1], ['回款额', '10000', '20000'])
            self.assertEqual(metrics[2], ['合同额', '12000', '25000'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
