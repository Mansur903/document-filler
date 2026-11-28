"""Reads the positional layout used by Russian marriage-certificate blanks."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
import re
from typing import cast

from passport_data_model import MarriageCertificateData, OcrTextBlock


MONTHS = {
    month: index
    for index, month in enumerate(
        ("января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа", "сентября", "октября", "ноября", "декабря"),
        start=1,
    )
}
NATIONALITY_LOOKALIKES = str.maketrans({
    "p": "р", "u": "у", "y": "у", "c": "с", "s": "с", "k": "к", "a": "а", "e": "е", "o": "о",
})
SERIES_LOOKALIKES = str.maketrans({"Φ": "Ф", "P": "Р", "F": "Ф", "B": "В", "A": "А", "H": "Н", "K": "К"})
LABEL_LOOKALIKES = str.maketrans("ABCEHKMOPTXYЁ", "АВСЕНКМОРТХУЕ")
WORD = r"[А-ЯЁа-яё]+(?:-[А-ЯЁа-яё]+)*"
SURNAME = re.compile(WORD)
PERSON_NAME = re.compile(rf"{WORD}(?:\s+{WORD})?")
COUNTRY = re.compile(rf"{WORD}(?:\s+{WORD})*")
NATIONALITY = re.compile(r"[А-Яа-яЁёA-Za-z]{4,}")
PLACE = re.compile(r"[А-ЯЁа-яё][А-ЯЁа-яё0-9\s.,\-–()№/]*")
DAY = re.compile(r"""["«»'“”„]?\s*(\d{1,2})\s*["«»'“”„]?""")
YEAR = re.compile(r"((?:19|20)\d{2})\s*[ГгРрRrPp]?\.?")
DATE_TEXT = re.compile(rf"(?<!\d)(\d{{1,2}})\s+({'|'.join(MONTHS)})\s+(\d{{4}})(?!\d)", re.IGNORECASE)
SERIES_NUMBER = re.compile(r"\b([IVX]{1,4})[-–]([А-ЯA-ZΦ]{2,4})\s*(?:№|N|NO)\s*(\d{4,10})\b", re.IGNORECASE)
REGISTRATION_LABEL = r"^МЕСТО\s+ГОСУДАРСТВЕННОЙ\s+РЕГИСТРАЦИИ"
ISSUE_PLACE_LABEL = r"^МЕСТО\s+ВЫДАЧИ\s+СВИДЕТЕЛЬСТВА"
SURNAME_LABEL = r"^\(?ФАМИЛИЯ\)?$"
NAME_LABEL = r"^\(?\s*ИМЯ[,\s]+ОТЧЕСТВО"
PLACE_LABEL = r"^\(?\s*МЕСТО\s+РОЖДЕНИЯ"
DayReader = Callable[[tuple[int, int, int, int]], int | None]


def parse_marriage_certificate_layout(
    blocks: list[OcrTextBlock], reread_day: DayReader | None = None
) -> MarriageCertificateData | None:
    """Parses each spouse's section and aligns ceremony data with the form's labels."""
    blocks = sorted(blocks, key=lambda block: (_mid_y(block), block["box"][0]))
    marriage_marker = _find(blocks, r"^ЗАКЛЮЧИЛИ\s+БРАК\b")
    if marriage_marker is None:
        return None
    before_marriage = [block for block in blocks if _mid_y(block) < _mid_y(marriage_marker)]
    sections = _spouse_sections(before_marriage)
    if sections is None:
        return None

    result: dict[str, str | None] = {key: None for key in MarriageCertificateData.__annotations__}
    for role, (section, surname_label) in enumerate(sections, start=1):
        fields = _spouse_fields(before_marriage, section, surname_label, marriage_marker["box"][0], reread_day)
        for field, value in fields.items():
            result[f"marriageCertificateSpouse{role}{field}"] = value

    registration = [block for block in blocks if _mid_y(block) > _mid_y(marriage_marker)]
    result["marriageCertificateMarriageDate"] = _one({
        value for block in _row(blocks, marriage_marker)
        if (value := _date_text(block["text"]))
    })
    record_marker = _find(registration, r"^СОСТАВЛЕНА\s+ЗАПИСЬ\s+АКТА\b")
    record_date = _find(registration, r"^О\s+ЧЕМ$")
    if record_marker:
        result["marriageCertificateRecordNumber"] = _record_number(registration, record_marker)
    if record_date:
        result["marriageCertificateRecordDate"] = _split_date(_row(registration, record_date))

    after_marker = _find(registration, r"^ПОСЛЕ\s+ЗАКЛЮЧЕНИЯ\s+БРАКА")
    office_marker = _find(registration, REGISTRATION_LABEL)
    issue_place = _find(registration, ISSUE_PLACE_LABEL)
    surname_start = after_marker or record_marker or marriage_marker
    surname_section = [
        block for block in registration
        if _mid_y(block) > _mid_y(surname_start)
        and (office_marker is None or _mid_y(block) < _mid_y(office_marker))
    ]
    for role, pattern in ((1, r"^МУЖУ\b"), (2, r"^ЖЕНЕ\b")):
        result[f"marriageCertificateSpouse{role}SurnameAfter"] = _surname_after(surname_section, pattern)

    if office_marker and issue_place:
        result["marriageCertificateRegistryOffice"] = _registry_office(registration, office_marker, issue_place)
    issue_section = [
        block for block in registration if issue_place is None or _mid_y(block) > _mid_y(issue_place)
    ]
    issue_date = _find(issue_section, r"^(?:Д?АТА\s+)?ВЫДА[ЧН]И\b")
    if issue_date:
        date_row = _row(issue_section, issue_date)
        result["marriageCertificateIssueDate"] = _split_date(date_row)

    for block in reversed(registration):
        if match := SERIES_NUMBER.search(block["text"]):
            suffix = match.group(2).upper().translate(SERIES_LOOKALIKES)
            result["marriageCertificateSeries"] = f"{match.group(1).upper()}-{suffix}"
            result["marriageCertificateNumber"] = match.group(3)
            break
    return cast(MarriageCertificateData, result)


def _spouse_sections(
    blocks: list[OcrTextBlock],
) -> list[tuple[list[OcrTextBlock], OcrTextBlock | None]] | None:
    surname_labels = [block for block in blocks if re.search(SURNAME_LABEL, _label(block))]
    if len(surname_labels) == 2:
        first, second = surname_labels
        return [
            ([block for block in blocks if _mid_y(first) < _mid_y(block) < _mid_y(second)], first),
            ([block for block in blocks if _mid_y(block) > _mid_y(second)], second),
        ]

    name_labels = [block for block in blocks if re.search(NAME_LABEL, _label(block))]
    if len(name_labels) != 2:
        return None
    first_name, second_name = name_labels
    first_place = _find(
        [block for block in blocks if _mid_y(first_name) < _mid_y(block) < _mid_y(second_name)],
        PLACE_LABEL,
    )
    boundary = _mid_y(first_place) if first_place else (_mid_y(first_name) + _mid_y(second_name)) / 2
    first_section = [block for block in blocks if _mid_y(block) <= boundary]
    second_section = [block for block in blocks if _mid_y(block) > boundary]
    return [
        (section, _find([block for block in section if _mid_y(block) < _mid_y(name)], SURNAME_LABEL))
        for section, name in zip((first_section, second_section), name_labels)
    ]


def _spouse_fields(
    blocks: list[OcrTextBlock],
    section: list[OcrTextBlock],
    surname_label: OcrTextBlock | None,
    left_margin: int,
    reread_day: DayReader | None,
) -> dict[str, str | None]:
    surname = _value_above(blocks, surname_label, SURNAME)
    name_label = _find(section, NAME_LABEL)
    name = _value_above(section, name_label, PERSON_NAME)
    name_parts = name.title().split() if name else []
    nationality_label = _find(section, r"^\(?\s*НАЦ")
    nationality = _value_above(section, nationality_label, NATIONALITY)
    if nationality:
        nationality = nationality.lower().translate(NATIONALITY_LOOKALIKES)
        if not SURNAME.fullmatch(nationality):
            nationality = None

    return {
        "SurnameBefore": surname.title() if surname else None,
        "GivenNameBefore": name_parts[0] if name_parts else None,
        "PatronymicBefore": name_parts[1] if len(name_parts) == 2 else None,
        "Citizenship": _value_above(section, _find(section, r"^\(?\s*ГРАЖДАНСТВО\b"), COUNTRY),
        "DateOfBirth": _birth_date(section, left_margin, reread_day),
        "Nationality": nationality,
        "PlaceOfBirth": _value_above(section, _find(section, PLACE_LABEL), PLACE),
    }


def _mid_y(block: OcrTextBlock) -> float:
    return (block["box"][1] + block["box"][3]) / 2


def _height(block: OcrTextBlock) -> int:
    return block["box"][3] - block["box"][1]


def _label(block: OcrTextBlock) -> str:
    return block["text"].strip().upper().translate(LABEL_LOOKALIKES)


def _find(blocks: list[OcrTextBlock], pattern: str) -> OcrTextBlock | None:
    return next((block for block in blocks if re.search(pattern, _label(block))), None)


def _row(blocks: list[OcrTextBlock], anchor: OcrTextBlock) -> list[OcrTextBlock]:
    return [
        block for block in blocks
        if min(block["box"][3], anchor["box"][3]) - max(block["box"][1], anchor["box"][1])
        >= min(_height(block), _height(anchor)) * 0.5 > 0
    ]


def _one(values: set[str]) -> str | None:
    return next(iter(values)) if len(values) == 1 else None


def _value_above(
    blocks: list[OcrTextBlock], label: OcrTextBlock | None, pattern: re.Pattern[str]
) -> str | None:
    if label is None:
        return None
    left, _, right, _ = label["box"]
    candidates = [
        block for block in blocks
        if 0 < _mid_y(label) - _mid_y(block) <= 1.75 * max(_height(label), _height(block))
        and block["box"][0] < right and block["box"][2] > left
        and pattern.fullmatch(block["text"].strip())
    ]
    if not candidates:
        return None
    nearest = max(candidates, key=_mid_y)
    return _one({block["text"].strip() for block in _row(candidates, nearest)})


def _date_text(value: str) -> str | None:
    if match := DATE_TEXT.search(value):
        return _calendar_date(int(match[3]), MONTHS[match[2].lower()], int(match[1]))
    return None


def _calendar_date(year: int, month: int, day: int) -> str | None:
    try:
        return date(year, month, day).isoformat()
    except ValueError:
        return None


def _split_date(
    blocks: list[OcrTextBlock], left_margin: int | None = None, reread_day: DayReader | None = None
) -> str | None:
    complete_dates = {value for block in blocks if (value := _date_text(block["text"]))}
    if complete_dates:
        return _one(complete_dates)

    years = {int(match[1]) for block in blocks if (match := YEAR.fullmatch(block["text"].strip()))}
    months = [block for block in blocks if block["text"].strip().lower() in MONTHS]
    if len(years) != 1 or len(months) != 1:
        return None
    month = months[0]
    # Tiny OCR boxes in the birth-date row can be misread quotation marks.
    days = {
        int(match[1]) for block in blocks
        if (left_margin is None or _height(block) >= _height(month) * 0.6)
        and (match := DAY.fullmatch(block["text"].strip()))
    }
    if not days and left_margin is not None and reread_day:
        left, top, _, bottom = month["box"]
        # The printed day slot is the first part of the space before the month.
        right = left_margin + round((left - left_margin) * 2 / 3)
        if right > left_margin:
            day = reread_day((left_margin, top - round(_height(month) / 4), right, bottom))
            if day is not None:
                days.add(day)
    if len(days) != 1:
        return None
    return _calendar_date(years.pop(), MONTHS[month["text"].strip().lower()], days.pop())


def _birth_date(section: list[OcrTextBlock], left_margin: int, reread_day: DayReader | None) -> str | None:
    label = _find(section, r"^\(?\s*ДАТА\s+РОЖДЕНИЯ")
    if label is None:
        return None
    left, _, right, _ = label["box"]
    anchors = [
        block for block in section
        if 0 < _mid_y(label) - _mid_y(block) <= 1.5 * max(_height(label), _height(block))
        and block["box"][0] < right and block["box"][2] > left
        and (block["text"].strip().lower() in MONTHS or _date_text(block["text"]))
    ]
    if len(anchors) != 1:
        return None
    return _split_date(_row(section, anchors[0]), left_margin, reread_day)


def _record_number(blocks: list[OcrTextBlock], marker: OcrTextBlock) -> str | None:
    candidates = {
        block["text"].strip()
        for block in _row(blocks, marker)
        if block["box"][0] >= marker["box"][2] and re.fullmatch(r"\d{1,25}", block["text"].strip())
    }
    if match := re.search(r"№\s*(\d{1,25})$", marker["text"]):
        candidates.add(match[1])
    return _one(candidates)


def _surname_after(blocks: list[OcrTextBlock], pattern: str) -> str | None:
    markers = [block for block in blocks if re.search(pattern, _label(block))]
    if len(markers) != 1:
        return None
    marker = markers[0]
    candidates = {
        block["text"].strip().title() for block in _row(blocks, marker)
        if block["box"][0] >= marker["box"][2] and SURNAME.fullmatch(block["text"].strip())
    }
    if (inline := marker["text"].strip().split(maxsplit=1)[1:]) and SURNAME.fullmatch(inline[0].strip()):
        candidates.add(inline[0].strip().title())
    return _one(candidates)


def _registry_office(
    blocks: list[OcrTextBlock], marker: OcrTextBlock, end: OcrTextBlock
) -> str | None:
    same_row = [
        block for block in _row(blocks, marker)
        if block["box"][0] >= marker["box"][2] and _office_line(block["text"])
    ]
    label = re.match(REGISTRATION_LABEL, _label(marker))
    inline = _office_line(marker["text"].strip()[label.end():]) if label else None
    if len(same_row) + bool(inline) != 1:
        return None
    head = same_row[0] if same_row else marker
    first = inline or _office_line(head["text"])
    continuation = [
        value for block in blocks
        if _mid_y(head) < _mid_y(block) < end["box"][1]
        and block["box"][2] > head["box"][0] and block["box"][0] < head["box"][2]
        and (value := _office_line(block["text"]))
    ]
    return " ".join([first, *continuation]) if first else None


def _office_line(text: str) -> str | None:
    text = re.sub(r"^\s*[:–-]?\s*(?:\d{6,10}[,\s]+)?", "", text).strip()
    if text.startswith("(") or re.search(r"ГОСУДАРСТВЕННАЯ\s+РЕГИСТРАЦИЯ", text, re.IGNORECASE):
        return None
    return text if re.search(r"[А-Яа-яЁё]", text) else None
