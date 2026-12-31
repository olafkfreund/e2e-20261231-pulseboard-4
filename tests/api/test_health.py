import os

import pytest

if not os.environ.get("TFACTORY_TARGET_URL"):
    pytest.skip(
        "needs the running app: set TFACTORY_TARGET_URL", allow_module_level=True
    )

# Acceptance criterion (AC#1): GET /health returns 200 with {"status": "ok"}.
import json
import urllib.request


def test_health_get_returns_200_with_status_ok():
    base_url = os.environ["TFACTORY_TARGET_URL"]
    with urllib.request.urlopen(f"{base_url}/health", timeout=10) as resp:
        status = resp.status
        body = json.loads(resp.read().decode("utf-8"))
    assert status == 200
    assert body == {"status": "ok"}
