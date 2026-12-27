import json
from pathlib import Path
from typing import Any

import pytest


@pytest.fixture(scope="session")
def anonymized_test_data() -> dict[str, Any]:
    path = Path(__file__).with_name("data") / "anonymized_test_data.json"
    return json.loads(path.read_text(encoding="utf-8"))
