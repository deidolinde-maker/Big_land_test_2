"""Brand URL outcomes. The existing sender alone decides whether to click submit."""
from __future__ import annotations

import json
import os
import re
from collections import Counter
from contextvars import ContextVar
from urllib.parse import urlsplit
from uuid import UUID

import allure
import pytest
from playwright.sync_api import Error

from scenarios import rtk_next, theme_coverage as coverage, theme_session, thanks_phone


_current = ContextVar("brand_form_results", default=None)


def clean_detail(text):
    text = re.sub(r"https?://\S+", "[URL]", str(text))
    text = re.sub(r"(?i)(token|secret|phone|client[_-]?id|password)\s*[:=]\s*\S+", r"\1=***", text)
    return re.sub(r"(?:\+?\d[\s().-]*){7,}", "***", text)[:300]


def _version(page):
    if isinstance(getattr(page, "_rtk_next", None), bool):
        return "Next" if rtk_next.active(page) else "WordPress"
    if getattr(page, "_use_mts_next_locators", False) or getattr(page, "_beeline_next", False):
        return "Next"
    return (getattr(page, "_mts_site_version", None) or getattr(page, "_console_site_version", None)
            or ("legacy" if getattr(page, "_mts_gpon_version_locked", False) else "unknown"))


class OrderResponse:
    """Link a single same-origin order response to this submit only. Never export the ID."""

    def __init__(self, page, host="beeline-internet.online"):
        self.host = host
        self.page = page
        self.requests = []
        self.sent = set()
        self._seen = set()
        self.finished = set()
        self.armed = False
        page.on("request", self._request)
        page.on("response", self._response)
        page.on("requestfinished", self._finished)

    def _request(self, request):
        if self.armed and request.method == "POST":
            url = urlsplit(request.url)
            if (url.scheme, url.netloc, url.path) == ("https", self.host, "/api/orders"):
                self.requests.append(request)
                self.sent.add(self.key)

    @staticmethod
    def _beeline_uuid(raw):
        if not isinstance(raw, str) or len(raw) not in (32, 36):
            return None
        try:
            value = UUID(raw)
        except ValueError:
            return None
        if value.int and raw.lower() in (str(value), value.hex):
            return value.hex
        return None

    def _identifiers(self, body):
        """Return local correlation keys and a safe diagnostic, never the response payload."""
        if not isinstance(body, dict):
            return set(), "invalid_body"
        if body.get("success") is False:
            return set(), "unsuccessful"
        keys = set()
        order = str(body.get("order_id", ""))
        if re.fullmatch(r"[1-9]\d{0,19}", order):
            keys.add(("order_id", order))
        reason = "missing_identifier"
        if self._beeline_form and "beelineUuid" in body:
            if body.get("success") is not True:
                reason = "success_not_confirmed"
            elif uuid := self._beeline_uuid(body["beelineUuid"]):
                keys.add(("beelineUuid", uuid))
            else:
                reason = "invalid_beeline_uuid"
        return keys, None if keys else reason

    def _response(self, response):
        request = response.request
        if self.armed and request in self.requests:
            # Read before a full navigation to Thanks discards the response body.
            # Keep only the fields needed to bind this one request.
            try:
                if response and response.ok:
                    body = response.json()
                    if self.armed and request in self.requests:
                        self._receipt = self._identifiers(body)
            except (Error, ValueError):
                pass

    def _finished(self, request):
        if self.armed and request in self.requests:
            self.finished.add(request)

    def start(self, key):
        self.key = key
        self._beeline_form = (self.host == urlsplit(coverage.ROOTS[coverage.BEELINE]).hostname
                              and key[0] in ("checkaddress", "connection"))
        self._receipt = None
        self.requests.clear()
        self.finished.clear()
        self.armed = True

    def finish(self):
        # UI and Playwright lifecycle events can arrive in either order.
        # Do not wait indefinitely for a lost request or parse a partial body.
        try:
            for _ in range(5):
                if len(self.requests) != 1 or self.finished:
                    break
                self.page.wait_for_timeout(50)
        except Error:
            pass
        self.armed = False
        data = {"posts": len(self.requests), "linked": False}
        if len(self.requests) != 1:
            return dict(data, reason="multiple_posts" if self.requests else "no_post")
        request = self.requests[0]
        if request not in self.finished:
            return dict(data, reason="unfinished")
        try:
            response = request.response()
            if not response:
                return dict(data, reason="response_unavailable")
            data["http"] = response.status
            if not response.ok:
                return dict(data, reason="http_error")
            keys, reason = self._receipt or self._identifiers(response.json())
        except (Error, ValueError):
            return dict(data, reason="response_unavailable")
        if not keys:
            return dict(data, reason=reason)
        if self._beeline_form:
            if self._seen.intersection(keys):
                return dict(data, reason="duplicate_identifier")
            self._seen.update(keys)
            if all(kind == "beelineUuid" for kind, _ in keys):
                data["source"] = "beelineUuid"
        return dict(data, linked=True)

    def close(self):
        self.page.remove_listener("request", self._request)
        self.page.remove_listener("response", self._response)
        self.page.remove_listener("requestfinished", self._finished)


