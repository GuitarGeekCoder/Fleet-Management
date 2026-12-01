import io
import re
from math import isfinite
from pathlib import Path
from typing import Any, Dict, List

import pytesseract
from PIL import Image, ImageEnhance, ImageOps, UnidentifiedImageError


def _run_tesseract(image: Image.Image) -> str:
    """Normalizes image orientation/contrast and extracts numeric text via Tesseract."""
    normalized = ImageOps.exif_transpose(image)
    grayscale = ImageOps.grayscale(normalized)
    enhanced = ImageEnhance.Contrast(grayscale).enhance(2)

    text = pytesseract.image_to_string(
        enhanced,
        config="--psm 6 ",
        timeout=10,
    )
    return text.strip()


def extract_text(image_path: str) -> str:
    """
    Extract text from an odometer or fuel pump photo.

    Use only with a trusted server-side image path.
    """
    path = Path(image_path)

    if not path.is_file():
        raise ValueError("Image file not found")

    try:
        with Image.open(path) as image:
            return _run_tesseract(image)
    except (
        UnidentifiedImageError,
        Image.DecompressionBombError,
        OSError,
        pytesseract.TesseractError,
        pytesseract.TesseractNotFoundError,
        RuntimeError,
    ) as exc:
        raise ValueError("Invalid, unreadable, or OCR-failed image") from exc


def extract_text_from_bytes(image_bytes: bytes) -> str:
    """Extract numeric text from in-memory image bytes using local Tesseract OCR."""
    if not image_bytes:
        raise ValueError("Empty image bytes")

    try:
        with Image.open(io.BytesIO(image_bytes)) as image:
            return _run_tesseract(image)
    except (
        UnidentifiedImageError,
        Image.DecompressionBombError,
        OSError,
        pytesseract.TesseractError,
        pytesseract.TesseractNotFoundError,
        RuntimeError,
    ) as exc:
        raise ValueError("Invalid, unreadable, or OCR-failed image") from exc


def extract_numeric_candidates(text: str) -> List[float]:
    """
    Find numeric readings in OCR text.

    Example:
        '45600' -> [45600.0]
        '25.50' -> [25.5]
        '45,600' -> [45600.0]
    """
    numbers = re.findall(
        r"(?<!\d)\d+(?:[.,]\d+)*(?!\d)",
        text,
    )

    results = []

    for number in numbers:
        if "," in number and "." in number:
            # Example: 1,234.50
            normalized = number.replace(",", "")
        elif "," in number:
            parts = number.split(",")

            if len(parts) == 2 and len(parts[1]) == 3:
                # Example: 45,600
                normalized = number.replace(",", "")
            else:
                # Example: 25,50
                normalized = number.replace(",", ".")
        else:
            normalized = number

        try:
            results.append(float(normalized))
        except ValueError:
            continue

    return results


def _has_confused_numeric_token(text: str) -> bool:
    return bool(
        re.search(
            r"(?=[A-Z0-9.,]*\d)[A-Z0-9.,]*[OIB][A-Z0-9.,]*",
            text.upper(),
        )
    )


def extract_field_candidates(
    text: str,
    field_label: str,
) -> List[float]:
    label = field_label.lower()
    text = text.upper()

    if _has_confused_numeric_token(text):
        return []

    number = r"(\d+(?:[.,]\d+)*)"

    if "odometer" in label:
        patterns = [
            rf"\b(?:ODOMETER|ODO)\b[ \t:=-]*{number}",
            rf"{number}[ \t]*KM\b",
        ]

    elif "fuel" in label:
        patterns = [
            rf"\b(?:VOLUME|QTY|QUANTITY|LITRES?|LITERS?)\b[ \t:=-]*{number}",
            rf"{number}[ \t]*(?:LITRES?|LITERS?|LTRS?|LTR|L)\b",
        ]

    else:
        return extract_numeric_candidates(text)

    candidates = []

    for pattern in patterns:
        matches = re.findall(pattern, text)

        for match in matches:
            candidates.extend(
                extract_numeric_candidates(match)
            )

    # Repeated labels and units can refer to the same single reading.
    return list(dict.fromkeys(candidates))


def verify_reading(
    ocr_text: str,
    manual_value: float,
    tolerance: float = 0.01,
) -> bool:
    if not isfinite(manual_value) or manual_value <= 0:
        return False

    if not isfinite(tolerance) or tolerance < 0:
        return False

    if _has_confused_numeric_token(ocr_text):
        return False

    candidates = extract_numeric_candidates(ocr_text)

    # Reject missing or ambiguous readings.
    if len(candidates) != 1:
        return False

    return abs(candidates[0] - manual_value) <= tolerance


