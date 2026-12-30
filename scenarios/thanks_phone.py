"""CL-035: one reserve update per confirmed home application on the assigned Thanks page."""
import hashlib
import json
import os
import re
from pathlib import Path
from urllib.parse import urlsplit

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
BLOCK = "[data-thanks-phone-history]:visible"


def selected(scope, cfg):
    return (scope in BRANDS and cfg.get("_brand_scope") == scope
            and cfg.get("base_url") in load_brand_scope_urls(scope))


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


def wait_for_history(page, endpoint, application):
    # Thanks renders before refreshState().then(flushPending). The fetch may
    # already be finished when the sender hands us the page. Never reissue it.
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
    modern = endpoint.endswith("/api/orders/phone-change")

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
            if modern:
                valid = valid and data["uuid"] == application and data["type"] == "reserve"
            else:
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
        if modern:
            require(reply.status == 204, "update_rejected")
            if endpoint == rtk_next.CHANGE:
                page.get_by_test_id("rtk-phone-reserve").locator(
                    '[data-testid=rtk-phone-label][data-saved=true]').wait_for(timeout=TIMEOUT)
            else:
                page.locator("#home-reserve[readonly]").wait_for(timeout=TIMEOUT)
            return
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


def check(page, scope, test_phone, started, *, url=None, service=None, receipt=None, mts_places=None):
    """Run on the actual confirmation page. Never navigate or request another order."""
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
        if scope == "rtk" and rtk_next.active(page):
            receipt = getattr(page, "_rtk_receipt", None)
            require(receipt and isinstance(receipt[0], str) and receipt[0]
                    and isinstance(receipt[1], bool), "missing_rtk_receipt")
            if not receipt[1]:
                return {"status": "skipped", "reason": "not_first_application"}
            return once(scope, receipt[0], lambda: check_next(page, receipt[0], primary, reserve))
        if scope == "beeline" and getattr(page, "_beeline_next", False):
            return beeline_next_check(page, receipt, root, primary, reserve)
        if scope == "mts_gpon_ab" and getattr(page, "_use_mts_next_locators", False):
            return gpon_next_check(page, receipt, primary, reserve)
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
            page, scope, primary, reserve, started, root, application, service))
    except CheckError as exc:
        report["reason"] = str(exc)
    except Exception as exc:
        report["reason"] = type(exc).__name__
    return report


def home_request(receipt, primary):
    require(receipt, "missing_order_response")
    data = receipt[1].post_data_json
    require(isinstance(data, dict) and number(data.get("Phone")) == primary, "different_application_phone")
    require(data.get("Place") in ("В квартиру", "В частный дом"), "unexpected_service")
    return data


def beeline_next_check(page, receipt, root, primary, reserve):
    field = page.locator("#home-reserve:visible")
    try:
        field.wait_for(timeout=TIMEOUT)
    except PlaywrightTimeoutError:
        return {"status": "skipped", "reason": "reserve_not_available"}
    require(home_request(receipt, primary)["Place"] == "В квартиру", "unexpected_service")
    application = receipt[0]
    main = page.locator("#home-primary:visible")

    def history(saved):
        state = page.evaluate("JSON.parse(sessionStorage.getItem('beeline-phones:v1'))") or {}
        require(state.get("uuid") == application, "unconfirmed_application")
        require(number(state.get("original")) == primary and state.get("primary") == [], "primary_changed")
        require(state.get("reserve") == (["+7" + reserve] if saved else []), "reserve_history_mismatch")

    def update():
        history(False)
        require(number(main.input_value(timeout=TIMEOUT)) == primary, "primary_mismatch")
        require(field.is_editable() and not field.input_value(), "reserve_already_filled")
        field.fill("+7" + reserve, timeout=TIMEOUT)
        field.blur(timeout=TIMEOUT)
        require(number(field.input_value()) == reserve and number(main.input_value()) == primary,
                "phone_pair_mismatch")
        button = field.locator("..").get_by_role("button", name=re.compile("^сохранить$", re.I))
        button.wait_for(timeout=TIMEOUT)
        require(button.evaluate("b => b.type === 'button'"), "unexpected_save_control")
        report = {"step": "save"}
        save_once(page, button, root + "api/orders/phone-change", application, primary, reserve, report)
        history(True)
        require(number(field.input_value()) == reserve and number(main.input_value()) == primary
                and not field.is_editable(), "saved_pair_mismatch")
        return dict(report, step="readback", status="passed")

    return once("beeline", application, update)


