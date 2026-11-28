from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import date
import re
from typing import Callable, cast

from passport_data_model import OcrTextBlock, ResidencePermitData


_LABELS = {
    field: re.compile(pattern, re.IGNORECASE)
    for field, pattern in {
        "residencepermitID": r"\b(?:U\s*I\s*D(?:\s*(?:NUMBER|NO)\b\.?|\b)|ID\s+NUMBER\b\.?)",
        "visaID": r"\bFILE(?:\s*(?:NUMBER\b|NO\b\.?)|\b)",
        "visaValidUntil": r"\bEXPIRY\s*DATE[IL1]?\b",
        "currentOccupation": r"(?<![A-Z])[A_]?PROFESSION(?:[IL1]{1,2}|A)?\b",
        "employer": r"EMPLOYER\b",
    }.items()
}
_ISSUE_DATE = re.compile(r"\bISSUE\s*DATE\b", re.IGNORECASE)
_OTHER_LABEL = re.compile(r"\b(?:PLACE\s+OF\s+ISSUE|PASSPORT\s*(?:NO|NUMBER))\b|^NAME\s*:?$", re.IGNORECASE)
_NUMERIC_OCR_CORRECTIONS = str.maketrans(
    {"B": "8", "D": "0", "I": "1", "L": "1", "O": "0", "Q": "0", "S": "5", "Z": "2"}
)


@dataclass(frozen=True)
class ResidencePermitMatch:
    data: ResidencePermitData
    label_count: int
    linked_fields: int

    @property
    def score(self) -> tuple[int, int, int]:
        return self.linked_fields, self.label_count, sum(value is not None for value in self.data.values())

    @property
    def is_plausible(self) -> bool:
        return self.label_count >= 2 and self.linked_fields > 0


@dataclass(frozen=True)
class _FieldMatch:
    value: str
    source: OcrTextBlock
    linked: bool


def has_residence_permit_anchors(ocr_blocks: list[OcrTextBlock]) -> bool:
    """Return whether a page contains enough permit labels to identify the layout."""
    return _count_labels(ocr_blocks) >= 2


def parse_residence_permit_data(
    ocr_blocks: list[OcrTextBlock],
) -> ResidencePermitData:
    """Extract the supported UAE Residence Permit fields from positioned OCR text."""
    return match_residence_permit(ocr_blocks).data


def match_residence_permit(
    ocr_blocks: list[OcrTextBlock], pdf_blocks: list[OcrTextBlock] | None = None,
) -> ResidencePermitMatch:
    """Separates fields linked to a label from values recovered by format alone."""
    field_parsers = {
        "currentOccupation": _parse_text_value,
        "employer": _parse_text_value,
        "residencepermitID": _parse_uid,
        "visaID": _parse_file_number,
        "visaValidUntil": _parse_visual_date,
    }
    native = pdf_blocks or []
    labels = [*native, *ocr_blocks]
    fields = {
        field: _parse_field(field, labels, ocr_blocks, native, parser)
        for field, parser in field_parsers.items()
    }
    used = Counter(id(match.source) for match in fields.values() if match)
    accepted = {
        field: match if match and used[id(match.source)] == 1 else None
        for field, match in fields.items()
    }
    return ResidencePermitMatch(
        cast(ResidencePermitData, {field: match.value if match else None for field, match in accepted.items()}),
        _count_labels(labels),
        sum(bool(match and match.linked) for match in accepted.values()),
    )


def expiry_label_needs_retry(blocks: list[OcrTextBlock]) -> bool:
    return not any(_LABELS["visaValidUntil"].search(block["text"]) for block in blocks)


def is_residence_permit_date_label(text: str) -> bool:
    return bool(_LABELS["visaValidUntil"].search(text) or _ISSUE_DATE.search(text))


