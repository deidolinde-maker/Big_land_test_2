import json
import os
from pathlib import Path

import pytest

from ui_checks.config import phones
from ui_checks.links import check_links
from ui_checks.reference import snapshot


@pytest.fixture(scope="session")
def directory(pytestconfig):
    if os.getenv("LANDING_ENV") != "prod" or not pytestconfig.getoption("--brand-scope"):
        pytest.fail("Не указаны LANDING_ENV=prod и --brand-scope", pytrace=False)
    source = os.getenv("LANDING_SNAPSHOT")
    if source:
        return json.loads(Path(source).read_text(encoding="utf-8"))
    return snapshot(phones(pytestconfig.getoption("--brand-scope")))


def test_phone_links(case_id, run_case, directory, pytestconfig):
    case = next(c for c in phones(pytestconfig.getoption("--brand-scope")) if c.id == case_id)
    run_case(case, lambda page, response, guard, data:
             check_links(page, response, case, guard, data, directory))
