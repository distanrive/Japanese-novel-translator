from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from novel_translator.reports import read_csv_rows, write_csv


class CsvIoRobustnessTests(unittest.TestCase):
    def test_read_failure_raises_instead_of_returning_empty_rows(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ocr_retry.csv"
            path.write_text("page,decision\r\n0002,accept\r\n", encoding="utf-8")
            with mock.patch.object(
                Path, "open", side_effect=PermissionError("file is locked")
            ):
                with self.assertRaises(OSError) as context:
                    read_csv_rows(path)
            self.assertIn(str(path), str(context.exception))

    def test_write_failure_keeps_previous_file_and_removes_temp(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ocr_retry.csv"
            write_csv(path, ["page", "decision"], [{"page": "0002", "decision": "accept"}])
            before = path.read_bytes()
            with mock.patch(
                "novel_translator.utils.os.replace",
                side_effect=OSError("disk full"),
            ):
                with self.assertRaises(OSError):
                    write_csv(
                        path,
                        ["page", "decision"],
                        [{"page": "0003", "decision": ""}],
                    )
            self.assertEqual(path.read_bytes(), before)
            self.assertEqual(list(Path(tmp).glob("*.tmp")), [])

    def test_write_csv_is_utf8_bom_and_roundtrips(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "report.csv"
            write_csv(path, ["page", "note"], [{"page": "0002", "note": "人工确认"}])
            self.assertTrue(path.read_bytes().startswith(b"\xef\xbb\xbf"))
            self.assertEqual(read_csv_rows(path), [{"page": "0002", "note": "人工确认"}])


if __name__ == "__main__":
    unittest.main()