def pdf_date_values(blocks: list[OcrTextBlock]) -> list[OcrTextBlock]:
    return [
        block for block in blocks
        if re.fullmatch(r"\d{2,4}[/.-]\d{2}[/.-]\d{2,4}", block["text"])
        and _parse_visual_date(block["text"])
    ]


def _count_labels(blocks: list[OcrTextBlock]) -> int:
    return sum(any(pattern.search(block["text"]) for block in blocks) for pattern in _LABELS.values())


def _parse_field(
    field: str,
    labels: list[OcrTextBlock],
    ocr_blocks: list[OcrTextBlock],
    pdf_blocks: list[OcrTextBlock],
    parser: Callable[[str], str | None],
) -> _FieldMatch | None:
    pattern = _LABELS[field]
    issue_labels = [
        block for block in labels if field == "visaValidUntil" and _ISSUE_DATE.search(block["text"])
    ]

    for label in labels:
        match = pattern.search(label["text"])
        if match is None:
            continue

        pdf_candidates = _rank_nearby_values(
            label, _exclude_issue_date(label, pdf_blocks, issue_labels), parser,
            precise_row=parser is _parse_text_value,
        )
        if pdf_candidates:
            return _best_nearby_value(pdf_candidates, label)

        inline_value = label["text"][match.end():]
        parsed_inline_value = parser(inline_value)
        candidates = _rank_nearby_values(label, _exclude_issue_date(label, ocr_blocks, issue_labels), parser)
        if parsed_inline_value and match.start() == 0 and (
            parser is not _parse_text_value
            or inline_value.lstrip().startswith(":")
            or not candidates
            or candidates[0][0][0] == 2
        ):
            return _FieldMatch(parsed_inline_value, label, True)
        if candidates:
            return _best_nearby_value(candidates, label)

    if field in {"residencepermitID", "visaID"}:
        if pdf_blocks:
            native_values = _matching_values(
                [block for block in pdf_blocks if re.fullmatch(r"[\d\s/.-]+", block["text"])],
                parser,
            )
            if native_values:
                return _unique_match(native_values)
        return _unique_match(_matching_values(ocr_blocks, parser))
    if field == "visaValidUntil" and not issue_labels and not pdf_date_values(pdf_blocks):
        return _unique_match(_matching_values(ocr_blocks, parser))

    return None


def _exclude_issue_date(
    label: OcrTextBlock, blocks: list[OcrTextBlock], issue_labels: list[OcrTextBlock]
) -> list[OcrTextBlock]:
    return [
        block for block in blocks
        if not any(_box_distance(issue, block) < _box_distance(label, block) for issue in issue_labels)
    ]


def _best_nearby_value(
    candidates: list[tuple[tuple[int, int, int], str, OcrTextBlock]], label: OcrTextBlock
) -> _FieldMatch | None:
    best_score, best_value, source = candidates[0]
    if any(
        score[0] == best_score[0]
        and sum(score[1:]) - sum(best_score[1:]) <= _box_height(label["box"])
        and value != best_value
        for score, value, _ in candidates[1:]
    ):
        return None
    return _FieldMatch(best_value, source, True)


def _box_distance(label: OcrTextBlock, block: OcrTextBlock) -> int:
    a, b = label["box"], block["box"]
    dx = max(a[0] - b[2], b[0] - a[2], 0)
    dy = max(a[1] - b[3], b[1] - a[3], 0)
    return dx * dx + dy * dy


def _matching_values(
    ocr_blocks: list[OcrTextBlock], parser: Callable[[str], str | None]
) -> dict[str, OcrTextBlock]:
    return {
        parsed_value: block
        for block in ocr_blocks
        if not _is_label(block["text"])
        if (parsed_value := parser(block["text"])) is not None
    }


def _unique_match(values: dict[str, OcrTextBlock]) -> _FieldMatch | None:
    if len(values) != 1:
        return None
    value, source = next(iter(values.items()))
    return _FieldMatch(value, source, False)


