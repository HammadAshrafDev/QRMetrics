import os
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ["QRMETRICS_DATA_DIR"] = tempfile.mkdtemp(prefix="qrmetrics-test-")
os.environ.pop("QRMETRICS_PASSWORD_HASH", None)


@pytest.fixture(scope="session")
def app_module():
    import app
    return app


@pytest.fixture()
def client(app_module):
    c = app_module.app.test_client()
    c.environ_base["HTTP_X_QRMETRICS"] = "1"
    return c
