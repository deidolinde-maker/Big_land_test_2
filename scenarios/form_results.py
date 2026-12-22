"""Brand URL outcomes. The existing sender alone decides whether to click submit."""
from __future__ import annotations

import json
import os
import re
from collections import Counter
from contextvars import ContextVar
from urllib.parse import urlsplit

import allure
import pytest


_current = ContextVar("brand_form_results", default=None)


def clean_detail(text):
    text = re.sub(r"https?://\S+", "[URL]", str(text))
    text = re.sub(r"(?i)(token|secret|phone|client[_-]?id|password)\s*[:=]\s*\S+", r"\1=***", text)
    return re.sub(r"(?:\+?\d[\s().-]*){7,}", "***", text)[:300]


def _version(page):
    if getattr(page, "_use_mts_next_locators", False) or getattr(page, "_beeline_next", False):
        return "Next"
    return (getattr(page, "_mts_site_version", None) or getattr(page, "_console_site_version", None)
            or ("legacy" if getattr(page, "_mts_gpon_version_locked", False) else "unknown"))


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
        allure.attach(json.dumps(data, ensure_ascii=False, indent=2), name="form-results",
                      attachment_type=allure.attachment_type.JSON)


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


def run_brand_forms(driver, page, cfg, effective_forms=None):
    run = FormResults(driver, page, cfg)
    token = _current.set(run)
    status = "failed"
    try:
        _execute(driver, run, cfg, effective_forms)
        status = "passed" if run.submit else "prepared"
    except pytest.skip.Exception as exc:
        status = "incomplete"
        run.record("incomplete", "coverage", str(exc))
        if run.pending:
            status = "failed"
            raise AssertionError(run.summary()) from exc
        raise
    except Exception as exc:
        if not run.pending:
            run.record("failed", run.stage, type(exc).__name__)
        raise
    finally:
        _current.reset(token)
        run.attach(status)
