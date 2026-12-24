"""Run explicitly using landing_checks.run validation --group beeline-ab."""
import json
import os

import allure
import pytest

from landing_checks.runtime import Incomplete
from validation.beeline_ab import ab_cases, run_variant


def test_beeline_ab(browser, browser_context_args, pytestconfig, case_id):
    if (not pytestconfig.getoption("--ab-attempts") or not pytestconfig.getoption("--user-flow")
            or os.getenv("LANDING_ENV") != "prod"
            or pytestconfig.getoption("--brand-scope") != "beeline"):
        pytest.skip("Требуется явный запуск группы beeline-ab")
    case = next(c for c in ab_cases() if c.id == case_id)
    data = {}
    allure.dynamic.parameter("target_version", case.profile)
    try:
        run_variant(browser, case, pytestconfig.getoption("--ab-attempts"), data,
                    lambda image: allure.attach(image, "Форма", allure.attachment_type.PNG),
                    browser_context_args)
        data["actual"] = "ok"
    except Incomplete as exc:
        data.update(actual="incomplete", reason=str(exc))
        pytest.skip(str(exc))
    except Exception as exc:
        data.update(actual="behavior" if isinstance(exc, AssertionError) else "incomplete",
                    reason=type(exc).__name__)
        pytest.fail(f"{case_id} / {data.get('stage')} / {data['reason']}", pytrace=False)
    finally:
        allure.attach(json.dumps(data, ensure_ascii=False, indent=2), "result", allure.attachment_type.JSON)