class FormResults:
    def __init__(self, driver, page, cfg):
        self.page = page
        self.submit = driver.REALLY_SUBMIT
        url = urlsplit(cfg["base_url"])
        self.info = {
            "case_id": f"{driver.SCOPE}:{url.hostname}{url.path}",
            "url": f"{url.scheme}://{url.hostname}{url.path}",
            "build": os.getenv("BUILD_NUMBER", "local"),
            "environment": os.getenv("TEST_ENV", "unspecified"),
            "service_mode": driver.normalize_service_mode(cfg.get("_service_mode", driver.SERVICE_MODE_ALL)),
        }
        self.scope = driver.SCOPE
        self.reserve_started = None
        self.reserve_skip = None
        self.history = None
        self.observe_history = False
        self.reserve_enabled = self.submit and thanks_phone.selected(self.scope, cfg)
        self.tracked = coverage.target(self.scope, self.info["url"]) and cfg.get("_brand_scope") == self.scope
        self.order = None
        if self.tracked:
            self.info.update(scope=self.scope, job=os.getenv("JOB_NAME", self.scope),
                             started_at=coverage.now().isoformat(), session=page.context._theme_session,
                             probes=page.context._theme_probes)
        self.events = []
        self.attempts = Counter()
        self.pending = {}
        self.confirmed = set()
        self.completed = set()
        self.optional = set()
        self.begin("url", "navigation")

    def begin(self, form, entry, service=None):
        self.form, self.entry, self.service = form, entry, service
        self.stage = "locate"

    def record(self, status, stage, reason=""):
        key = (self.form, self.service)
        attempt = self.attempts[key] + 1
        if status in {"failed", "confirmed", "prepared", "retry"}:
            self.attempts[key] = attempt
        elif status == "return_failed":
            attempt = self.attempts[key]
        self.events.append(dict(form=self.form, entry=self.entry, service=self.service,
                                required=self.form not in self.optional,
                                attempt=attempt, version=_version(self.page), stage=stage,
                                status=status, reason=clean_detail(reason)))
        if self.tracked:
            event = self.events[-1]
            version, source = theme_session.bind(self.page, self.scope)
            if self.scope == coverage.HOME:
                mode = "data-address-form" if getattr(self.page, "_use_mts_online_locators", False) else "css"
            elif self.scope == coverage.GPON:
                mode = "data-testid" if getattr(self.page, "_use_mts_next_locators", False) else "css"
            else:
                mode = "aria" if getattr(self.page, "_beeline_next", False) else "css"
            event.update(at=coverage.now().isoformat(), version=version, version_source=source, locator_mode=mode)
        if self.order and self.order.armed and status in {"confirmed", "failed"}:
            self.events[-1]["order_response"] = self.order.finish()
        if status in {"confirmed", "prepared"}:
            self.completed.add(self.form)
            if status == "confirmed":
                self.confirmed.add(self.form)
            self.pending.pop(key, None)
            # A trigger can fail before the service selector becomes available.
            self.pending.pop((self.form, None), None)
        elif status == "return_failed":
            self.pending[(*key, "return")] = stage
        elif status == "failed" and self.form not in self.optional:
            self.pending[key] = stage

    def success(self):
        self.record("confirmed" if self.submit else "prepared", "submit" if self.submit else "prepare")

    def outcome(self, success, failed, reason):
        # Legacy inline/checkaddress handlers return failure on navigation even
        # when we already observed their confirmation before entering Thanks.
        if self.form in self.confirmed:
            if failed:
                self.record("return_failed", "thanks_return", reason)
        elif failed and self.form in self.optional and self.stage == "locate":
            self.missing(self.form)
        elif failed:
            self.record("failed", self.stage, reason or "Нет подтверждения формы")
        elif success:
            self.success()

    def missing(self, form, stage="missing"):
        self.begin(form, "configuration")
        if form in self.optional:
            self.record("not_applicable", stage, "Необязательная форма отсутствует по _optional_expected_form_types")
        else:
            self.record("failed", stage, "Обязательная форма или точка входа не найдена")

    def summary(self):
        return ", ".join(f"{key[0]}[{key[1] or '-'}] {stage}" for key, stage in self.pending.items())

    def attach(self, status):
        data = dict(self.info, status=status, errors=self.summary(), attempts=self.events)
        if self.order:
            self.order.close()
        if self.tracked:
            version, source = theme_session.bind(self.page, self.scope)
            if source == "conflict":
                for event in self.events:
                    event.update(version="unknown", version_source="conflict")
            data.update(version=version, version_source=source,
                        applicable=[dict(form=f, service=s) for f, s in coverage.applicable(self.scope, version)])
        allure.attach(json.dumps(data, ensure_ascii=False, indent=2), name="form-results",
                      attachment_type=allure.attachment_type.JSON)
        if self.tracked:
            coverage.persist(data)


