from __future__ import annotations

from collections.abc import Generator
from contextlib import closing, redirect_stdout
import json
import os
from pathlib import Path
import re
import sys
import traceback
from typing import Any, cast

from birth_certificate_layout import registry_district_line
from certificate_parser import merge_birth_certificate_pages, merge_marriage_certificate_pages
from internal_passport_parser import authority_prefix_box, merge_internal_passport_pages, page_anchor_groups
from marriage_certificate_layout import DAY
from mrz_parser import parse_passport_data
from ocr_config import (
    create_pipeline_settings,
    get_primary_profile,
    get_required_model_names,
)
from passport_data_model import (
    BirthCertificateData,
    DocumentType,
    InternalPassportData,
    MarriageCertificateData,
    OcrTextBlock,
    PassportData,
    ResidencePermitData,
)
from residence_permit_parser import (
    expiry_label_needs_retry,
    is_residence_permit_date_label,
    match_residence_permit,
    parse_residence_permit_data,
    pdf_date_values,
)


RESULT_PREFIX = "OCR_RESULT:"
DOCUMENT_TYPES: tuple[DocumentType, ...] = (
    "passport",
    "russianBirthCertificate",
    "russianInternalPassport",
    "russianMarriageCertificate",
    "uaeResidencePermit",
)
SUPPORTED_EXTENSIONS = {".jpeg", ".jpg", ".pdf", ".png"}


def recognize_document(
    document_file_path: Path, document_type: DocumentType
) -> PassportData | InternalPassportData | ResidencePermitData | BirthCertificateData | MarriageCertificateData:
    os.environ.setdefault("PADDLE_PDX_MODEL_SOURCE", "bos")
    os.environ.setdefault("PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK", "True")

    with redirect_stdout(sys.stderr):
        from paddleocr import PaddleOCR

        profile = get_primary_profile(document_type)
        model_root = _get_bundled_model_root()
        ocr = PaddleOCR(**create_pipeline_settings(profile, model_root))
        results = (
            _predict_internal_pdf_pages(ocr, document_file_path)
            if document_type == "russianInternalPassport"
            and document_file_path.suffix.lower() == ".pdf"
            else list(ocr.predict(str(document_file_path)))
        )

        if document_type == "uaeResidencePermit":
            return _select_residence_permit_page(results, ocr, document_file_path)

        if document_type == "russianInternalPassport":
            if not results:
                raise ValueError("OCR returned no document pages.")
            pages = [_supplement_internal_authority(ocr, result) for result in results]
            parsed = merge_internal_passport_pages(pages)
            if parsed["internalPassportNumber"] is None:
                supplemental = _read_rotated_side_numbers(
                    ocr, document_file_path, pages
                )
                if supplemental:
                    return merge_internal_passport_pages(pages, supplemental)
            return parsed

    with redirect_stdout(sys.stderr):
        parsed = _select_document_page(results, document_type, ocr)
    if document_type == "russianBirthCertificate" and document_file_path.suffix.lower() != ".pdf":
        with redirect_stdout(sys.stderr):
            birth = _retry_birth_missing_names(ocr, document_file_path, results, cast(BirthCertificateData, parsed))
            return _retry_birth_mother_surname(ocr, document_file_path, results, birth)
    return parsed


NAME_LOOKALIKES = str.maketrans({
    "A": "А", "B": "В", "C": "С", "E": "Е", "H": "Н", "K": "К", "M": "М",
    "O": "О", "P": "Р", "T": "Т", "X": "Х", "Y": "У",
    "a": "а", "c": "с", "e": "е", "n": "н", "o": "о", "p": "р", "r": "г", "x": "х", "y": "у",
})


