"""Point the app at a SEPARATE test database before any app module is imported."""
import os

TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+psycopg://workflow:workflow@localhost:5433/workflow_test"
)
os.environ["DATABASE_URL"] = TEST_DATABASE_URL
