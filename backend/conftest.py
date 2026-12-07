import pytest

from app.core.config import settings
from app.services import storage


def gemini_readings(odometer, litres, amount=1000.0):
    return {
        "odometer": odometer,
        "pump_amount": amount,
        "pump_volume": litres,
        "receipt_amount": amount,
        "receipt_volume": litres,
    }


@pytest.fixture(autouse=True)
def private_s3_test_client(monkeypatch):
    objects = {}

    class Body:
        def __init__(self, value):
            self.value = value

        def read(self):
            return self.value

    class FakeS3:
        def put_object(self, **kwargs):
            objects[kwargs["Key"]] = kwargs["Body"]

        def get_object(self, **kwargs):
            key = kwargs["Key"]
            if key not in objects:
                error = RuntimeError("Object not found")
                error.response = {"Error": {"Code": "NoSuchKey"}}
                raise error
            return {"Body": Body(objects[key])}

        def delete_object(self, **kwargs):
            objects.pop(kwargs["Key"], None)

        def generate_presigned_url(self, ClientMethod, Params, ExpiresIn):
            return f"https://private-s3.test/{Params['Key']}?expires={ExpiresIn}"

    client = FakeS3()

    monkeypatch.setattr(settings, "S3_BUCKET_NAME", "test-bucket")
    monkeypatch.setattr(settings, "AWS_REGION", "us-east-1")
    monkeypatch.setattr(storage, "get_s3_client", lambda: client)

    return client
