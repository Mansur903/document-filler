from pathlib import Path
import importlib.util
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mrz_parser import _calculate_check_digit
from recognize_passport import (
    _select_document_page,
    _read_rotated_side_numbers,
    _predict_internal_pdf_pages,
    _validate_document_type,
    _validate_input_path,
    recognize_document,
)


def result(texts: list[str]) -> dict[str, object]:
    return {
        "rec_boxes": [
            (0, index * 30, 300, index * 30 + 20) for index in range(len(texts))
        ],
        "rec_texts": texts,
    }


def passport_mrz() -> list[str]:
    document_number = "123456789"
    birth_date = "900101"
    expiry_date = "300101"
    line_one = "P<RUSIVANOV<<IVAN".ljust(44, "<")
    line_two = (
        f"{document_number}{_calculate_check_digit(document_number)}"
        f"RUS{birth_date}{_calculate_check_digit(birth_date)}"
        f"M{expiry_date}{_calculate_check_digit(expiry_date)}"
    ).ljust(44, "<")
    return [line_one, line_two]


class RecognizeDocumentTest(unittest.TestCase):
    def test_routes_civil_certificates_and_ignores_unrelated_pages(self) -> None:
        birth = _select_document_page(
            [result(["Unrelated page"]), result([
                "СВИДЕТЕЛЬСТВО О РОЖДЕНИИ", "Фамилия Петрова",
                "Дата рождения 12 марта 2018 года",
            ])],
            "russianBirthCertificate",
        )
        marriage = _select_document_page(
            [result(["Unrelated page"]), result([
                "СВИДЕТЕЛЬСТВО О ЗАКЛЮЧЕНИИ БРАКА", "Он",
                "Фамилия до заключения брака Иванов", "Она",
                "Фамилия до заключения брака Смирнова",
                "Дата заключения брака 14.07.2022",
            ])],
            "russianMarriageCertificate",
        )
        self.assertEqual(birth["birthCertificateChildSurname"], "Петрова")
        self.assertEqual(birth["birthCertificateChildDateOfBirth"], "2018-03-12")
        self.assertEqual(marriage["marriageCertificateSpouse1SurnameBefore"], "Иванов")
        self.assertEqual(marriage["marriageCertificateMarriageDate"], "2022-07-14")

    def test_routes_internal_passport_without_changing_other_types(self) -> None:
        internal = _select_document_page(
            [result(["Фамилия", "ИВАНОВА", "Имя", "АННА"])],
            "russianInternalPassport",
        )
        self.assertIn("internalPassportSeries", internal)
        self.assertNotIn("numberOfTravelDocument", internal)
        self.assertEqual(_validate_document_type("russianInternalPassport"), "russianInternalPassport")

    def test_routes_passport_pages_without_changing_mrz_behavior(self) -> None:
        data = _select_document_page(
            [result(["Authority", "FMS 12345", *passport_mrz()])], "passport"
        )

        self.assertEqual(data["authority"], "FMS 12345")
        self.assertEqual(data["issuedByCountry"], "RUS")
        self.assertEqual(data["numberOfTravelDocument"], "123456789")

    def test_selects_first_residence_permit_page_with_anchors(self) -> None:
        pages = [
            result(["Unrelated page"]),
            result(
                [
                    "UID No: 784200910498284",
                    "File No: 201/2024/3821949",
                    "Expiry Date: 2027/08/28",
                    "Profession: Engineer",
                    "Employer: Example Company",
                ]
            ),
        ]

        data = _select_document_page(pages, "uaeResidencePermit")

        self.assertEqual(data["residencepermitID"], "784200910498284")
        self.assertEqual(data["visaValidUntil"], "2027-08-28")

    def test_returns_empty_permit_result_when_no_page_has_anchors(self) -> None:
        data = _select_document_page(
            [result(["Unrelated page"])], "uaeResidencePermit"
        )

        self.assertTrue(all(value is None for value in data.values()))

    @unittest.skipUnless(
        all(importlib.util.find_spec(package) for package in ("PIL", "numpy", "pypdfium2")),
        "OCR raster dependencies are unavailable",
    )
    def test_residence_permit_retries_pdf_and_image_rotations_only_when_needed(self) -> None:
        import numpy as np
        from PIL import Image, ImageDraw

        upright = Image.new("RGB", (80, 120), "white")
        ImageDraw.Draw(upright).rectangle((4, 4, 16, 20), fill="black")
        complete = result([
            "ID Number: 784000012345678",
            "File: 103/2025/2/765432",
            "Expiry Date: 25/09/2028",
            "Profession: Engineer",
            "Employer: Example Company",
        ])
        weak = result(["Profession", "Employer", "784000099999999"])
        attempt_count = {0: 1, 90: 3, 180: 4, 270: 2}

        with tempfile.TemporaryDirectory() as directory:
            for suffix in (".pdf", ".png", ".jpg"):
                for clockwise in (0, 90, 180, 270):
                    with self.subTest(suffix=suffix, rotation=clockwise):
                        original = upright.rotate(-clockwise, expand=True)
                        path = Path(directory) / f"permit-{clockwise}{suffix}"
                        original.save(path)
                        original_pixels = np.asarray(original)

                        def predict(source):
                            pixels = original_pixels if isinstance(source, str) else source
                            height, width = pixels.shape[:2]
                            marker = pixels[:height // 4, :width // 4]
                            return [complete if height > width and np.any(marker < 60) else weak]

                        ocr = Mock()
                        ocr.predict.side_effect = predict
                        with patch.dict(sys.modules, {"paddleocr": Mock(PaddleOCR=Mock(return_value=ocr))}):
                            data = recognize_document(path, "uaeResidencePermit")

                        self.assertEqual(data["residencepermitID"], "784000012345678")
                        self.assertEqual(data["visaID"], "103/2025/2/765432")
                        self.assertEqual(data["visaValidUntil"], "2028-09-25")
                        self.assertEqual(ocr.predict.call_count, attempt_count[clockwise])

    @unittest.skipUnless(
        all(importlib.util.find_spec(package) for package in ("PIL", "numpy", "pypdfium2")),
        "OCR raster dependencies are unavailable",
    )
    def test_prefers_pdf_text_layer_and_retries_missing_expiry_label(self) -> None:
        content = "\n".join(
            f"BT /F1 8 Tf {x} {y} Td ({value}) Tj ET"
            for x, y, value in (
                (340, 650, "784000012345678"),
                (340, 628, "103/2025/7654321"),
                (245, 560, "Civil Engineer"),
                (290, 535, "Example Company"),
                (190, 512, "2028/09/25"),
                (380, 512, "2026/09/24"),
            )
        ).encode("ascii")
        objects = [
            b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 600 800] /Contents 4 0 R "
            b"/Resources << /Font << /F1 5 0 R >> >> >>",
            b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        ]
        pdf = bytearray(b"%PDF-1.4\n")
        offsets = [0]
        for i, obj in enumerate(objects, 1):
            offsets.append(len(pdf))
            pdf.extend(b"%d 0 obj\n" % i + obj + b"\nendobj\n")
        xref = len(pdf)
        pdf.extend(b"xref\n0 %d\n0000000000 65535 f \n" % len(offsets))
        pdf.extend(b"".join(b"%010d 00000 n \n" % offset for offset in offsets[1:]))
        pdf.extend(b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(offsets), xref))

        ocr = Mock()
        ocr.predict.side_effect = [
            [{
                "rec_texts": ["Profession", "Background", "Employer"],
                "rec_boxes": [(850, 479, 960, 501), (300, 499, 430, 519), (850, 525, 960, 547)],
            }],
            [
                {"rec_texts": ["Expiry Date"], "rec_boxes": [(100, 30, 200, 56)]},
                {"rec_texts": ["Issue Date"], "rec_boxes": [(100, 30, 200, 56)]},
            ],
        ]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "permit-with-text.pdf"
            path.write_bytes(pdf)
            with patch.dict(sys.modules, {"paddleocr": Mock(PaddleOCR=Mock(return_value=ocr))}):
                data = recognize_document(path, "uaeResidencePermit")

        self.assertEqual(data, {
            "residencepermitID": "784000012345678",
            "visaID": "103/2025/7654321",
            "visaValidUntil": "2028-09-25",
            "currentOccupation": "Civil Engineer",
            "employer": "Example Company",
        })
        self.assertEqual(ocr.predict.call_count, 2)

    def test_enlarges_a_small_permit_image_when_the_numbers_are_read_but_labels_are_missing(self) -> None:
        import numpy as np

        low_resolution = result(["784000012345678", "103/2025/2/765432"])
        low_resolution["doc_preprocessor_res"] = {"output_img": np.zeros((250, 400, 3), dtype=np.uint8)}
        complete = result([
            "ID Number: 784000012345678",
            "File: 103/2025/2/765432",
            "Expiry Date: 25/09/2028",
            "_Professionll: Engineer",
            "Employer: Example Company",
        ])
        ocr = Mock()
        ocr.predict.side_effect = [[low_resolution], [complete]]
        with patch.dict(sys.modules, {"paddleocr": Mock(PaddleOCR=Mock(return_value=ocr))}):
            data = recognize_document(Path("small-permit.png"), "uaeResidencePermit")

        self.assertEqual(data, {
            "residencepermitID": "784000012345678",
            "visaID": "103/2025/2/765432",
            "visaValidUntil": "2028-09-25",
            "currentOccupation": "Engineer",
            "employer": "Example Company",
        })
        self.assertEqual(ocr.predict.call_count, 2)
        self.assertEqual(ocr.predict.call_args.args[0].shape, (750, 1200, 3))

    def test_rejects_empty_ocr_result(self) -> None:
        with self.assertRaisesRegex(ValueError, "no document pages"):
            _select_document_page([], "uaeResidencePermit")

    def test_validates_type_and_png_extension(self) -> None:
        self.assertEqual(_validate_document_type("passport"), "passport")
        self.assertEqual(_validate_document_type("russianBirthCertificate"), "russianBirthCertificate")
        self.assertEqual(_validate_document_type("russianMarriageCertificate"), "russianMarriageCertificate")

        with self.assertRaisesRegex(ValueError, "document type"):
            _validate_document_type("unknown")

        with tempfile.TemporaryDirectory() as directory:
            png_path = Path(directory) / "permit.png"
            png_path.write_bytes(b"png")
            self.assertEqual(_validate_input_path(str(png_path)), png_path.resolve())

            unsupported_path = Path(directory) / "permit.bmp"
            unsupported_path.write_bytes(b"bmp")

            with self.assertRaisesRegex(ValueError, "JPG, JPEG, PNG, and PDF"):
                _validate_input_path(str(unsupported_path))

    @unittest.skipUnless(importlib.util.find_spec("PIL") and importlib.util.find_spec("numpy"), "OCR image dependencies are unavailable")
    def test_reads_rotated_side_strip_only_for_internal_passport_page(self) -> None:
        from PIL import Image

        class FakeOcr:
            shapes: list[tuple[int, ...]] = []

            def predict(self, image: object) -> list[dict[str, object]]:
                self.shapes.append(image.shape)
                return [{"rec_texts": ["1234567890"]}]

        with tempfile.TemporaryDirectory() as directory:
            image_path = Path(directory) / "document.png"
            Image.new("RGB", (1000, 1200), "white").save(image_path)
            anchored = result(["Фамилия", "ИВАНОВА", "Имя", "АННА"])
            blocks = [
                {"text": text, "box": box}
                for text, box in zip(anchored["rec_texts"], anchored["rec_boxes"])
            ]
            ocr = FakeOcr()
            candidates = _read_rotated_side_numbers(ocr, image_path, [blocks])

        self.assertEqual(candidates, {0: ["1234567890", "1234567890"]})
        self.assertEqual(len(ocr.shapes), 2)
        self.assertTrue(all(shape[1] > shape[0] for shape in ocr.shapes))

    @unittest.skipUnless(importlib.util.find_spec("PIL") and importlib.util.find_spec("pypdfium2"), "OCR PDF dependencies are unavailable")
    def test_renders_only_anchored_pdf_page_for_side_retry(self) -> None:
        from PIL import Image

        class FakeOcr:
            calls = 0

            def predict(self, image: object) -> list[dict[str, object]]:
                self.calls += 1
                return [{"rec_texts": ["1234567890"]}]

        with tempfile.TemporaryDirectory() as directory:
            pdf_path = Path(directory) / "document.pdf"
            first = Image.new("RGB", (400, 500), "white")
            second = Image.new("RGB", (400, 500), "white")
            first.save(pdf_path, save_all=True, append_images=[second])
            anchored = result(["Фамилия", "ИВАНОВА", "Имя", "АННА"])
            blocks = [
                {"text": text, "box": box}
                for text, box in zip(anchored["rec_texts"], anchored["rec_boxes"])
            ]
            ocr = FakeOcr()
            candidates = _read_rotated_side_numbers(ocr, pdf_path, [[], blocks])

        self.assertEqual(candidates, {1: ["1234567890", "1234567890"]})
        self.assertEqual(ocr.calls, 2)

    @unittest.skipUnless(importlib.util.find_spec("PIL") and importlib.util.find_spec("pypdfium2"), "OCR PDF dependencies are unavailable")
    def test_renders_each_internal_pdf_page_before_ocr(self) -> None:
        from PIL import Image

        class FakeOcr:
            shapes: list[tuple[int, ...]] = []

            def predict(self, image: object) -> list[dict[str, object]]:
                self.shapes.append(image.shape)
                return [{"rec_texts": []}]

        with tempfile.TemporaryDirectory() as directory:
            pdf_path = Path(directory) / "document.pdf"
            first = Image.new("RGB", (400, 500), "white")
            second = Image.new("RGB", (400, 500), "white")
            first.save(pdf_path, save_all=True, append_images=[second])
            ocr = FakeOcr()
            results = _predict_internal_pdf_pages(ocr, pdf_path)

        self.assertEqual(len(results), 2)
        self.assertEqual(len(ocr.shapes), 2)
        self.assertTrue(all(shape[0] >= 500 for shape in ocr.shapes))


if __name__ == "__main__":
    unittest.main()
