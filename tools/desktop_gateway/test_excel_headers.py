import subprocess
import unittest
from unittest.mock import patch

from openpyxl import Workbook
import excel_headers


class HeaderSelectionTests(unittest.TestCase):
    def workbook(self, ambiguous=True):
        book = Workbook()
        sheet = book.active
        sheet.title = 'Synthetic only'
        sheet.append(['费用', '金额'])
        if ambiguous:
            sheet.append(['工资', 123])
        else:
            sheet.append(['测试项目', 123])
        return book

    def known(self, value):
        return value in {'费用', '金额', '工资'}

    def test_confirmed_header_resolves_tie_without_splitting(self):
        book = self.workbook()
        # Equal scores reproduce a label-column summary, without real data.
        with patch.object(excel_headers, 'choose_header_locally', return_value=0, create=True) as choose:
            tables = list(excel_headers.workbook_tables(book, lambda v: v in {'费用', '工资'}))
        self.assertEqual([table[:2] for table in tables], [(['费用', '金额'], [('工资', 123)])])
        choose.assert_called_once()

    def test_cancel_does_not_publish_or_guess(self):
        book = self.workbook()
        with patch.object(excel_headers, 'choose_header_locally', return_value=None, create=True):
            with self.assertRaisesRegex(ValueError, '^AMBIGUOUS_INPUT_HEADERS$'):
                list(excel_headers.workbook_tables(book, lambda v: v in {'费用', '工资'}))

    def test_unique_header_does_not_open_private_window(self):
        with patch.object(excel_headers, 'choose_header_locally', create=True) as choose:
            tables = list(excel_headers.workbook_tables(self.workbook(False), self.known))
        self.assertEqual(len(tables), 1)
        choose.assert_not_called()

    def test_confirmed_header_still_rejects_duplicate_columns(self):
        book = Workbook()
        book.active.append(['费用', '费用'])
        book.active.append(['工资', '工资'])
        with patch.object(excel_headers, 'choose_header_locally', return_value=0, create=True):
            with self.assertRaisesRegex(ValueError, '^DUPLICATE_INPUT_HEADERS$'):
                list(excel_headers.workbook_tables(book, lambda v: v in {'费用', '工资'}))

    def test_multiple_sheets_are_retained(self):
        book = self.workbook(False)
        sheet = book.create_sheet('Second synthetic sheet')
        sheet.append(['费用', '金额'])
        sheet.append(['测试项目二', 456])
        tables = list(excel_headers.workbook_tables(book, self.known))
        self.assertEqual([table[1][0][1] for table in tables], [123, 456])

    def test_dialog_receives_physical_row_numbers_after_blank_rows(self):
        book = Workbook()
        book.active.append([])
        book.active.append(['费用', '金额'])
        book.active.append([])
        book.active.append(['工资', 123])
        with patch.object(excel_headers, 'choose_header_locally', return_value=0) as choose:
            list(excel_headers.workbook_tables(book, lambda v: v in {'费用', '工资'}))
        self.assertEqual([item[0] for item in choose.call_args.args[1]], [2, 4])

    def test_invalid_selection_stops_processing(self):
        for choice in (-1, 99, True, '0'):
            with self.subTest(choice=choice):
                with patch.object(excel_headers, 'choose_header_locally', return_value=choice):
                    with self.assertRaisesRegex(ValueError, '^AMBIGUOUS_INPUT_HEADERS$'):
                        list(excel_headers.workbook_tables(self.workbook(), lambda v: v in {'费用', '工资'}))

    def test_unrecognized_headers_can_be_confirmed_locally(self):
        book = Workbook()
        book.active.append(['分类', '2024年', '2025年'])
        book.active.append(['项目A', 100, 200])
        with patch.object(excel_headers, 'choose_header_locally', return_value=0) as choose:
            tables = list(excel_headers.workbook_tables(book, lambda v: False))
        self.assertEqual([table[:2] for table in tables], [(['分类', '2024年', '2025年'], [('项目A', 100, 200)])])
        choose.assert_called_once()

    def test_unrecognized_headers_cancel_stops_processing(self):
        book = Workbook()
        book.active.append(['分类', '2024年'])
        book.active.append(['项目A', 100])
        with patch.object(excel_headers, 'choose_header_locally', return_value=None):
            with self.assertRaisesRegex(ValueError, '^EXCEL_HEADER_NOT_FOUND$'):
                list(excel_headers.workbook_tables(book, lambda v: False))

    def test_native_dialog_returns_only_selected_index(self):
        with patch.object(excel_headers.subprocess, 'run',
                          return_value=subprocess.CompletedProcess([], 0, '2\n', '')) as run:
            choice = excel_headers.choose_header_locally('Synthetic "sheet"', [(1, ('费用',)), (4, ('工资',))])
        self.assertEqual(choice, 1)
        self.assertEqual(run.call_args.args[0], ['/usr/bin/osascript', '-'])

    def test_native_cancel_error_timeout_fail_closed(self):
        responses = [subprocess.CompletedProcess([], 0, '0\n', ''),
                     subprocess.CompletedProcess([], 1, '', 'local error'),
                     subprocess.CompletedProcess([], 0, 'not an index', ''),
                     subprocess.TimeoutExpired('osascript', 180)]
        for response in responses:
            with self.subTest(response=type(response).__name__):
                settings = {'side_effect': response} if isinstance(response, Exception) else {'return_value': response}
                with patch.object(excel_headers.subprocess, 'run', **settings):
                    self.assertIsNone(excel_headers.choose_header_locally('Synthetic', [(1, ('费用',))]))


if __name__ == '__main__':
    unittest.main(verbosity=2)