def _retry_birth_missing_names(
    ocr: Any, document_file_path: Path, results: list[Any], parsed: BirthCertificateData
) -> BirthCertificateData:
    """Re-reads mixed-script names from grayscale crops of their own sections."""
    if not results:
        return parsed
    blocks = _extract_text_blocks(results[0])
    markers = {
        "Child": next((block for block in blocks if "родил" in block["text"].casefold()), None),
        "Father": next((block for block in blocks if block["text"].strip().casefold() == "отец"), None),
        "Mother": next((block for block in blocks if block["text"].strip().casefold() == "мать"), None),
    }
    try:
        from PIL import Image, ImageOps
        import numpy as np

        with Image.open(document_file_path) as source:
            image = source.convert("RGB")
        for role in ("Child", "Father", "Mother"):
            prefix = f"birthCertificate{role}"
            if parsed[f"{prefix}GivenName"] and parsed[f"{prefix}Patronymic"]:
                continue
            marker = markers[role]
            if marker is None:
                continue
            marker_y = (marker["box"][1] + marker["box"][3]) / 2
            names = [
                block for block in blocks
                if marker_y - (90 if role == "Child" else 5) < (block["box"][1] + block["box"][3]) / 2 < marker_y + (5 if role == "Child" else 65)
                and re.fullmatch(r"[А-Яа-яЁёA-Za-z-]+\s+[А-Яа-яЁёA-Za-z-]+", block["text"])
                and not block["text"].casefold().startswith("граждан")
                and block["box"][0] > marker["box"][2] + 60
            ]
            if len(names) != 1:
                continue
            name_block = names[0]
            left = max(0, name_block["box"][0] - 30)
            top = max(0, name_block["box"][1] - 42)
            right = min(image.width, name_block["box"][2] + 34)
            bottom = min(image.height, name_block["box"][3] + 10)
            crop = ImageOps.autocontrast(ImageOps.grayscale(image.crop((left, top, right, bottom)))).convert("RGB")
            recognized = [
                str(text).strip().translate(NAME_LOOKALIKES).title()
                for result in ocr.predict(np.asarray(crop))
                for text in result.get("rec_texts", [])
            ]
            full_names = {
                text for text in recognized
                if re.fullmatch(r"[А-ЯЁ][а-яё-]+\s+[А-ЯЁ][а-яё-]+", text)
                and not text.upper().startswith("ИМЯ ")
            }
            if len(full_names) != 1:
                continue
            surname_blocks = [
                block for block in blocks
                if 0 < name_block["box"][1] - block["box"][1] < 50
                and block["box"][3] - block["box"][1] >= (name_block["box"][3] - name_block["box"][1]) * 0.75
                and re.fullmatch(r"[А-ЯЁ][а-яё-]{3,}", block["text"])
                and block["box"][0] > marker["box"][2] + 60
            ]
            if len(surname_blocks) == 1 and parsed[f"{prefix}Surname"] is None:
                parsed[f"{prefix}Surname"] = surname_blocks[0]["text"]
            given_name, patronymic = full_names.pop().split()
            parsed[f"{prefix}GivenName"] = parsed[f"{prefix}GivenName"] or given_name
            parsed[f"{prefix}Patronymic"] = parsed[f"{prefix}Patronymic"] or patronymic
    except Exception:
        return parsed
    return parsed


def _retry_birth_mother_surname(
    ocr: Any, document_file_path: Path, results: list[Any], parsed: BirthCertificateData
) -> BirthCertificateData:
    """Re-reads a clipped maternal surname when the first pass lost its initial letter."""
    if not results:
        return parsed
    blocks = _extract_text_blocks(results[0])
    mother = next((block for block in blocks if block["text"].strip().casefold() == "мать"), None)
    if mother is None:
        return parsed
    marker_y = (mother["box"][1] + mother["box"][3]) / 2
    candidates = [
        block for block in blocks
        if mother["box"][1] - 35 <= (block["box"][1] + block["box"][3]) / 2 <= marker_y + 35
        and block["box"][0] > mother["box"][2] + 100
        and block["box"][3] - block["box"][1] >= (mother["box"][3] - mother["box"][1]) * 0.65
        and re.fullmatch(r"[А-Яа-яЁё-]{4,}", block["text"])
    ]
    if len(candidates) != 1:
        return parsed
    original = candidates[0]
    if not original["text"][0].islower():
        return parsed
    try:
        from PIL import Image
        import numpy as np

        with Image.open(document_file_path) as image:
            left = max(0, original["box"][0] - 64)
            top = max(0, original["box"][1] - 19)
            right = min(image.width, original["box"][2] + 80)
            bottom = min(image.height, original["box"][3] + 47)
            crop = np.asarray(image.convert("RGB").crop((left, top, right, bottom)))
        recognized = [
            str(text).strip()
            for result in ocr.predict(crop)
            for text in result.get("rec_texts", [])
        ]
    except Exception:
        return parsed

    replacements = {
        text for text in recognized
        if re.fullmatch(r"[А-ЯЁ][а-яё-]{4,}", text)
        and len(text) == len(original["text"]) + 1
        and text.casefold().endswith(original["text"].casefold())
        and text in {
            parsed["birthCertificateChildSurname"],
            parsed["birthCertificateFatherSurname"],
        }
    }
    if len(replacements) == 1:
        parsed["birthCertificateMotherSurname"] = replacements.pop()
    return parsed


