"""CL-035: one reserve update per confirmed home application on WordPress Thanks."""
import hashlib
import json
import os
import re
from pathlib import Path
from time import monotonic
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import Error, TimeoutError as PlaywrightTimeoutError

from config.brand_scope import load_brand_scope_urls
from scenarios import rtk_next, theme_coverage

BRANDS = {"rtk": "rtk", "beeline": "beeline", "mts": "mts",
          "mts_home_online_ab": "mts", "mts_gpon_ab": "mts"}
HOME_FORMS = {"checkaddress", "connection", "connection_card", "undecided", "profit",
              "moving", "express-connection"}
THANKS_PATHS = {"/thanks", "/tilda/form1/submitted", "/thank_you_page"}
RESERVE_PHONE = "9999999999"
TIMEOUT = 8000
HISTORY_RESPONSE_TIMEOUT = 16000
BLOCK = "[data-thanks-phone-history]:visible"


def selected(scope, cfg):
    return (scope in BRANDS and cfg.get("_brand_scope") == scope
            and cfg.get("base_url") in load_brand_scope_urls(scope))


def is_next(page):
    # The proxy can serve either implementation at the same URL.
    return (rtk_next.active(page)
            or getattr(page, "_beeline_next", False) is True
            or getattr(page, "_use_mts_next_locators", False) is True
            or any(str(getattr(page, key, "")).lower() == "next" for key in
                   ("_console_site_version", "_mts_console_site_version", "_mts_site_version")))


def next_skip():
    return {"status": "skipped", "reason": "next_reserve_not_supported"}


def number(value):
    digits = re.sub(r"[\s()+-]", "", str(value or ""))
    if len(digits) == 11 and digits[0] in "78":
        digits = digits[1:]
    return digits if re.fullmatch(r"[0-9]{10}", digits) else ""


class CheckError(Exception):
    """Only constant, public failure codes belong here."""


def require(ok, code):
    if not ok:
        raise CheckError(code)


def claim(scope, application):
    # Never store raw identifiers. A timeout must not release a possibly accepted update.
    require(isinstance(application, str) and application.strip(), "missing_application")
    env = os.getenv("TEST_ENV", "local").lower()
    require(env in {"local", "prod", "stage"}, "invalid_environment")
    root = os.getenv("THANKS_RESERVE_DIR")
    if env == "local" and not root:
        root = Path(__file__).resolve().parents[1] / "tmp" / "reserve-phone"
    require(root, "reserve_directory_missing")
    folder = Path(root) / env / "applications" / BRANDS[scope]
    folder.mkdir(parents=True, exist_ok=True)
    slot = folder / (hashlib.sha256(application.encode()).hexdigest() + ".json")
    try:
        slot.touch(exist_ok=False)
    except FileExistsError:
        return slot, False
    return slot, True


def once(scope, application, operation):
    slot, acquired = claim(scope, application)
    if not acquired:
        previous = json.loads(slot.read_text(encoding="utf-8") or "{}")
        if previous.get("status") == "incomplete":
            return {"status": "incomplete", "step": "ui", "reason": "previous_update_unconfirmed"}
        require(previous.get("status") == "passed", "previous_update_unconfirmed")
        return {"status": "skipped", "reason": "application_already_checked"}
    result = operation()
    theme_coverage.write_json(slot, result)
    return result


def current_application(page, scope, started, primary, service=None, fresh=True):
    # Only read the landing's own context. No fabricated order IDs or storage writes.
    seed = page.evaluate("""scope => {
        const s = JSON.parse(localStorage.getItem(scope + '_thanks_phone_seed_v1'));
        const h = JSON.parse(localStorage.getItem(scope + '_thanks_phone_history_v1'));
        if (!s || !h || !s.token || s.token !== h.activeId) return null;
        const context = h.contexts?.[h.activeId];
        return {id:h.activeId, ts:s.ts, phone:s.phone, segment:s.segment,
                linked:context?.linked, prior:context?.events?.length};
    }""", BRANDS[scope])
    require(seed and (seed.get("ts") or 0) >= started, "missing_or_stale_application")
    require(number(seed.get("phone")) == primary, "different_application_phone")
    segment = seed.get("segment")
    house = {"rtk": "private_house", "beeline": "private_house", "mts_gpon_ab": "house"}.get(scope)
    require(segment == "apartment" or (house and segment == house), "unexpected_service")
    # mts-home.online always seeds "apartment". Its Place is checked on the POST.
    if service and scope != "mts":
        require((segment == "apartment") == (service == "В квартиру"), "different_service")
    require(seed.get("linked") and (not fresh or seed.get("prior") == 0), "not_fresh_linked_application")
    return seed["id"]


