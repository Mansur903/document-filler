"""Compares local OCR fixtures with manually checked answers kept outside Git."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import sys
from typing import Any


ROOT = Path(__file__).resolve().parent.parent / "ocr-fixtures-local"
WORKER = Path(__file__).with_name("recognize_passport.py")
DOCUMENT_TYPES = {
    "russian-foreign-passport": "passport",
    "russian-internal-passport": "russianInternalPassport",
    "russian-birth-certificate": "russianBirthCertificate",
    "russian-marriage-certificate": "russianMarriageCertificate",
    "uae-residence-permit": "uaeResidencePermit",
}
SUPPORTED_SUFFIXES = {".jpg", ".jpeg", ".png", ".pdf"}


def _comparable(field: str, value: str | None) -> str | None:
    if value is None:
        return None
    if any(marker in field.lower() for marker in ("date", "validuntil", "number", "id", "code", "series")):
        return value
    return "".join(char for char in value.casefold() if char.isalnum())


def _check_case(case: tuple[str, dict[str, str | None]]) -> tuple[str, int, int, list[str]]:
    name, expected = case
    path = (ROOT / name).resolve()
    parts = Path(name).parts
    if len(parts) < 2 or not path.is_relative_to(ROOT.resolve()) or parts[0] not in DOCUMENT_TYPES:
        return name, 0, len(expected), ["invalid fixture path"]
    try:
        result = subprocess.run(
            [sys.executable, str(WORKER), DOCUMENT_TYPES[parts[0]], str(path)],
            capture_output=True, encoding="utf-8", errors="replace", timeout=600,
        )
    except subprocess.TimeoutExpired:
        return name, 0, len(expected), ["OCR worker timed out"]
    if result.returncode:
        return name, 0, len(expected), ["OCR worker failed"]
    line = next((line for line in result.stdout.splitlines() if line.startswith("OCR_RESULT:")), "")
    if not line:
        return name, 0, len(expected), ["OCR worker returned no data"]
    actual = json.loads(line.removeprefix("OCR_RESULT:"))
    differences = [
        field for field, value in expected.items()
        if field not in actual or _comparable(field, actual[field]) != _comparable(field, value)
    ]
    return name, len(expected) - len(differences), len(expected), differences


def main() -> int:
    manifest = ROOT / "expected.json"
    if not manifest.is_file():
        print(f"Missing local reference manifest: {manifest}", file=sys.stderr)
        return 2
    cases: dict[str, dict[str, Any]] = json.loads(manifest.read_text(encoding="utf-8"))
    if len(sys.argv) > 1:
        cases = {name: expected for name, expected in cases.items() if name.endswith(sys.argv[1])}
    else:
        discovered = {
            path.relative_to(ROOT).as_posix()
            for folder in DOCUMENT_TYPES
            for path in (ROOT / folder).glob("*")
            if path.is_file() and path.suffix.lower() in SUPPORTED_SUFFIXES
        }
        if uncovered := discovered - cases.keys():
            print("Missing reference entries: " + ", ".join(sorted(uncovered)), file=sys.stderr)
            return 2
    if not cases:
        print("No local fixtures selected.", file=sys.stderr)
        return 2

    failed = 0
    with ThreadPoolExecutor(max_workers=2) as executor:
        for name, matched, total, differences in executor.map(_check_case, cases.items()):
            print(f"{name}: {matched}/{total}", flush=True)
            if differences:
                print(f"  Check: {', '.join(differences)}", flush=True)
                failed += 1
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
