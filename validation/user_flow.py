"""Passive browser observation for registered negative cases."""
import re
from urllib.parse import urlsplit

from landing_checks.guard import CF7_FEEDBACK, CF7_SCHEMA, CREATE
from landing_checks.runtime import Incomplete
from scenarios.beeline import PHONE_TEST_VALUE
from validation.config import cases


def test_number(case):
    eligible = [c for group in ("missing_address", "phone") for c in cases(group)
                if c.action in ("missing", "partial")]
    if case.id.startswith(("ab-", "registry-")):
        from validation.registry import registry_cases
        eligible = registry_cases(case.scope)
    if case not in eligible or not re.fullmatch(r"[0-9]{10}", PHONE_TEST_VALUE):
        raise Incomplete("Допустимы только зарегистрированные негативные сценарии")
    return PHONE_TEST_VALUE[:-1] if case.action == "partial" else PHONE_TEST_VALUE


class Observation:
    """Listeners only. No routing, interception, service worker or WebSocket overrides."""
    blocked_writes = blocked_collect = 0
    interacting = False
    endpoint = None

    def __init__(self, context, url):
        self.origin = urlsplit(url)[:2]
        self.cf7_schemas = set()
        self.events = []
        self.attempt_details = []
        context.on("response", self.response)
        context.on("request", self.request)

    def response(self, response):
        u = urlsplit(response.url)
        if u[:2] == self.origin and response.ok and CF7_SCHEMA.fullmatch(u.path):
            self.cf7_schemas.add(u.path.rstrip("/").split("/")[-3])

    def request(self, request):
        u = urlsplit(request.url)
        same = u[:2] == self.origin
        if not self.interacting or (CF7_SCHEMA.fullmatch(u.path) and request.method == "GET"):
            return
        if not (CREATE.search(u.path) or (request.is_navigation_request()
                                         and request.method == "POST")):
            return
        expected = (same and request.method == "POST" and CF7_FEEDBACK.fullmatch(u.path)
                    and u.path.rstrip("/") == self.endpoint)
        self.events.append(dict(method=request.method, transport=request.resource_type))
        self.attempt_details.append(dict(kind="cf7_feedback" if expected else "other_submission",
                                         same_origin=same, blocked=False))

    def unexpected_submission(self):
        return len(self.events) > 1 or any(x["kind"] != "cf7_feedback" for x in self.attempt_details)

    def verify(self):
        if self.unexpected_submission() or (self.events and self.endpoint is None):
            raise AssertionError("Неожиданная отправка")

    def prepare(self, fields, case):
        digits = re.sub(r"\D", "", fields["phone"].input_value())
        number = test_number(case)
        if digits not in (number, "7" + number):
            raise Incomplete("Маска изменила тестовый номер до клика")
        key = fields["submit"].evaluate("el => el.form.elements._wpcf7.value")
        if key not in self.cf7_schemas:
            raise Incomplete("Не подтверждена активная форма")
        self.endpoint = f"/wp-json/contact-form-7/v1/contact-forms/{key}/feedback"


def wait_for_result(submit, observer, data):
    """Wait for the form itself to finish. A feedback POST alone is inconclusive."""
    page = submit.page
    start = page.url
    for i in range(100):
        page.wait_for_timeout(150)
        if page.url.split("#")[0] != start.split("#")[0]:
            data["form_result"] = "navigation"
            return
        status = submit.evaluate("el => el.form.dataset.status || ''")
        if status == "sent":
            data["form_result"] = "sent"
            return
        if observer.events and status in ("invalid", "spam", "failed", "aborted", "unaccepted"):
            data["form_result"] = status
            return
        if observer.unexpected_submission():
            observer.verify()
        if i >= 15 and not observer.events and status != "submitting":
            data["form_result"] = "no_submit"
            return
    data["form_result"] = "unknown"


def verify_result(data):
    result = data["form_result"]
    if result == "sent":
        data["reason"] = "Форма подтвердила отправку"
        raise AssertionError(data["reason"])
    if result not in ("no_submit", "invalid"):
        raise Incomplete("Форма не подтвердила отказ по валидации")