def _rank_nearby_values(
    label: OcrTextBlock,
    ocr_blocks: list[OcrTextBlock],
    parser: Callable[[str], str | None],
    *,
    precise_row: bool = False,
) -> list[tuple[tuple[int, int, int], str, OcrTextBlock]]:
    label_left, label_top, label_right, label_bottom = label["box"]
    label_height = _box_height(label["box"])
    label_center_x = (label_left + label_right) // 2
    label_center_y = (label_top + label_bottom) // 2
    candidates: list[tuple[tuple[int, int, int], str, OcrTextBlock]] = []

    for block in ocr_blocks:
        if block is label or _is_label(block["text"]):
            continue

        parsed_value = parser(block["text"])

        if not parsed_value:
            continue

        left, top, right, bottom = block["box"]
        center_x = (left + right) // 2
        center_y = (top + bottom) // 2
        vertical_overlap = min(label_bottom, bottom) - max(label_top, top)
        if precise_row and vertical_overlap <= 0 and abs(center_y - label_center_y) > label_height:
            continue
        same_row = vertical_overlap > 0 or abs(center_y - label_center_y) <= label_height * 2
        horizontal_gap = max(label_left - right, left - label_right, 0)
        vertical_gap = max(label_top - bottom, top - label_bottom, 0)
        horizontal_overlap = min(label_right, right) - max(label_left, left)

        if same_row and right <= label_left + label_height:
            score = (0, horizontal_gap, abs(center_y - label_center_y))
        elif same_row and left >= label_right - label_height:
            score = (1, horizontal_gap, abs(center_y - label_center_y))
        elif (
            horizontal_overlap > 0
            or abs(center_x - label_center_x) <= label_height * 12
        ) and vertical_gap <= label_height * 8:
            score = (2, vertical_gap, abs(center_x - label_center_x))
        else:
            continue

        candidates.append((score, parsed_value, block))

    return sorted(candidates, key=lambda candidate: candidate[0])


def _parse_uid(value: str) -> str | None:
    if re.search(r"[/.-]", value):
        return None

    normalized = re.sub(r"\s+", "", value.upper()).translate(
        _NUMERIC_OCR_CORRECTIONS
    )
    digits = re.sub(r"\D", "", normalized)
    return digits if 12 <= len(digits) <= 20 else None


def _parse_file_number(value: str) -> str | None:
    normalized = value.upper().translate(_NUMERIC_OCR_CORRECTIONS)
    normalized = re.sub(r"\s*([/.-])\s*", r"\1", normalized)
    match = re.search(
        r"(?<![\d/.-])(\d{2,4}([/.-])\d{4}\2(?:\d{1,2}\2)?\d{5,10})(?![\d/.-])",
        normalized,
    )
    return match.group(1) if match else None


def _parse_visual_date(value: str) -> str | None:
    normalized = value.upper().translate(_NUMERIC_OCR_CORRECTIONS)
    match = re.search(
        r"(?<!\d)(\d{2,4})\D+(\d{2})\D+(\d{2,4})(?!\d)", normalized
    )

    if not match:
        return None

    first, second, third = match.groups()

    if len(first) == 4 and len(third) == 2:
        year, month, day = int(first), int(second), int(third)
    elif len(first) == 2 and len(third) == 4:
        day, month, year = int(first), int(second), int(third)
    else:
        return None

    try:
        return date(year, month, day).isoformat()
    except ValueError:
        return None


def _parse_text_value(value: str) -> str | None:
    cleaned = re.sub(r"\s+", " ", value).strip(" /:-")
    latin_letters = re.findall(r"[A-Z]", cleaned.upper())

    if not cleaned or len(latin_letters) < 2:
        return None

    return cleaned


def _is_label(value: str) -> bool:
    return (
        bool(_ISSUE_DATE.search(value) or _OTHER_LABEL.search(value))
        or any(pattern.search(value) for pattern in _LABELS.values())
    )


def _box_height(box: tuple[int, int, int, int]) -> int:
    return max(box[3] - box[1], 1)