# Hooks are no-ops outside the brand URL runner. Each run owns its own history.
def begin(form, entry, service=None):
    run = _current.get()
    if run is not None:
        run.begin(form, entry, service)


def popup_entry(hint, expected, entry):
    if not hint and expected and len(expected) == 1:
        hint = next(iter(expected))
    begin(hint or "popup", entry)


def stage(name):
    run = _current.get()
    if run is not None:
        run.stage = name
        # GPON and online-beeline lock the actual engine after the first navigation.
        if name == "confirmation" and run.reserve_enabled and not run.order and (
                getattr(run.page, "_beeline_next", False) or getattr(run.page, "_use_mts_next_locators", False)):
            run.order = OrderResponse(run.page, urlsplit(run.info["url"]).hostname)
        if name == "confirmation" and run.order:
            key = (run.form, run.service)
            if run.scope == coverage.BEELINE and key in run.order.sent:
                raise AssertionError("Next: POST уже зафиксирован для этой формы")
            run.order.start(key)


def start_submit():
    """Arm only for the existing home sender. Never retry a possible creation."""
    run = _current.get()
    stage("confirmation")
    if not run or not run.reserve_enabled:
        return 2
    run.reserve_started = None
    run.reserve_skip = None
    if (run.form in thanks_phone.HOME_FORMS
            and run.service in (None, "", "В квартиру", "В частный дом")):
        # Keep one primary attempt on Next too. Only the reserve step is out of scope.
        if thanks_phone.is_next(run.page):
            run.reserve_skip = thanks_phone.next_skip()
            run.info.setdefault("reserve_phone", run.reserve_skip)
            return 1
        if run.observe_history:
            if run.history is None:
                run.history = thanks_phone.HistoryWatch(run.page, run.scope, run.info["url"])
            else:
                run.history.reset()
        run.reserve_started = run.page.evaluate("Date.now()")
        run.info.setdefault("reserve_phone", {"status": "incomplete", "reason": "no_confirmation"})
        return 1
    return 2


def submit_confirmed(test_phone, *, mts_places=None):
    event("confirmed", "submit")
    run = _current.get()
    if run is None or (run.reserve_started is None and run.reserve_skip is None):
        return
    started, run.reserve_started = run.reserve_started, None
    result, run.reserve_skip = run.reserve_skip, None
    if result is None:
        result = thanks_phone.check(run.page, run.scope, test_phone, started,
                                    url=run.info["url"], service=run.service,
                                    mts_places=mts_places, history=run.history)
    run.events[-1]["reserve_phone"] = result
    # Keep the old summary for consumers, with failures taking priority.
    priority = {"failed": 3, "incomplete": 2, "passed": 1, "skipped": 0}
    previous = run.info["reserve_phone"]
    if previous.get("reason") == "no_confirmation" or priority[result["status"]] >= priority[previous["status"]]:
        run.info["reserve_phone"] = result
    allure.attach(json.dumps(result, ensure_ascii=False), name="CL-035 · " + run.form,
                  attachment_type=allure.attachment_type.JSON)
    if result["status"] == "failed":
        run.pending[(run.form, run.service, "reserve", len(run.events))] = result["step"] + "/" + result["reason"]


def event(status, step, reason=""):
    run = _current.get()
    if run is not None:
        run.record(status, step, reason)


def auto_result(success, failed, reason):
    run = _current.get()
    if run is not None:
        run.outcome(success, failed, reason)


def completed_forms():
    run = _current.get()
    return set(run.completed) if run is not None else set()


def _popups(driver, run, cfg, expected, url_mode, cards):
    page, url = run.page, cfg["base_url"]
    named = cfg.get("has_name_field", False)
    start = len(run.events)
    # An inline-only form should not enable the generic popup search.
    popup_targets = expected - {"undecided"}
    success, failures, reason, tested, triggers = driver.process_all_popups(
        page, url, has_name_field=named, service_mode=run.info["service_mode"],
        allow_root_return_after_thanks=url_mode, expected_form_types=(popup_targets or expected) if url_mode else None,
        expect_connection_cards=cards,
    )
    # Preserve aggregate-only adapters and guard against silently lost failures.
    history = run.events[start:]
    if success and not history and success == len(tested) and not failures:
        for form in sorted(tested):
            run.begin(form, "popup")
            run.success()
    if failures > sum(e["status"] == "failed" for e in history):
        run.begin("popup", "popup")
        run.record("failed", "popup", reason or "Ошибка обработки попапа")
    if not url_mode:
        return
    for form in ("connection", "undecided"):
        if form in expected and form not in tested and form not in run.completed:
            begin(form, "inline")
            handler = getattr(driver, f"process_inline_{form}_form")
            s, f, detail, found = handler(page, url, has_name_field=named, allow_root_return_after_thanks=True)
            run.outcome(s, f, detail)
            tested |= found
    for form in sorted(expected - run.completed):
        if form not in tested:
            run.missing(form)
        elif not any(e["form"] == form and e["status"] == "failed" for e in run.events):
            run.missing(form, "no_result")
    if cards and "connection_card" not in triggers:
        run.missing("connection_card")


