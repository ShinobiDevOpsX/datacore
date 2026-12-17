import os

# Unit tests never touch real services. These placeholders are unreachable test values.
os.environ.setdefault("DATACORE_ENV", "test")
os.environ.setdefault(
    "DATACORE_DATABASE_URL",
    os.environ.get("TEST_DATABASE_URL", "postgresql+psycopg://test:test@127.0.0.1:1/test"),
)
os.environ.setdefault(
    "DATACORE_REDIS_URL", os.environ.get("TEST_REDIS_URL", "redis://127.0.0.1:1/0")
)
os.environ.setdefault("DATACORE_SECRET_KEY", "test-only-secret-key-not-for-real-use-0123456789")
os.environ.setdefault("DATACORE_DATA_KEY", "test-only-data-key-not-for-real-use-abcdefghijklmn")