class HistoryWatch:
    """Observe the page's GET across navigation, even if Resource Timing is cleared."""

    def __init__(self, page, scope, url):
        self.page = page
        self.endpoint = f"https://{urlsplit(url).netloc}/wp-json/{BRANDS[scope]}/v1/thanks-phone/state"
        self.pending = {}
        self.finished = set()
        page.on("request", self._request)
        page.on("requestfinished", self._finished)
        page.on("requestfailed", self._finished)

    def reset(self):
        self.pending.clear()
        self.finished.clear()

    def _request(self, request):
        if (request.method != "GET" or request.resource_type != "fetch"
                or not request.url.startswith(self.endpoint + "?")
                or request.frame != self.page.main_frame):
            return
        ids = parse_qs(urlsplit(request.url).query, keep_blank_values=True).get("application_id", [])
        if len(ids) == 1 and ids[0]:
            self.pending.setdefault(ids[0], request)

    def _finished(self, request):
        if request in self.pending.values():
            self.finished.add(request)

    def wait(self, application, primary):
        # Allow a separate response window only if the expected GET actually started.
        deadline = monotonic() + TIMEOUT / 1000
        while application not in self.pending:
            require(monotonic() < deadline, "history_timeout")
            self.page.wait_for_timeout(50)
        request = self.pending[application]
        deadline = monotonic() + HISTORY_RESPONSE_TIMEOUT / 1000
        while request not in self.finished:
            require(monotonic() < deadline, "history_response_timeout")
            self.page.wait_for_timeout(50)
        require(not request.failure, "history_request_failed")
        response = request.response()
        require(response and response.ok, "history_request_failed")
        try:
            body = response.json()
        except (ValueError, Error):
            raise CheckError("history_invalid_response") from None
        require(isinstance(body, dict) and body.get("success") is not False
                and body.get("ok") is not False, "history_invalid_response")
        state = body.get("state")
        if state is not None:
            require(isinstance(state, dict) and state.get("application_id") == application,
                    "history_application_mismatch")
            if state.get("original_phone"):
                require(number(state["original_phone"]) == primary, "primary_changed")
            require(not state.get("events"), "not_fresh_linked_application")
        # Give the widget a render turn to reconcile state and flush its own queue.
        self.page.wait_for_function(
            "() => new Promise(resolve => requestAnimationFrame(() => resolve(true)))", timeout=TIMEOUT)

    def close(self):
        self.page.remove_listener("request", self._request)
        self.page.remove_listener("requestfinished", self._finished)
        self.page.remove_listener("requestfailed", self._finished)
        self.reset()


def wait_for_history(page, endpoint, application):
    # Standalone checks can attach after navigation, without a pre-submit listener.
    # Never issue another GET in order to recover a missed event.
    try:
        result = page.wait_for_function("""([endpoint, application]) => {
            const entry = performance.getEntriesByType('resource').find(item => {
                if (item.initiatorType !== 'fetch' || !item.name.startsWith(endpoint + '?'))
                    return false;
                return new URL(item.name).searchParams.get('application_id') === application;
            });
            if (!entry || !entry.responseEnd) return false;
            const status = entry.responseStatus;
            if (status !== undefined && !(status >= 200 && status < 300)) return 'error';
            // Let the page reconcile the response and flush its existing queue.
            return new Promise(resolve => requestAnimationFrame(() => resolve('ready')));
        }""", arg=[endpoint, application], timeout=TIMEOUT)
    except PlaywrightTimeoutError:
        raise CheckError("history_timeout") from None
    require(result.json_value() == "ready", "history_request_failed")


def displayed(row):
    display = row.locator("[data-phone-display]:visible")
    if display.count():
        return number(display.inner_text(timeout=1500))
    return number(row.locator("[data-phone-input]:visible").input_value(timeout=1500))


def check_state(body, application, event_id, primary, reserve):
    state = body.get("state") or {}
    require(body.get("success") is not False and state.get("application_id") == application,
            "unconfirmed_application")
    require(number(state.get("original_phone")) == primary, "primary_changed")
    events = state.get("events") or []
    require(len(events) == 1 and events[0].get("event_id") == event_id
            and events[0].get("kind") == "reserve"
            and number(events[0].get("phone")) == reserve, "reserve_event_mismatch")