def _execute(driver, run, cfg, effective_forms):
    page, url = run.page, cfg["base_url"]
    label = run.info["url"].split("://", 1)[-1].strip("/")
    url_mode = str(cfg.get("_source_mode", "")).strip().lower() == "url_file"
    expected, unsupported = driver.normalize_expected_form_types(cfg)
    run.optional, _ = driver.normalize_expected_form_types(
        {"_expected_form_types": cfg.get("_optional_expected_form_types", [])})
    cards = url_mode and bool(cfg.get("_expect_connection_cards"))
    for form in sorted(unsupported):
        run.missing(form, "unsupported")

    with allure.step("Шаг 1: форма checkaddress"):
        check_address = "checkaddress" in expected if url_mode else cfg.get("has_checkaddress")
        if check_address:
            begin("checkaddress", "inline")
            driver.goto_or_handle_step(page, url, label, "1", "форма checkaddress")
            driver.close_overlays(page)
            result = driver.process_checkaddress_form(page, url, allow_root_return_after_thanks=url_mode)
            if not any(result[:2]):
                run.missing("checkaddress")
            else:
                run.outcome(*result)
        else:
            driver.mark_step_not_applicable(label, "1", "форма checkaddress", "Не предусмотрена конфигурацией URL")

    def popup_forms():
        active = effective_forms(page, expected) if effective_forms else expected
        return active - {"checkaddress", "business"}

    with allure.step("Шаг 2: попапы главной"):
        if url_mode and not popup_forms() and not cards:
            driver.mark_step_not_applicable(label, "2", "попапы главной", "Не предусмотрены конфигурацией URL")
        else:
            begin("popup", "navigation")
            driver.goto_or_handle_step(page, url, label, "2", "попапы главной")
            driver.close_overlays(page)
            try:
                _popups(driver, run, cfg, popup_forms(), url_mode, cards)
            except driver.SiteUnavailableError as exc:
                driver.skip_site_due_unavailability(label, "2", "попапы главной", str(exc), page)
        for form in sorted(expected - {"business", "checkaddress"} - popup_forms()):
            run.begin(form, "configuration")
            run.record("not_applicable", "theme", "Форма отсутствует в активной версии")

    if url_mode and not run.events:
        run.missing("url", "empty_scope")
    if run.pending:
        # Suppression affects only notifications. Never discard a URL defect.
        if not run.completed:
            popup_error = any(key[0] != "checkaddress" for key in run.pending)
            muted = ((driver.SUPPRESS_BEELINE_CHECKADDRESS_ALERTS and driver._is_beeline_runtime_url(url))
                     or (driver.SUPPRESS_MTS_CHECKADDRESS_ALERTS and driver._is_mts_runtime_url(url)))
            if popup_error or not muted:
                driver.send_step_alert(label, "2" if popup_error else "1",
                                       "попапы главной" if popup_error else "форма checkaddress",
                                       run.summary()[:900], page)
        raise AssertionError(f"[{label}] Ошибки форм: {run.summary()}")
    if url_mode and not run.completed:
        pytest.skip("Нет применимых проверок форм для текущей версии URL")


def run_brand_forms(driver, page, cfg, effective_forms=None, detect=None):
    run = FormResults(driver, page, cfg)
    token = _current.set(run)
    status = "failed"
    try:
        if detect:
            detect(page, cfg["base_url"], brand_run=True)
        run.observe_history = run.reserve_enabled
        _execute(driver, run, cfg, effective_forms)
        status = "passed" if run.submit else "prepared"
    except pytest.skip.Exception as exc:
        status = "incomplete"
        run.record("incomplete", "coverage", str(exc))
        if run.pending:
            status = "failed"
            raise AssertionError(run.summary()) from exc
        raise
    except (Exception, pytest.fail.Exception) as exc:
        if not run.pending:
            run.record("failed", run.stage, type(exc).__name__)
        raise
    finally:
        _current.reset(token)
        if run.history is not None:
            run.history.close()
        run.attach(status)
