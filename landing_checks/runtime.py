"""Safe evidence only. Never let Playwright call logs or raw page content reach CI."""
import json
import os
from dataclasses import dataclass
from urllib.parse import urlsplit

import allure
import pytest
from playwright.sync_api import Error

from landing_checks.guard import Guard


class Incomplete(Exception):
    pass


class Unavailable(Exception):
    pass


@dataclass(frozen=True)
class Case:
    id: str
    scope: str
    url: str
    region: str
    form: str
    profile: str
    action: str
    expected: str
    field: str = ""


def collect(metafunc, cases):
    if "case_id" not in metafunc.fixturenames:
        return
    scope = metafunc.config.getoption("--brand-scope")
    ids = [c.id for c in cases if not scope or c.scope == scope]
    if not ids or len(set(ids)) != len(ids):
        raise pytest.UsageError("Неполное покрытие: пустая группа или повтор case_id")
    metafunc.parametrize("case_id", ids, ids=ids)


@pytest.fixture(autouse=True)
def apply_blocking_profile():
    # Replace the brand fixture (it would open a second page with unmasked video).
    yield


@pytest.fixture
def run_case(browser, browser_context_args, pytestconfig):
    def run(case, check):
        environment = os.getenv("LANDING_ENV", "")
        local = urlsplit(case.url).hostname == "127.0.0.1"
        if environment != ("local" if local else "prod") or pytestconfig.getoption("--brand-scope") != case.scope:
            pytest.fail("Проверьте LANDING_ENV и --brand-scope текущего реестра", pytrace=False)
        args = {k: v for k, v in browser_context_args.items() if not k.startswith("record_video")}
        user_flow = pytestconfig.getoption("--user-flow", default=False)
        if user_flow:
            from validation.user_flow import Observation, test_number
            test_number(case)  # Validate the scope before opening a real page.
            context = browser.new_context(**args)
            guard = Observation(context, case.url)
        else:
            context = browser.new_context(**dict(args, service_workers="block"))
            guard = Guard(context, case.url)
        page = context.new_page()
        page.set_default_timeout(7000)
        data = dict(case_id=case.id, build=os.getenv("BUILD_NUMBER", "local"), environment=environment,
                    brand=case.scope, url=case.url, region=case.region, form=case.form,
                    profile=case.profile, action=case.action, field=case.field, expected=case.expected,
                    stage="navigation", user_flow=user_flow)
        outcome = "ok"
        try:
            response = page.goto(case.url, wait_until="domcontentloaded", timeout=30000)
            data["http_status"] = response.status if response else None
            if not response or not response.ok or page.url.rstrip("/") != case.url.rstrip("/"):
                raise Unavailable("Страница недоступна или перенаправлена")
            data["stage"] = "prepare"
            check(page, response, guard, data)
        except Incomplete as exc:
            outcome = "incomplete"
            data["reason"] = str(exc)
        except Unavailable as exc:
            outcome = "environment"
            data["reason"] = str(exc)
        except (AssertionError, Error) as exc:
            outcome = "environment" if data["stage"] == "navigation" else "behavior"
            data.setdefault("reason", type(exc).__name__)
        except Exception as exc:
            outcome = "incomplete"
            data["reason"] = type(exc).__name__
        finally:
            try:
                page.wait_for_timeout(1000)
            except Error:
                outcome = "incomplete"
            context.close()
            data.update(attempts=guard.events, blocked_writes=guard.blocked_writes,
                        attempt_details=guard.attempt_details,
                        blocked_collect=guard.blocked_collect,
                        attempted_post=any(e["method"] == "POST" for e in guard.events))
            if user_flow:
                if guard.unexpected_submission():
                    outcome = "behavior"
                    data["reason"] = "Неожиданный запрос или повторная отправка формы"
            elif guard.events:
                if "client_blocked" in data:
                    data["client_blocked"] = False
                outcome = "behavior"
                feedback = any(e["kind"] == "cf7_feedback" for e in guard.attempt_details)
                data["reason"] = ("Заблокирована попытка отправки CF7 feedback" if feedback
                                  else "Попытка отправки заблокирована")
            elif data.get("address_state", {}).get("old_street_retained"):
                outcome = "behavior"
                data["reason"] = "Сохранён прежний ID улицы после её редактирования"
            data["actual"] = outcome
            allure.attach(json.dumps(data, ensure_ascii=False, indent=2), "result", allure.attachment_type.JSON)
        if outcome != "ok":
            pytest.fail(f"{case.id} / {data['stage']} / {outcome} / {data.get('reason', '')}", pytrace=False)
    return run
