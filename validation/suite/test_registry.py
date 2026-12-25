"""One independent case per registered URL, applicable profile and invalid field."""
import json
import os

import allure
import pytest

from landing_checks.runtime import Incomplete
from validation.address_flow import run_validation
from validation.registry import registry_cases


def test_registry(browser, browser_context_args, pytestconfig, case_id):
    scope = pytestconfig.getoption("--brand-scope")
    attempts = pytestconfig.getoption("--ab-attempts")
    if (os.getenv("LANDING_ENV") != "prod" or not pytestconfig.getoption("--registry-validation")
            or not pytestconfig.getoption("--user-flow") or not scope or not attempts):
        pytest.skip("Требуется явный запуск группы registry")
    case = next(c for c in registry_cases(scope) if c.id == case_id)
    data = dict(build=os.getenv("BUILD_NUMBER", "local"), environment="prod")
    failure = None
    try:
        run_validation(browser, case, attempts, data,
                       lambda image: allure.attach(image, "Форма", allure.attachment_type.PNG),
                       browser_context_args)
        data["actual"] = "ok"
    except Incomplete as exc:
        data.update(actual="incomplete", reason=str(exc))
        pytest.skip(str(exc))
    except Exception as exc:
        data.update(actual="behavior" if isinstance(exc, AssertionError) else "incomplete")
        data.setdefault("reason", type(exc).__name__)
        failure = f"{case.id} / {data.get('stage')} / {data['reason']}"
    finally:
        allure.dynamic.parameter("version", data.get("actual_version", "unknown"))
        allure.attach(json.dumps(data, ensure_ascii=False, indent=2), "result", allure.attachment_type.JSON)
    # Avoid attaching Playwright's original exception, which may contain a raw DOM snapshot.
    if failure:
        pytest.fail(failure, pytrace=False)
