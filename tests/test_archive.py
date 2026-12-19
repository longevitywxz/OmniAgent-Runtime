import json
from pathlib import Path
import subprocess
import sys
import unittest
from tempfile import TemporaryDirectory
from unittest.mock import patch

from omniagent_runtime.archive import Archive, read_document


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name)
        self.db = self.root / "history.db"
        self.a = Archive(self.db, "analyst")

    def test_retention(self):
        first = self.a.remember("物流报告用中文", kind="preference", topic="Lang")
        with self.assertRaisesRegex(ValueError, "PREFERENCE_CONFLICT"):
            self.a.remember("English", kind="preference", topic="lang")
        self.assertEqual(Archive(self.db, "analyst").recall("物流")[0]["id"], first)
        updated = self.a.remember("English", kind="preference", topic="lang", replace_id=first)
        self.assertEqual(self.a.recall("中文"), [])
        self.assertEqual(self.a.recall("lang")[0]["id"], updated)
        self.assertFalse(Archive(self.db, "bob").forget(updated))
        self.assertTrue(self.a.forget(updated))
        self.assertEqual(self.a.digest(), [])

    def test_ttl(self):
        with patch("time.time", return_value=100):
            self.a.remember("shipping " * 32, ttl=30)
            self.assertTrue(self.a.digest()[0]["truncated"])
        with patch("time.time", return_value=130):
            self.assertEqual(self.a.digest(), [])

    def test_process(self):
        def run(scope, *args):
            return json.loads(subprocess.check_output([
                sys.executable, "-X", "utf8", "-B", "-m", "omniagent_runtime.archive",
                "--store", str(self.db), "--scope", scope, *args]))
        key = run("a", "remember", "annual shipment")
        self.assertEqual(run("b", "recall", "shipment"), [])
        self.assertEqual(run("a", "digest", "shipment")[0]["id"], key)
        self.assertTrue(run("a", "forget", key))
        self.assertEqual(run("a", "recall"), [])

    def test_text(self):
        for name, text in (("sample.md", "# 交付"), ("a.json", '{"price": 0.021}'), ("table.csv", "n\n1")):
            path = self.root / name
            path.write_bytes(text.encode())
            self.assertEqual(read_document(path), text)
        for name, bad in (("a.json", "{"), ("a.txt", "x" * 131073), ("a.bin", "z")):
            path = self.root / name
            path.write_bytes(bad.encode())
            with self.assertRaises(ValueError):
                read_document(path)

    def test_documents(self):
        try:
            import docx
            import openpyxl
            import pdfplumber
        except ImportError:
            self.skipTest("documents extra")
        path = self.root / "data.xlsx"
        book = openpyxl.Workbook()
        book.active.append(["April", 0, "EUR"])
        book.save(path)
        self.assertIn("April\t0\tEUR", read_document(path))
        book.active.append(["=3+2"])
        book.save(path)
        with self.assertRaises(ValueError):
            read_document(path)
        doc = docx.Document()
        doc.add_paragraph("April")
        doc.add_table(rows=1, cols=1).cell(0, 0).text = "四月"
        path = self.root / "brief.docx"
        doc.save(path)
        self.assertEqual(read_document(path), "April\n四月")
        pdf = self.root / "brief.pdf"
        pdf.write_bytes(b"""%PDF-1.4
1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj
2 0 obj << /Type /Pages /Count 1 /Kids [3 0 R] >> endobj
3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 300 300] /Resources << /Font << /F 4 0 R >> >> /Contents 5 0 R >> endobj
4 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj
5 0 obj << /Length 37 >> stream
BT /F 12 Tf 20 100 Td (April) Tj ET
endstream
endobj
trailer << /Root 1 0 R /Size 6 >>
%%EOF""")
        self.assertIn("April", read_document(pdf))