def save_once(page, button, endpoint, application, primary, reserve, report):
    # Block an unexpected create or second update before it leaves the browser.
    accepted = []
    blocked = []

    def guard(route):
        request = route.request
        path = urlsplit(request.url).path.rstrip("/")
        if request.method != "POST":
            return route.fallback()
        if not path.endswith(("/thanks-phone/accept", "/api/orders/phone-change")):
            if path.endswith(("/feedback", "/lead", "/api/orders", "/admin-ajax.php")):
                blocked.append("unexpected_submit")
                return route.abort()
            return route.fallback()
        try:
            data = request.post_data_json
            valid = (request.url.rstrip("/") == endpoint and not accepted
                     and number(data["phone"]) == reserve)
            valid = (valid and data["application_id"] == application
                     and data["event_id"] and data["kind"] == "reserve")
        except (KeyError, ValueError, TypeError, Error):
            valid = False
        if not valid:
            blocked.append("unexpected_update")
            return route.abort()
        accepted.append((request, data.get("event_id")))
        return route.fallback()

    # Remove only our previous retry blocker, never a sender or test route.
    previous = getattr(page, "_reserve_blocker", None)
    if previous:
        page.unroute(*previous)
    page.route("**/*", guard)
    try:
        with page.expect_response(lambda r: bool(accepted) and r.request == accepted[0][0],
                                  timeout=TIMEOUT) as response:
            button.click(timeout=TIMEOUT)
        reply = response.value
        report["http"] = reply.status
        require(reply.ok, "update_rejected")
        check_state(reply.json(), application, accepted[0][1], primary, reserve)
        page.wait_for_function("""block => {
            const row = block.querySelector('[data-phone-row=reserve]');
            const value = row.querySelector('[data-phone-display]');
            return !row.classList.contains('is-loading') && value && value.getClientRects().length;
        }""", arg=page.locator(BLOCK).element_handle(timeout=1500), timeout=TIMEOUT)
    finally:
        # Some clients retry asynchronously even after the page returned an error.
        page._reserve_blocker = (endpoint + "*", lambda route: route.abort())
        page.route(*page._reserve_blocker)
        page.unroute("**/*", guard)
        report["posts"] = len(accepted)
        if blocked:
            raise CheckError(blocked[0])


def check(page, scope, test_phone, started, *, url=None, service=None, mts_places=None,
          history=None):
    """Run on the actual confirmation page. Never navigate or request another order."""
    if is_next(page):
        return next_skip()
    report = {"status": "failed", "step": "configuration"}
    try:
        primary, reserve = number(test_phone), number(RESERVE_PHONE)
        require(primary and reserve and primary != reserve, "invalid_test_phones")
        url = url or "https://" + urlsplit(page.url).netloc + "/"
        require(scope in BRANDS and url in load_brand_scope_urls(scope), "unregistered_landing")
        if scope == "mts" and service:
            report["step"] = "application"
            require(service in ("В квартиру", "В частный дом"), "unexpected_service")
            require(mts_places and len(mts_places) == 1 and len(mts_places[0]) == 1,
                    "unconfirmed_place")
            require(mts_places[0][0] == service, "different_service")
        host = urlsplit(url).netloc
        root = "https://" + host + "/"
        report["step"] = "thanks"

        def on_thanks(current):
            parts = urlsplit(current)
            return (parts.scheme == "https" and parts.netloc == host
                    and parts.path.rstrip("/") in THANKS_PATHS)

        page.wait_for_url(on_thanks, wait_until="domcontentloaded", timeout=TIMEOUT)
        block = page.locator(BLOCK)
        try:
            block.wait_for(timeout=TIMEOUT)
        except PlaywrightTimeoutError:
            if page.locator("[data-phone-row=reserve]:visible, #home-reserve:visible, "
                            "input[name=reserve_phone]:visible").count():
                raise CheckError("unknown_reserve_widget")
            return {"status": "skipped", "reason": "reserve_not_available"}
        report["step"] = "application"
        application = current_application(page, scope, started, primary, service, fresh=False)
        return once(scope, application, lambda: run_check(
            page, scope, primary, reserve, started, root, application, service, history))
    except CheckError as exc:
        report["reason"] = str(exc)
    except Exception as exc:
        report["reason"] = type(exc).__name__
    return report


def run_check(page, scope, primary, reserve, started, root, application, service, history=None):
    report = {"status": "failed", "step": "application"}
    try:
        block = page.locator(BLOCK)
        require(current_application(page, scope, started, primary, service) == application, "application_changed")
        phone_api = root + "wp-json/" + BRANDS[scope] + "/v1/thanks-phone/"
        report["step"] = "history"
        if history is not None:
            history.wait(application, primary)
        else:
            wait_for_history(page, phone_api + "state", application)
        require(current_application(page, scope, started, primary, service) == application, "application_changed")
        main = block.locator("[data-phone-row=primary]")
        extra = block.locator("[data-phone-row=reserve]")
        require(displayed(main) == primary, "primary_mismatch")
        require(not displayed(extra), "reserve_already_filled")
        report["step"] = "input"
        field = extra.locator("[data-phone-input]")
        if not field.is_visible():
            extra.locator("[data-phone-edit]").click(timeout=TIMEOUT)
        field.fill("+7" + reserve, timeout=TIMEOUT)
        field.blur(timeout=TIMEOUT)
        require(displayed(main) == primary and displayed(extra) == reserve, "phone_pair_mismatch")
        report["step"] = "save"
        save_once(page, extra.locator("[data-phone-save]"), phone_api + "accept",
                  application, primary, reserve, report)
        report["step"] = "readback"
        require(displayed(main) == primary and displayed(extra) == reserve, "saved_pair_mismatch")
        report["status"] = "passed"
    except CheckError as exc:
        report["reason"] = str(exc)
    except Exception as exc:
        # Playwright exceptions can contain input text, client data or request URLs.
        report["reason"] = type(exc).__name__
    return report