def gpon_next_check(page, receipt, primary, reserve):
    # The home component updates React state. The "submit" flow is a separate
    # business application. Never use that flow or infer a database update.
    panel = page.get_by_test_id("mts-thanks-confirmation")
    try:
        panel.wait_for(timeout=TIMEOUT)
    except PlaywrightTimeoutError:
        return {"status": "skipped", "reason": "reserve_not_available"}
    state = panel.get_attribute("data-state")
    if state not in ("A", "C"):
        return {"status": "skipped", "reason": "no_home_reserve_state"}
    fields = panel.get_by_test_id("mts-thanks-fields")
    row = fields.get_by_test_id("mts-thanks-reserve-phone")
    row.wait_for(timeout=TIMEOUT)
    data = home_request(receipt, primary)
    seed = page.evaluate("JSON.parse(sessionStorage.getItem('old_landings_frontend_mts_submitted_home_lead_v1'))")
    require(seed and seed.get("kind") == "mts-home" and number(seed.get("phone")) == primary
            and seed.get("place") == data["Place"], "unconfirmed_application")
    offer = (seed.get("offer") or {}).get("receipt")
    if offer:
        require(offer == receipt[0], "unconfirmed_application")
    application = receipt[0] or data.get("attempt_id")
    main = fields.get_by_test_id("mts-thanks-user-phone")
    action = row.get_by_test_id("mts-thanks-reserve-phone-action")
    field = row.get_by_test_id("mts-thanks-reserve-phone-input")

    def shown(locator):
        return number(re.sub(r"[^0-9]", "", locator.inner_text(timeout=TIMEOUT)))

    def update():
        require(shown(main) == primary, "primary_mismatch")
        require(re.sub(r"[^0-9]", "", row.inner_text()) in ("", "7"), "reserve_already_filled")
        if field.is_visible():
            require(re.sub(r"[^0-9]", "", field.input_value()) in ("", "7"), "reserve_already_filled")
        blocked = []

        def guard(route):
            if route.request.method in ("GET", "HEAD", "OPTIONS"):
                return route.fallback()
            if urlsplit(route.request.url).netloc == urlsplit(page.url).netloc:
                blocked.append(True)
            return route.abort()

        page.route("**/*", guard)
        try:
            if not field.is_visible():
                action.click(timeout=TIMEOUT)
            field.fill("+7" + reserve, timeout=TIMEOUT)
            field.blur(timeout=TIMEOUT)
            require(number(field.input_value()) == reserve and shown(main) == primary, "phone_pair_mismatch")
            require(action.inner_text().strip().lower() == "сохранить"
                    and action.evaluate("b => b.type !== 'submit' || !b.form"), "unexpected_save_control")
            action.click(timeout=TIMEOUT)
            field.wait_for(state="hidden", timeout=TIMEOUT)
            if state == "A":
                page.locator('[data-testid=mts-thanks-confirmation][data-state=B]').wait_for(timeout=TIMEOUT)
            else:
                require(shown(row) == reserve and shown(main) == primary, "saved_pair_mismatch")
        finally:
            page.unroute("**/*", guard)
        require(not blocked, "unexpected_write")
        return {"status": "incomplete", "step": "ui", "reason": "no_server_confirmation",
                "ui_checked": True, "posts": 0}

    # GPON can return a home confirmation without an offer ID. In this case
    # only the intercepted local UI transition is checked, once per live request.
    if not application:
        if getattr(page, "_gpon_checked_request", None) is receipt[1]:
            return {"status": "incomplete", "step": "ui", "reason": "no_server_confirmation"}
        page._gpon_checked_request = receipt[1]
        return update()
    return once("mts_gpon_ab", application, update)


def check_next(page, uuid, primary, reserve):
    """RTK Next keeps the receipt and phone history in this tab, without a WP state GET."""
    report = {"status": "failed", "step": "history"}

    def history(saved):
        result = page.evaluate("JSON.parse(sessionStorage.getItem('rtk-result'))") or {}
        state = result.get("phones") or {}
        require(result.get("kind") == "flat" and state.get("uuid") == uuid, "unconfirmed_application")
        require(number(state.get("original")) == primary and state.get("primary") == [], "primary_changed")
        require(not state.get("unsent") and state.get("reserve") == (["+7" + reserve] if saved else []),
                "reserve_history_mismatch")

    try:
        require(page.url.split("?")[0].rstrip("/") == rtk_next.THANKS, "unexpected_thanks")
        block = page.get_by_test_id("rtk-thanks").get_by_test_id("rtk-phones")
        block.wait_for(timeout=TIMEOUT)
        main = block.get_by_test_id("rtk-phone-primary").get_by_test_id("rtk-phone-input")
        row = block.get_by_test_id("rtk-phone-reserve")
        field = row.get_by_test_id("rtk-phone-input")
        action = row.get_by_test_id("rtk-phone-action")
        history(False)
        require(number(main.input_value(timeout=TIMEOUT)) == primary, "primary_mismatch")
        require(not field.input_value(timeout=TIMEOUT) and not field.is_editable(), "reserve_already_filled")
        report["step"] = "input"
        action.click(timeout=TIMEOUT)
        field.fill("+7" + reserve, timeout=TIMEOUT)
        field.blur()
        require(number(field.input_value()) == reserve and number(main.input_value()) == primary,
                "phone_pair_mismatch")
        report["step"] = "save"
        save_once(page, action, rtk_next.CHANGE, uuid, primary, reserve, report)
        report["step"] = "readback"
        history(True)
        require(number(main.input_value()) == primary and number(field.input_value()) == reserve
                and not field.is_editable() and not block.get_by_test_id("rtk-phone-failed").count(),
                "saved_pair_mismatch")
        report["status"] = "passed"
    except CheckError as exc:
        report["reason"] = str(exc)
    except Exception as exc:
        report["reason"] = type(exc).__name__
    return report


def run_check(page, scope, primary, reserve, started, root, application, service):
    report = {"status": "failed", "step": "application"}
    try:
        block = page.locator(BLOCK)
        require(current_application(page, scope, started, primary, service) == application, "application_changed")
        phone_api = root + "wp-json/" + BRANDS[scope] + "/v1/thanks-phone/"
        report["step"] = "history"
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
