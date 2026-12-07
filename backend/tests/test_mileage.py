import pytest

from app.core.mileage import calculate_mileage


def test_mileage_uses_current_entry_fuel():
    assert calculate_mileage(45000, 45600, 100) == 6.0


def test_mileage_uses_previous_valid_odometer_for_each_entry():
    assert calculate_mileage(45000, 45200, 20) == 10.0


def test_decreasing_odometer():
    with pytest.raises(ValueError):
        calculate_mileage(45000, 44000, 100)


def test_zero_fuel():
    with pytest.raises(ValueError):
        calculate_mileage(45000, 45600, 0)


def test_negative_fuel():
    with pytest.raises(ValueError):
        calculate_mileage(45000, 45600, -10)


def test_invalid_numeric_value():
    with pytest.raises(ValueError):
        calculate_mileage(45000, float("inf"), 100)
