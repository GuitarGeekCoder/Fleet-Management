import json
import math
import re
from typing import Any, Mapping

from google import genai
from google.genai import errors, types
import httpx2

from app.core.config import settings

MODEL_PROMPT = (
    "Read these labeled fuel-entry photos. Extract only: the vehicle registration "
    "plate; the dashboard's cumulative lifetime odometer (never trip/service counters); "
    "pump total amount and dispensed volume; receipt total amount and dispensed volume. "
    "Use the pump's total, not unit price. Copy values; do not calculate or guess. "
    "Return numeric readings as unquoted JSON numbers without units or separators; "
    "use null if unclear. Return only compact JSON with keys "
    "plate, odometer, pump_amount, pump_volume, receipt_amount, receipt_volume."
)
PHOTO_TYPES = ("PLATE", "ODOMETER", "PUMP_DISPLAY", "RECEIPT")
COMPARISON_TOLERANCE = 0.01


class GeminiConfigurationError(RuntimeError):
    """Raised when Gemini is not configured."""


class GeminiRequestError(RuntimeError):
    """Raised when Gemini cannot return usable structured output."""


class FuelReadingValidationError(ValueError):
    """Raised when image readings are unclear or inconsistent."""


def extract_fuel_readings(
    images: Mapping[str, tuple[bytes, str]],
) -> dict[str, Any]:
    api_key = settings.GEMINI_API_KEY.strip()
    if not api_key or api_key == "your_gemini_api_key_here":
        raise GeminiConfigurationError("GEMINI_API_KEY is not configured.")

    contents: list[str | types.Part] = [MODEL_PROMPT]
    for photo_type in PHOTO_TYPES:
        image_bytes, mime_type = images[photo_type]
        contents.extend(
            (f"{photo_type} image:", types.Part.from_bytes(data=image_bytes, mime_type=mime_type))
        )

    try:
        with genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(
                timeout=60_000,
                retry_options=types.HttpRetryOptions(attempts=1),
            ),
        ) as client:
            response = client.models.generate_content(
                model=settings.GEMINI_MODEL,
                contents=contents,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    temperature=0,
                    max_output_tokens=128,
                ),
            )
    except httpx2.TimeoutException as exc:
        raise GeminiRequestError(
            "Gemini image reading timed out. Check backend access to the Gemini API and retry."
        ) from exc
    except httpx2.RequestError as exc:
        raise GeminiRequestError(
            "Could not connect to Gemini. Check backend internet access and Gemini API availability."
        ) from exc
    except (errors.APIError, OSError) as exc:
        raise GeminiRequestError("Gemini could not process the submitted images.") from exc

    if not response.text:
        raise GeminiRequestError("Gemini returned no reading data.")

    try:
        readings = json.loads(response.text)
    except json.JSONDecodeError as exc:
        raise GeminiRequestError("Gemini returned invalid reading data.") from exc

    if not isinstance(readings, dict):
        raise GeminiRequestError("Gemini returned invalid reading data.")
    return readings


def _normalize_plate(value: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", value.upper())


def validate_fuel_readings(
    readings: Mapping[str, Any],
    vehicle_number: str,
    previous_odometer: float,
) -> tuple[float, float, float]:
    fields = {
        "plate": ("PLATE", "vehicle registration number"),
        "odometer": ("ODOMETER", "cumulative odometer reading"),
        "pump_amount": ("PUMP_DISPLAY", "total fuel amount"),
        "pump_volume": ("PUMP_DISPLAY", "fuel volume"),
        "receipt_amount": ("RECEIPT", "total fuel amount"),
        "receipt_volume": ("RECEIPT", "fuel volume"),
    }
    issues = []
    plate = readings.get("plate")
    if (
        "plate" not in readings
        or not isinstance(plate, str)
        or not plate.strip()
        or plate.strip().upper() in {"UNCLEAR", "UNKNOWN"}
    ):
        issues.append("PLATE photo: vehicle registration number is unclear.")
    elif _normalize_plate(plate) != _normalize_plate(vehicle_number):
        issues.append("PLATE photo: registration number does not match the selected vehicle.")

    def positive_number(key: str) -> float | None:
        photo_type, label = fields[key]
        if key not in readings:
            issues.append(f"{photo_type} photo: {label} was not returned by Gemini.")
            return None
        value = readings[key]
        if isinstance(value, str):
            value = value.strip()
            if not re.fullmatch(r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?", value):
                issues.append(f"{photo_type} photo: {label} is unclear.")
                return None
            value = value.replace(",", "")
        elif isinstance(value, bool) or not isinstance(value, (int, float)):
            issues.append(f"{photo_type} photo: {label} is unclear.")
            return None
        number = float(value)
        if not math.isfinite(number) or number <= 0:
            issues.append(f"{photo_type} photo: {label} is invalid.")
            return None
        return number

    odometer = positive_number("odometer")
    pump_amount = positive_number("pump_amount")
    pump_volume = positive_number("pump_volume")
    receipt_amount = positive_number("receipt_amount")
    receipt_volume = positive_number("receipt_volume")

    if odometer is not None and odometer <= previous_odometer:
        issues.append(
            f"ODOMETER photo: reading ({odometer:g} km) must be greater than "
            f"the previous valid reading ({previous_odometer:g} km)."
        )
    if (
        pump_amount is not None
        and receipt_amount is not None
        and not math.isclose(
            pump_amount,
            receipt_amount,
            rel_tol=0,
            abs_tol=COMPARISON_TOLERANCE,
        )
    ):
        issues.append("RECEIPT photo: total amount does not match PUMP_DISPLAY.")
    if (
        pump_volume is not None
        and receipt_volume is not None
        and not math.isclose(
            pump_volume,
            receipt_volume,
            rel_tol=0,
            abs_tol=COMPARISON_TOLERANCE,
        )
    ):
        issues.append("RECEIPT photo: fuel volume does not match PUMP_DISPLAY.")

    if issues:
        raise FuelReadingValidationError("; ".join(issues))

    if odometer is None or pump_volume is None or pump_amount is None:
        raise RuntimeError("Validated image readings are unexpectedly missing.")

    return odometer, pump_volume, pump_amount
