"""Reads the positional layout used by Russian birth-certificate blanks."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
import re
from typing import cast

from passport_data_model import BirthCertificateData, OcrTextBlock


MONTHS = {
    month: index for index, month in enumerate(
        ("января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа", "сентября", "октября", "ноября", "декабря"),
        start=1,
    )
}
VISUAL_DATE = re.compile(r"(?<!\d)(\d{1,2})[./-](\d{1,2})[./-](\d{4})(?!\d)")
WRITTEN_DATE = re.compile(rf"(?<!\d)(\d{{1,2}})\s+({'|'.join(MONTHS)})\s+(\d{{4}})(?!\d)", re.IGNORECASE)
PERSON_NAME = re.compile(r"[А-ЯЁ][а-яё-]+(?:\s+[А-ЯЁ][а-яё-]+){1,2}", re.IGNORECASE)
SURNAME = re.compile(r"[А-ЯЁ][а-яё-]+", re.IGNORECASE)
OCR_WORD = re.compile(r"[А-ЯЁа-яёA-Za-z]+(?:-[А-ЯЁа-яёA-Za-z]+)*")
COUNTRY_NAME = re.compile(r"[А-ЯЁа-яё]+(?:[ -][А-ЯЁа-яё]+)*")
SERIES_NUMBER = re.compile(r"\b([IVX]{1,4})[-–.]([А-ЯA-Z]{2,4})\s*(?:№|N|NO|NО)\s*(\d{4,10})\b", re.IGNORECASE)
COMPACT_SERIES_NUMBER = re.compile(r"\b([IVX]{1,4})([А-ЯA-Z]{2})\s+(?:№|N|NO|NО)\s*(\d{6})\b", re.IGNORECASE)
LOOKALIKES = str.maketrans({"A": "А", "B": "В", "C": "С", "E": "Е", "H": "Н", "K": "К", "M": "М", "O": "О", "P": "Р", "T": "Т", "X": "Х", "Y": "У"})


def parse_birth_certificate_layout(
    blocks: list[OcrTextBlock],
    reread_word: Callable[[OcrTextBlock], str | None] | None = None,
    reread_registry_line: Callable[[OcrTextBlock], str | None] | None = None,
) -> BirthCertificateData | None:
    """Parses values placed above their small printed labels on a certificate blank."""
    if not _find(blocks, r"РОДИЛ") or not _find(blocks, r"МЕСТО\s+ГОСУДАРСТВЕННОЙ\s+РЕГИСТРАЦИИ"):
        return None

    title = _find(blocks, r"О\s+РОЖДЕНИИ")
    birth_marker = _find(blocks, r"РОДИЛ")
    place_marker = _find(blocks, r"МЕСТО\s+РОЖДЕНИЯ")
    record_marker = _find(blocks, r"СОСТАВЛЕНА\s+ЗАПИСЬ\s+АКТА")
    father_marker = _find(blocks, r"^ОТЕЦ$")
    mother_marker = _find(blocks, r"^МАТЬ$")
    registration_marker = _find(blocks, r"МЕСТО\s+ГОСУДАРСТВЕННОЙ\s+РЕГИСТРАЦИИ")
    issue_marker = _find(blocks, r"^(?:ДАТА\s+)?ВЫДАЧИ\b")
    issue_place = _find(blocks, r"^МЕСТО\s+ВЫДАЧИ")
    if not all((title, birth_marker, place_marker, record_marker, father_marker, mother_marker, registration_marker, issue_marker)):
        return None

    minimum_height = max(8, (title["box"][3] - title["box"][1]) * 0.45)
    birth_date = _visual_date(_near(blocks, _mid_y(birth_marker), 45))
    birth_date_block = next((block for block in _near(blocks, _mid_y(birth_marker), 45) if _visual_date([block])), None)
    child_end = _mid_y(birth_date_block) - 8 if birth_date_block else _mid_y(birth_marker)
    child_name = _person_name(blocks, _mid_y(title), child_end, minimum_height)

    record_row_y = _mid_y(record_marker) - 35
    issue_row_y = _mid_y(issue_marker) - 12
    place_values = [
        block["text"].strip()
        for block in sorted(blocks, key=_mid_y)
        if _mid_y(place_marker) - 15 <= _mid_y(block) < record_row_y - 15
        and block["box"][0] > place_marker["box"][2] + 20
        and block is not place_marker
    ]
    registration_values = [
        _registry_line(block, reread_registry_line)
        for block in sorted(blocks, key=_mid_y)
        if _mid_y(registration_marker) - 30 <= _mid_y(block)
        < (issue_place["box"][1] if issue_place else _mid_y(issue_marker) - 20)
        and block is not registration_marker
        and not re.search(
            r"^\(|^НАЦ|ВЫДАЧИ|ВНОС|НАИМЕНОВАНИЕ|^ГОСУДАРСТВЕННАЯ\s*РЕГ[ИН]СТРАЦ",
            block["text"].strip().upper(),
        )
        and len(block["text"].strip()) > 12
    ]
    record_number = _number_next_to_record(blocks, record_marker)
    series, number = _series_number(blocks)

    values: dict[str, str | None] = {key: None for key in BirthCertificateData.__annotations__}
    for part, value in zip(("Surname", "GivenName", "Patronymic"), child_name):
        values[f"birthCertificateChild{part}"] = value
    for role, marker, end in (
        ("Father", father_marker, mother_marker),
        ("Mother", mother_marker, registration_marker),
    ):
        for key, value in _parent_fields(blocks, marker, end, reread_word).items():
            values[f"birthCertificate{role}{key}"] = value
    values.update({
        "birthCertificateChildDateOfBirth": birth_date,
        "birthCertificateChildPlaceOfBirth": ", ".join(value.rstrip(", ") for value in place_values) or None,
        "birthCertificateRegistrationDate": _split_date(_near(blocks, record_row_y, 35)),
        "birthCertificateRecordNumber": record_number,
        "birthCertificateRegistryOffice": " ".join(registration_values) or None,
        "birthCertificateIssueDate": _split_date(_near(blocks, issue_row_y, 40)),
        "birthCertificateSeries": series,
        "birthCertificateNumber": number,
    })
    return cast(BirthCertificateData, values)


def _find(blocks: list[OcrTextBlock], pattern: str) -> OcrTextBlock | None:
    matcher = re.compile(pattern, re.IGNORECASE)
    return next((block for block in blocks if matcher.search(block["text"].replace("ё", "е").upper())), None)


def _mid_y(block: OcrTextBlock) -> float:
    return (block["box"][1] + block["box"][3]) / 2


def _height(block: OcrTextBlock) -> int:
    return block["box"][3] - block["box"][1]


def registry_district_line(value: str, original: str) -> str | None:
    """Restores spacing in a reread district and city line without guessing the city."""
    match = re.fullmatch(r"([А-ЯЁа-яё-]+?)\s*ра[йи]ону\s*г\.?\s*([А-ЯЁа-яё-]+)", value.strip(), re.IGNORECASE)
    if not match or not original.casefold().startswith(match[1].casefold()):
        return None
    return f"{match[1]} району г. {match[2]}"


def _registry_line(
    block: OcrTextBlock, reread: Callable[[OcrTextBlock], str | None] | None,
) -> str:
    value = re.sub(r"^\d{6,10}[,\s]+", "", block["text"].strip())
    if reread and re.search(r"[А-ЯЁа-яё]{4,}ра[йи]ону[А-ЯЁа-яё]{3,}", value, re.IGNORECASE):
        value = reread(block) or value
    return re.sub(r"\bПосольств[ао]\s+Россн[ии]", "Посольства России", value, flags=re.IGNORECASE)


def _near(blocks: list[OcrTextBlock], y: float, distance: float) -> list[OcrTextBlock]:
    return [block for block in blocks if abs(_mid_y(block) - y) <= distance]


def _person_name(blocks: list[OcrTextBlock], top: float, bottom: float, minimum_height: float) -> tuple[str | None, str | None, str | None]:
    candidates = sorted(
        (block for block in blocks if top <= _mid_y(block) < bottom and block["box"][3] - block["box"][1] >= minimum_height),
        key=_mid_y,
    )
    surname_blocks = [
        block for block in candidates
        if SURNAME.fullmatch(block["text"].strip())
        and block["text"].strip().upper() not in {"ОТЕЦ", "МАТЬ"}
    ]
    given_blocks = [block for block in candidates if PERSON_NAME.fullmatch(block["text"].strip()) and len(block["text"].split()) == 2]
    for given in given_blocks:
        surname = next((block for block in reversed(surname_blocks) if 0 < _mid_y(given) - _mid_y(block) < 65), None)
        if surname:
            given_name, patronymic = given["text"].split()
            return surname["text"].strip().capitalize(), given_name, patronymic
    return None, None, None


def _visual_date(blocks: list[OcrTextBlock]) -> str | None:
    for block in blocks:
        if match := VISUAL_DATE.search(block["text"]):
            month = int(match[2])
        elif match := WRITTEN_DATE.search(block["text"]):
            month = MONTHS[match[2].casefold()]
        else:
            continue
        try:
            return date(int(match[3]), month, int(match[1])).isoformat()
        except ValueError:
            return None
    return None


def _split_date(blocks: list[OcrTextBlock]) -> str | None:
    years = {
        int(match.group(1))
        for block in blocks
        if (match := re.fullmatch(r"((?:19|20)\d{2})\s*[гrрp]?\s*\.?", block["text"].strip(), re.IGNORECASE))
    }
    month_blocks = [block for block in blocks if block["text"].strip().casefold() in MONTHS]
    min_day_height = max((_height(block) * 0.65 for block in month_blocks), default=0)
    days = {
        int(block["text"]) for block in blocks
        if _height(block) >= min_day_height and re.fullmatch(r"\d{1,2}", block["text"].strip())
    }
    days.update(
        int(match.group(1))
        for block in blocks
        if (match := re.search(r"ВЫДАЧИ\s*[«\"']?\s*(\d{1,2})", block["text"], re.IGNORECASE))
    )
    months = {index for block in blocks for month, index in MONTHS.items() if month in block["text"].lower()}
    if len(years) != 1 or len(days) != 1 or len(months) != 1:
        return None
    try:
        return date(next(iter(years)), next(iter(months)), next(iter(days))).isoformat()
    except ValueError:
        return None


def _parent_fields(
    blocks: list[OcrTextBlock],
    marker: OcrTextBlock,
    end: OcrTextBlock,
    reread_word: Callable[[OcrTextBlock], str | None] | None,
) -> dict[str, str | None]:
    marker_y = _mid_y(marker)
    row_height = _height(marker)
    section = [block for block in blocks if marker_y < _mid_y(block) < _mid_y(end)]

    citizenship = _unique_block([
        block for block in section if re.match(r"^граждан(?:ин|ка)\s+", block["text"], re.IGNORECASE)
    ]) or _value_above_label(section, r"^\(?\s*ГРАЖДАНСТВО\b", COUNTRY_NAME)
    nationality = _value_above_label(section, r"^\(?\s*НАЦ", OCR_WORD)

    surname = _unique_block([
        block for block in blocks
        if abs(_mid_y(block) - marker_y) <= row_height * 0.65
        and block["box"][0] >= marker["box"][2]
        and _height(block) >= row_height * 0.6
        and OCR_WORD.fullmatch(block["text"].strip())
        and block["text"].strip().casefold() != "фамилия"
    ])
    name_bottom = marker_y + row_height * 2.3
    if citizenship:
        name_bottom = min(name_bottom, _mid_y(citizenship))
    names = {
        tuple(text.split())
        for block in section
        if marker_y + row_height * 0.65 < _mid_y(block) < name_bottom
        and block["box"][0] >= marker["box"][2]
        and _height(block) >= row_height * 0.5
        and (text := block["text"].strip())
        and PERSON_NAME.fullmatch(text)
        and len(text.split()) == 2
        and not text.casefold().startswith(("имя ", "граждан"))
    }
    given_name, patronymic = next(iter(names)) if len(names) == 1 else (None, None)
    surname_value = _read_cyrillic_word(surname, reread_word)
    nationality_value = _read_cyrillic_word(nationality, reread_word)
    return {
        "Surname": surname_value.capitalize() if surname_value else None,
        "GivenName": given_name,
        "Patronymic": patronymic,
        "DateOfBirth": _parent_birth_date(section),
        "Citizenship": _citizenship(citizenship),
        "Nationality": nationality_value.lower() if nationality_value else None,
    }


def _unique_block(blocks: list[OcrTextBlock]) -> OcrTextBlock | None:
    return blocks[0] if len(blocks) == 1 else None


def _value_above_label(
    section: list[OcrTextBlock], pattern: str, value_pattern: re.Pattern[str]
) -> OcrTextBlock | None:
    label = _find(section, pattern)
    if label is None:
        return None
    left, _, right, _ = label["box"]
    return _unique_block([
        block for block in section
        if 0 < _mid_y(label) - _mid_y(block) <= _height(label) * 1.6
        and block["box"][0] < right and block["box"][2] > left
        and value_pattern.fullmatch(block["text"].strip())
    ])


def _read_cyrillic_word(
    block: OcrTextBlock | None,
    reread_word: Callable[[OcrTextBlock], str | None] | None,
) -> str | None:
    if block is None:
        return None
    text = block["text"].strip()
    if SURNAME.fullmatch(text):
        return text
    return reread_word(block) if reread_word else None


def _parent_birth_date(section: list[OcrTextBlock]) -> str | None:
    dates = set()
    for block in section:
        parsed = _visual_date([block])
        if block["text"].strip().casefold() in MONTHS:
            row = _near(section, _mid_y(block), max(5, _height(block) / 2))
            parsed = _split_date(row)
        if parsed:
            dates.add(parsed)
    return next(iter(dates)) if len(dates) == 1 else None


def _citizenship(block: OcrTextBlock | None) -> str | None:
    if not block:
        return None
    value = re.sub(r"^граждан(?:ин|ка)\s+", "", block["text"], flags=re.IGNORECASE).strip()
    if value.lower() == "россии":
        return "Россия"
    if re.fullmatch(r"российск\w+\s+федерац\w+", value.lower()):
        return "Российская Федерация"
    return value or None


def _number_next_to_record(blocks: list[OcrTextBlock], marker: OcrTextBlock) -> str | None:
    numbers = [
        block["text"].strip()
        for block in _near(blocks, _mid_y(marker), 30)
        if block["box"][0] >= marker["box"][2] and re.fullmatch(r"\d{1,25}", block["text"].strip())
    ]
    return numbers[0] if len(numbers) == 1 else None


def _series_number(blocks: list[OcrTextBlock]) -> tuple[str | None, str | None]:
    for block in sorted(blocks, key=_mid_y, reverse=True):
        match = SERIES_NUMBER.search(block["text"]) or COMPACT_SERIES_NUMBER.search(block["text"])
        if match:
            return f"{match[1].upper()}-{match[2].upper().translate(LOOKALIKES)}", match[3]
    return None, None