def _reread_birth_word(ocr: Any, page: Any, block: OcrTextBlock) -> str | None:
    """Re-reads a word in the same raster and coordinates used by the first OCR pass."""
    left, top, right, bottom = block["box"]
    height = bottom - top
    if height <= 0 or right <= left:
        return None
    side_padding = 2 * round(height * 0.2)
    # Trim the lower edge to avoid including the printed annotation below the value.
    bounds = (
        left - side_padding,
        top - round(height * 0.16),
        right + side_padding + round(height * 0.08),
        bottom - round(height * 0.24),
    )
    candidates = {
        text.casefold()
        for text, score in _reread_crop(ocr, page, bounds, (1, 2))
        if score >= 0.85 and re.fullmatch(r"[А-Яа-яЁё]+(?:-[А-Яа-яЁё]+)*", text)
    }
    return next(iter(candidates)) if len(candidates) == 1 else None


def _reread_marriage_day(ocr: Any, page: Any, bounds: tuple[int, int, int, int]) -> int | None:
    candidates = {
        int(match[1])
        for text, score in _reread_crop(ocr, page, bounds, (2, 3))
        if score >= 0.85 and (match := DAY.fullmatch(text))
    }
    return next(iter(candidates)) if len(candidates) == 1 else None


def _reread_birth_registry_line(ocr: Any, page: Any, block: OcrTextBlock) -> str | None:
    left, top, right, bottom = block["box"]
    height = bottom - top
    # Crop out the small printed annotation that overlaps the top of the value.
    bounds = (left - round(height / 12), top + round(height * 0.3), right + round(height / 6), bottom + round(height * 0.05))
    candidates = {
        value for text, score in _reread_crop(ocr, page, bounds, (2,), source_bgr=True)
        if score >= 0.8 and (value := registry_district_line(text, block["text"]))
    }
    return next(iter(candidates)) if len(candidates) == 1 else None


def _supplement_internal_authority(ocr: Any, result: Any) -> list[OcrTextBlock]:
    blocks = _extract_text_blocks(result)
    bounds = authority_prefix_box(blocks)
    if bounds is None:
        return blocks
    candidates = {
        text.upper() for text, score in _reread_crop(ocr, result, bounds, (1, 2))
        if score >= 0.88 and re.search(r"\b(?:О?УФМС|МВД|РОССИИ)\b", text, re.IGNORECASE)
    }
    if len(candidates) == 1:
        blocks.append({"text": candidates.pop(), "box": bounds})
    return blocks


def _reread_crop(
    ocr: Any, page: Any, bounds: tuple[int, int, int, int], scales: tuple[int, ...],
    *, source_bgr: bool = False,
) -> list[tuple[str, float]]:
    import numpy as np
    from PIL import Image, ImageOps

    pixels = page.get("doc_preprocessor_res", {}).get("output_img")
    if not isinstance(pixels, np.ndarray) or pixels.ndim not in (2, 3):
        return []

    left, top, right, bottom = bounds
    left, top = max(0, left), max(0, top)
    right, bottom = min(pixels.shape[1], right), min(pixels.shape[0], bottom)
    if right <= left or bottom <= top:
        return []

    region = pixels[top:bottom, left:right]
    if source_bgr and region.ndim == 3 and region.shape[2] == 3:
        region = region[:, :, ::-1]
    crop = Image.fromarray(region)
    gray = ImageOps.autocontrast(ImageOps.grayscale(crop))
    crops = [
        np.asarray(ImageOps.expand(
            gray.resize((gray.width * scale, gray.height * scale), Image.Resampling.LANCZOS),
            border=14,
            fill="white",
        ).convert("RGB"))
        for scale in scales
    ]
    try:
        return [
            (text.strip(), float(score))
            for result in ocr.predict(crops)
            for text, score in zip(result.get("rec_texts", []), result.get("rec_scores", []))
        ]
    except Exception:
        return []


