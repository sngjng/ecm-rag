import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

from service.legacy_office import convert_legacy_office


class LegacyOfficeTests(unittest.TestCase):
    def test_converts_all_three_formats_and_removes_temporary_files(self):
        cases = {".DOC": ".docx", ".xls": ".xlsx", ".ppt": ".pptx"}
        with TemporaryDirectory() as directory:
            root = Path(directory)
            for suffix, expected in cases.items():
                with self.subTest(suffix=suffix):
                    source = root / f"운영 문서{suffix}"
                    source.write_bytes(b"legacy original")

                    def create_office_file(args, **kwargs):
                        self.assertIn("--headless", args)
                        self.assertTrue(args[1].startswith("-env:UserInstallation=file:"))
                        self.assertTrue(args[args.index("--convert-to") + 1].startswith(expected[1:] + ":"))
                        self.assertEqual(kwargs["timeout"], 120)
                        work = Path(args[args.index("--outdir") + 1])
                        with ZipFile(work / source.with_suffix(expected).name, "w") as archive:
                            archive.writestr("[Content_Types].xml", "fixture")

                    with patch("service.legacy_office.which", return_value="soffice"), patch(
                        "service.legacy_office.subprocess.run", side_effect=create_office_file,
                    ):
                        with convert_legacy_office(source, root, "soffice") as converted:
                            self.assertEqual(converted.suffix, expected)
                            self.assertTrue(converted.is_file())
                        self.assertFalse(converted.parent.exists())
                    self.assertEqual(source.read_bytes(), b"legacy original")

    def test_missing_executable_and_failed_conversion_return_actionable_errors(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source.doc"
            with patch("service.legacy_office.which", return_value=None):
                with self.assertRaisesRegex(RuntimeError, "LibreOffice"):
                    with convert_legacy_office(source, root, "soffice"):
                        self.fail("parser was called without a converter")
            with patch("service.legacy_office.which", return_value="soffice"), patch(
                "service.legacy_office.subprocess.run", side_effect=subprocess.TimeoutExpired("soffice", 120),
            ):
                with self.assertRaisesRegex(RuntimeError, "120초"):
                    with convert_legacy_office(source, root, "soffice"):
                        self.fail("parser was called after a timeout")
            self.assertEqual(list(root.iterdir()), [])
