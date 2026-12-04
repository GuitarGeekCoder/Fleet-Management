from enum import Enum


class UserRole(str, Enum):
    OWNER = "owner"
    OPERATOR = "operator"


class FuelEntryStatus(str, Enum):
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