def _select_document_page(
    results: list[Any], document_type: DocumentType, ocr: Any = None
) -> PassportData | InternalPassportData | ResidencePermitData | BirthCertificateData | MarriageCertificateData:
    if document_type == "passport":
        return _select_passport_page(results)
    if document_type == "russianInternalPassport":
        return _select_internal_passport_pages(results)
    if document_type == "russianBirthCertificate":
        def reread_word(index: int, block: OcrTextBlock) -> str | None:
            return _reread_birth_word(ocr, results[index], block) if ocr is not None else None

        def reread_registry_line(index: int, block: OcrTextBlock) -> str | None:
            return _reread_birth_registry_line(ocr, results[index], block) if ocr is not None else None

        return merge_birth_certificate_pages(
            [_extract_text_blocks(result) for result in results],
            reread_word=reread_word,
            reread_registry_line=reread_registry_line,
        )
    if document_type == "russianMarriageCertificate":
        def reread_day(index: int, bounds: tuple[int, int, int, int]) -> int | None:
            return _reread_marriage_day(ocr, results[index], bounds) if ocr is not None else None

        return merge_marriage_certificate_pages(
            [_extract_text_blocks(result) for result in results],
            reread_day=reread_day,
        )

    return _select_residence_permit_page(results)


def _select_internal_passport_pages(results: Any) -> InternalPassportData:
    pages = [_extract_text_blocks(result) for result in results]
    if not pages:
        raise ValueError("OCR returned no document pages.")
    return merge_internal_passport_pages(pages)


def _predict_internal_pdf_pages(ocr: Any, document_file_path: Path) -> list[Any]:
    """Renders internal-passport PDF pages at a readable resolution."""
    import numpy as np
    import pypdfium2

    results: list[Any] = []
    with pypdfium2.PdfDocument(str(document_file_path)) as pdf:
        for index in range(len(pdf)):
            page = pdf[index]
            try:
                scale = min(1.5, 3000 / max(page.get_size()))
                image = page.render(scale=scale).to_pil().convert("RGB")
                results.extend(ocr.predict(np.asarray(image)))
            finally:
                page.close()
    return results


def _read_rotated_side_numbers(
    ocr: Any, document_file_path: Path, pages: list[list[OcrTextBlock]]
) -> dict[int, list[str]]:
    """Retries only the side strip of relevant pages in both orientations."""
    from PIL import Image
    import numpy as np

    relevant_indexes = [
        index for index, blocks in enumerate(pages) if any(page_anchor_groups(blocks))
    ]
    if not relevant_indexes:
        return {}

    strips: dict[int, Image.Image] = {}
    try:
        if document_file_path.suffix.lower() == ".pdf":
            import pypdfium2

            with pypdfium2.PdfDocument(str(document_file_path)) as pdf:
                for index in relevant_indexes:
                    page = pdf[index]
                    try:
                        strips[index] = page.render(scale=1.5).to_pil().copy()
                    finally:
                        page.close()
        else:
            with Image.open(document_file_path) as source:
                strips[0] = source.copy()

        recognized: dict[int, list[str]] = {}
        for index, image in strips.items():
            left = int(image.width * 0.80)
            side = image.crop((left, 0, image.width, image.height))
            texts: list[str] = []
            for angle in (90, 270):
                rotated = side.rotate(angle, expand=True).convert("RGB")
                for result in ocr.predict(np.asarray(rotated)):
                    texts.extend(str(text) for text in result.get("rec_texts", []))
            if texts:
                recognized[index] = texts
        return recognized
    except Exception:
        return {}


def _select_passport_page(results: Any) -> PassportData:
    has_pages = False

    for result in results:
        has_pages = True
        passport_data = parse_passport_data(_extract_text_blocks(result))

        if passport_data["issuedByCountry"] == "RUS":
            return passport_data

    if not has_pages:
        raise ValueError("OCR returned no document pages.")

    return parse_passport_data([])


