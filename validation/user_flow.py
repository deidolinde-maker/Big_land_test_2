"""Passive browser observation for registered negative cases."""
import re
from urllib.parse import parse_qs, urlsplit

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


def cf7_route(url):
    """Identify the operation and form, never treating arbitrary AJAX as feedback."""
    path = url.path.rstrip("/")
    if CF7_SCHEMA.fullmatch(url.path):
        return "rest", "schema", path.split("/")[-3]
    if CF7_FEEDBACK.fullmatch(url.path):
        return "rest", "feedback", path.split("/")[-2]
    if url.path != "/wp-admin/admin-ajax.php":
        return None
    query = parse_qs(url.query, keep_blank_values=True)
    if query.get("action") != ["cf7_proxy_submit_transport"]:
        return None
    key = query.get("cf7_form_id", [])
    operation = query.get("cf7_operation", [])
    if (len(key) != 1 or not re.fullmatch("[0-9]+", key[0])
            or operation not in (["schema"], ["feedback"])):
        return None
    return "ajax", operation[0], key[0]


class Observation:
    """Listeners only. No routing, interception, service worker or WebSocket overrides."""
    blocked_writes = blocked_collect = 0
    interacting = False
    endpoint = None

    def __init__(self, context, url):
        self.origin = urlsplit(url)[:2]
        self.cf7_schemas = set()
        self.schema_routes = set()
        self.events = []
        self.attempt_details = []
        context.on("response", self.response)
        context.on("request", self.request)

    def response(self, response):
        u = urlsplit(response.url)
        route = cf7_route(u)
        if (u[:2] == self.origin and response.ok and response.request.method == "GET"
                and route and route[1] == "schema"):
            self.cf7_schemas.add(route[2])
            self.schema_routes.add((route[0], route[2]))

    def request(self, request):
        u = urlsplit(request.url)
        same = u[:2] == self.origin
        if not self.interacting:
            return
        route = cf7_route(u)
        if route and route[1] == "schema" and request.method == "GET":
            return
        if not (route or CREATE.search(u.path) or (request.is_navigation_request()
                                         and request.method == "POST")):
            return
        expected = (same and request.method == "POST" and route is not None
                    and route[1] == "feedback" and route[2] == self.endpoint
                    and (route[0], route[2]) in self.schema_routes)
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
        self.endpoint = key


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
