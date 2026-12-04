import pytest

from app.core.gemini import (
    FuelReadingValidationError,
    GeminiConfigurationError,
    GeminiRequestError,
    extract_fuel_readings,
    validate_fuel_readings,
)


def valid_readings():
    return {
        "odometer": 45600,
        "pump_amount": 2550.25,
        "pump_volume": 25.5,
        "receipt_amount": 2550.25,
        "receipt_volume": 25.5,
    }


def test_validate_extracted_values_and_receipt_cross_check():
    assert validate_fuel_readings(valid_readings(), 45000) == (
        45600.0,
        25.5,
        2550.25,
    )


def test_validate_numeric_strings_and_thousands_separators():
    readings = {
        "odometer": "45,600",
        "pump_amount": "2,550.25",
        "pump_volume": "25.50",
        "receipt_amount": "2550.25",
        "receipt_volume": "25.5",
    }

    assert validate_fuel_readings(readings, 45000) == (
        45600.0,
        25.5,
        2550.25,
    )


def test_validation_reports_every_photo_with_an_unclear_reading():
    readings = valid_readings()
    readings["odometer"] = None
    readings["pump_volume"] = None
    readings["receipt_amount"] = None

    with pytest.raises(FuelReadingValidationError) as exc_info:
        validate_fuel_readings(readings, 45000)

    message = str(exc_info.value)
    assert "ODOMETER photo: cumulative odometer reading is unclear." in message
    assert "PUMP_DISPLAY photo: fuel volume is unclear." in message
    assert "RECEIPT photo: total fuel amount is unclear." in message


def test_extract_requests_compact_json_from_one_labeled_image_set(monkeypatch):
    from app.core import gemini
    from google.genai import types

    calls = []

    class FakeModels:
        def generate_content(self, **kwargs):
            calls.append(kwargs)
            return type("Response", (), {"text": '{"odometer":45600}'})()

    class FakeClient:
        def __init__(self, api_key, http_options):
            assert api_key == "test-key"
            assert http_options.timeout == 60_000
            assert http_options.retry_options.attempts == 1
            self.models = FakeModels()

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

    monkeypatch.setattr(gemini.settings, "GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(gemini.settings, "GEMINI_MODEL", "gemini-test")
    monkeypatch.setattr(gemini.settings, "GEMINI_SYSTEM_PROMPT", "Test system prompt")
    monkeypatch.setattr(gemini.genai, "Client", FakeClient)
    images = {photo_type: (b"image-bytes", "image/jpeg") for photo_type in gemini.PHOTO_TYPES}

    assert extract_fuel_readings(images) == {"odometer": 45600}
    assert len(calls) == 1
    assert calls[0]["model"] == "gemini-test"
    assert len(gemini.PHOTO_TYPES) == 3
    assert "FUEL_TANK" not in gemini.PHOTO_TYPES
    assert len(calls[0]["contents"]) == 7
    assert calls[0]["contents"][0] == "Test system prompt"
    assert calls[0]["config"].response_mime_type == "application/json"
    assert calls[0]["config"].max_output_tokens == 128
    assert isinstance(calls[0]["contents"][2], types.Part)


def test_extract_requires_api_key(monkeypatch):
    from app.core import gemini

    monkeypatch.setattr(gemini.settings, "GEMINI_API_KEY", "")
    with pytest.raises(GeminiConfigurationError):
        extract_fuel_readings({})


def test_extract_rejects_environment_template_key(monkeypatch):
    from app.core import gemini

    monkeypatch.setattr(gemini.settings, "GEMINI_API_KEY", "your_gemini_api_key_here")
    with pytest.raises(GeminiConfigurationError):
        extract_fuel_readings({})


def test_extract_requires_system_prompt(monkeypatch):
    from app.core import gemini

    monkeypatch.setattr(gemini.settings, "GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(gemini.settings, "GEMINI_SYSTEM_PROMPT", "")

    with pytest.raises(GeminiConfigurationError, match="GEMINI_SYSTEM_PROMPT"):
        extract_fuel_readings({})


def test_extract_rejects_invalid_json(monkeypatch):
    from app.core import gemini

    class FakeModels:
        def generate_content(self, **_kwargs):
            return type("Response", (), {"text": "not-json"})()

    class FakeClient:
        def __init__(self, **_kwargs):
            self.models = FakeModels()

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

    monkeypatch.setattr(gemini.settings, "GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(gemini.settings, "GEMINI_SYSTEM_PROMPT", "Test system prompt")
    monkeypatch.setattr(gemini.genai, "Client", FakeClient)
    images = {photo_type: (b"image-bytes", "image/jpeg") for photo_type in gemini.PHOTO_TYPES}

    with pytest.raises(GeminiRequestError, match="invalid reading data"):
        extract_fuel_readings(images)


def test_extract_reports_gemini_request_timeout(monkeypatch):
    import httpx2

    from app.core import gemini

    class FakeModels:
        def generate_content(self, **_kwargs):
            raise httpx2.TimeoutException("timed out")

    class FakeClient:
        def __init__(self, **_kwargs):
            self.models = FakeModels()

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

    monkeypatch.setattr(gemini.settings, "GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(gemini.settings, "GEMINI_SYSTEM_PROMPT", "Test system prompt")
    monkeypatch.setattr(gemini.genai, "Client", FakeClient)
    images = {photo_type: (b"image-bytes", "image/jpeg") for photo_type in gemini.PHOTO_TYPES}

    with pytest.raises(GeminiRequestError, match="timed out"):
        extract_fuel_readings(images)


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("odometer", None, "unclear"),
        ("pump_amount", float("nan"), "invalid"),
        ("odometer", "25,50", "unclear"),
        ("receipt_volume", 24.0, "does not match"),
        ("receipt_amount", 2500.0, "does not match"),
        ("odometer", 44999, "greater than"),
    ],
)
def test_reject_unclear_mismatched_or_invalid_image_values(field, value, message):
    readings = valid_readings()
    readings[field] = value
    with pytest.raises(FuelReadingValidationError, match=message):
        validate_fuel_readings(readings, 45000)


def test_plate_data_is_not_required_or_validated():
    readings = valid_readings()
    readings["plate"] = "UNRELATED-PLATE"

    assert validate_fuel_readings(readings, 45000) == (45600.0, 25.5, 2550.25)