def _select_residence_permit_page(
    results: list[Any],
    ocr: Any = None,
    path: Path | None = None,
) -> ResidencePermitData:
    if not results:
        raise ValueError("OCR returned no document pages.")

    for index, result in enumerate(results):
        blocks = _extract_text_blocks(result)
        pdf_blocks: list[OcrTextBlock] = []
        if ocr is not None and path is not None and path.suffix.lower() == ".pdf":
            blocks, pdf_blocks = _residence_permit_pdf_blocks(ocr, path, index, result, blocks)
        best = match_residence_permit(blocks, pdf_blocks)
        if (
            ocr is not None and path is not None and path.suffix.lower() != ".pdf"
            and 2 <= best.score[2] < len(best.data)
        ):
            if (enlarged := _upscaled_permit_image(result)) is not None:
                for retry_result in ocr.predict(enlarged):
                    candidate = match_residence_permit(_extract_text_blocks(retry_result))
                    if candidate.is_plausible and candidate.score > best.score:
                        best = candidate
        if ocr is not None and path is not None and best.linked_fields < 3:
            with closing(_rotated_residence_permit_page(ocr, path, index)) as rotated_results:
                for rotated in rotated_results:
                    candidate = match_residence_permit(_extract_text_blocks(rotated))
                    if candidate.is_plausible and candidate.score > best.score:
                        best = candidate
                    if best.linked_fields >= 3 and all(best.data.values()):
                        break
        if best.is_plausible:
            return best.data

    return parse_residence_permit_data([])


def _upscaled_permit_image(result: Any) -> Any:
    import numpy as np
    from PIL import Image, ImageOps

    pixels = result.get("doc_preprocessor_res", {}).get("output_img")
    if not isinstance(pixels, np.ndarray):
        return None
    height, width = pixels.shape[:2]
    if not 0 < max(width, height) <= 1200:
        return None
    scale = min(3.0, 2400 / max(width, height))
    gray = ImageOps.autocontrast(ImageOps.grayscale(Image.fromarray(pixels)))
    resized = gray.resize((round(width * scale), round(height * scale)), Image.Resampling.LANCZOS)
    return np.asarray(resized.convert("RGB"))


def _residence_permit_pdf_blocks(
    ocr: Any, path: Path, index: int, result: Any, blocks: list[OcrTextBlock]
) -> tuple[list[OcrTextBlock], list[OcrTextBlock]]:
    """Maps visible PDF text and raster labels into the same page coordinates."""
    import pypdfium2

    with pypdfium2.PdfDocument(str(path)) as pdf, closing(pdf[index]) as page:
        with closing(page.get_textpage()) as text_page:
            rects = [text_page.get_rect(i) for i in range(text_page.count_rects())]
            text_rects = [
                (rect, text) for rect in rects
                if rect[0] < rect[2] and rect[1] < rect[3]
                and (text := text_page.get_text_bounded(*rect).strip())
            ]
        if not text_rects:
            return blocks, []

        scale = min(2.0, 3000 / max(page.get_size()))
        with closing(page.render(scale=scale)) as bitmap:
            position = bitmap.get_posconv(page)
            native = []
            for (left, bottom, right, top), text in text_rects:
                x0, y0 = position.to_bitmap(left, top)
                x1, y1 = position.to_bitmap(right, bottom)
                native.append({"text": text, "box": (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))})

            pixels = result.get("doc_preprocessor_res", {}).get("output_img")
            if pixels is not None:
                height, width = pixels.shape[:2]
                blocks = [
                    {
                        "text": block["text"],
                        "box": (
                            round(block["box"][0] * bitmap.width / width),
                            round(block["box"][1] * bitmap.height / height),
                            round(block["box"][2] * bitmap.width / width),
                            round(block["box"][3] * bitmap.height / height),
                        ),
                    }
                    for block in blocks
                ]

            dates = pdf_date_values(native)
            if 0 < len(dates) <= 4 and expiry_label_needs_retry([*native, *blocks]):
                blocks = [*blocks, *_read_residence_permit_date_labels(ocr, bitmap.to_pil(), dates)]
            return blocks, native