def verify_image_reading(
    image_bytes: bytes,
    manual_value: float,
    tolerance: float = 0.01,
    field_label: str = "Reading",
) -> Dict[str, Any]:
    """
    Runs Tesseract OCR on image bytes and compares the extracted reading against
    the operator's manual input. Never raises for unreadable/mismatched photos;
    instead returns a structured status ('MATCH', 'MISMATCH', 'UNREADABLE').
    """
    if not isfinite(manual_value) or manual_value <= 0:
        return {
            "status": "UNREADABLE",
            "matched": False,
            "extracted_text": None,
            "extracted_value": None,
            "candidates": [],
            "reason": f"Invalid manual {field_label.lower()} value",
        }

    try:
        ocr_text = extract_text_from_bytes(image_bytes)
    except ValueError:
        return {
            "status": "UNREADABLE",
            "matched": False,
            "extracted_text": None,
            "extracted_value": None,
            "candidates": [],
            "reason": f"{field_label} image could not be read by OCR",
        }

    candidates = extract_field_candidates(ocr_text, field_label)

    if len(candidates) == 0:
        return {
            "status": "UNREADABLE",
            "matched": False,
            "extracted_text": ocr_text,
            "extracted_value": None,
            "candidates": [],
            "reason": f"No numeric {field_label.lower()} detected in image",
        }

    if len(candidates) > 1:
        return {
            "status": "UNREADABLE",
            "matched": False,
            "extracted_text": ocr_text,
            "extracted_value": None,
            "candidates": candidates,
            "reason": f"Ambiguous {field_label.lower()} readings detected in image ({candidates})",
        }

    detected_value = candidates[0]
    if abs(detected_value - manual_value) <= tolerance:
        return {
            "status": "MATCH",
            "matched": True,
            "extracted_text": ocr_text,
            "extracted_value": detected_value,
            "candidates": candidates,
            "reason": None,
        }

    return {
        "status": "MISMATCH",
        "matched": False,
        "extracted_text": ocr_text,
        "extracted_value": detected_value,
        "candidates": candidates,
        "reason": f"{field_label} mismatch: OCR detected {detected_value}, entered {manual_value}",
    }

def normalize_vehicle_number(value: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", value.upper())


def verify_vehicle_plate(
    image_bytes: bytes,
    vehicle_number: str,
) -> dict:

    try:
        text = extract_text_from_bytes(image_bytes)
    except ValueError:
        return {
            "status": "UNREADABLE",
            "matched": False,
            "reason": "Unable to read vehicle number plate",
        }

    strict_pattern = (
        r"\b(?:"
        r"[A-Z]{2}[-\s]*\d{1,2}[-\s]*[A-Z]{1,3}[-\s]*\d{1,4}"
        r"|"
        r"\d{2}[-\s]*BH[-\s]*\d{4}[-\s]*[A-Z]{1,2}"
        r")\b"
    )
    possible_pattern = (
        r"\b(?:"
        r"[A-Z]{2}[-\s]*[0-9OIB]{1,2}[-\s]*[A-Z]{1,3}[-\s]*[0-9OIB]{1,4}"
        r"|"
        r"[0-9OIB]{2}[-\s]*BH[-\s]*[0-9OIB]{4}[-\s]*[A-Z]{1,2}"
        r")\b"
    )
    candidates = {
        normalize_vehicle_number(value)
        for value in re.findall(strict_pattern, text.upper())
    }
    possible_candidates = {
        normalize_vehicle_number(value)
        for value in re.findall(possible_pattern, text.upper())
    }

    if (
        len(candidates) != 1
        or len(possible_candidates) != 1
        or candidates != possible_candidates
    ):
        return {
            "status": "UNREADABLE",
            "matched": False,
            "reason": "Missing or ambiguous vehicle number",
        }

    detected = next(iter(candidates))
    expected = normalize_vehicle_number(vehicle_number)
    matched = detected == expected

    return {
        "status": "MATCH" if matched else "MISMATCH",
        "matched": matched,
        "extracted_value": detected,
        "reason": None if matched else (
            f"Vehicle number mismatch: detected {detected}, "
            f"expected {expected}"
        ),
    }