def _read_residence_permit_date_labels(ocr: Any, image: Any, dates: list[OcrTextBlock]) -> list[OcrTextBlock]:
    """Re-reads the small printed labels beside dates from the PDF text layer."""
    import numpy as np
    from PIL import Image, ImageOps

    scale, border = 2, 14
    crops = []
    offsets = []
    for date_block in dates:
        _, top, right, bottom = date_block["box"]
        height = bottom - top
        left = max(0, right + round(2.4 * height))
        crop_top = max(0, top - round(0.35 * height))
        crop_right = min(image.width, right + round(12.6 * height))
        crop_bottom = min(image.height, bottom + round(1.8 * height))
        if left >= crop_right or crop_top >= crop_bottom:
            continue
        gray = ImageOps.autocontrast(ImageOps.grayscale(image.crop((left, crop_top, crop_right, crop_bottom))))
        enlarged = gray.resize((gray.width * scale, gray.height * scale), Image.Resampling.LANCZOS)
        crops.append(np.asarray(ImageOps.expand(enlarged, border=border, fill="white").convert("RGB")))
        offsets.append((left, crop_top))
    if not crops:
        return []

    labels: list[OcrTextBlock] = []
    for result, (left, top) in zip(ocr.predict(crops), offsets):
        for block in _extract_text_blocks(result):
            if not is_residence_permit_date_label(block["text"]):
                continue
            x0, y0, x1, y1 = block["box"]
            labels.append({
                "text": block["text"],
                "box": (
                    left + round((x0 - border) / scale),
                    top + round((y0 - border) / scale),
                    left + round((x1 - border) / scale),
                    top + round((y1 - border) / scale),
                ),
            })
    return labels


def _rotated_residence_permit_page(
    ocr: Any, path: Path, page_index: int
) -> Generator[Any, None, None]:
    """Retries one page with the existing OCR model at each quarter-turn."""
    import numpy as np

    angles = (90, 270, 180)
    if path.suffix.lower() == ".pdf":
        import pypdfium2

        with pypdfium2.PdfDocument(str(path)) as pdf:
            page = pdf[page_index]
            try:
                scale = min(2.0, 3000 / max(page.get_size()))
                for angle in angles:
                    image = page.render(scale=scale, rotation=angle).to_pil().convert("RGB")
                    yield from ocr.predict(np.asarray(image))
            finally:
                page.close()
        return

    from PIL import Image, ImageOps

    with Image.open(path) as image:
        pixels = np.asarray(ImageOps.exif_transpose(image).convert("RGB"))
    for angle in angles:
        rotated = np.ascontiguousarray(np.rot90(pixels, -(angle // 90)))
        yield from ocr.predict(rotated)


def _extract_text_blocks(result: Any) -> list[OcrTextBlock]:
    blocks: list[OcrTextBlock] = []
    recognized_texts = result.get("rec_texts", [])
    recognized_boxes = result.get("rec_boxes")

    for index, text in enumerate(recognized_texts):
        recognized_text = str(text).strip()

        if not recognized_text:
            continue

        raw_box = (
            recognized_boxes[index]
            if recognized_boxes is not None
            else (0, index, 0, index)
        )
        box = tuple(int(value) for value in raw_box[:4])
        blocks.append({"box": box, "text": recognized_text})

    return blocks


def _get_bundled_model_root() -> Path | None:
    if not getattr(sys, "frozen", False):
        return None

    model_root = Path(sys.executable).resolve().parent / "models"

    if not all(
        (model_root / model_name).is_dir()
        for model_name in get_required_model_names()
    ):
        raise FileNotFoundError("Required OCR models are missing.")

    return model_root


def _validate_input_path(raw_path: str) -> Path:
    input_path = Path(raw_path).resolve(strict=True)

    if not input_path.is_file():
        raise ValueError("The OCR input must be a file.")

    if input_path.suffix.lower() not in SUPPORTED_EXTENSIONS:
        raise ValueError("Only JPG, JPEG, PNG, and PDF files are supported.")

    return input_path


def _validate_document_type(raw_document_type: str) -> DocumentType:
    if raw_document_type not in DOCUMENT_TYPES:
        raise ValueError("The requested document type is not supported.")

    return cast(DocumentType, raw_document_type)


def main() -> int:
    if len(sys.argv) != 3:
        print(
            "Usage: recognize_passport.py <document-type> <document-file-path>",
            file=sys.stderr,
        )
        return 2

    try:
        document_type = _validate_document_type(sys.argv[1])
        document_data = recognize_document(
            _validate_input_path(sys.argv[2]), document_type
        )
    except Exception as error:
        traceback.print_exc(file=sys.stderr)
        print(f"OCR failed: {error}", file=sys.stderr)
        return 1

    print(f"{RESULT_PREFIX}{json.dumps(document_data)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
