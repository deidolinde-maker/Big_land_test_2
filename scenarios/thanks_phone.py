"""CL-035: update one existing WordPress application through its Thanks UI."""
import json
import os
import re
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import Error, TimeoutError as PlaywrightTimeoutError

from scenarios import rtk_next, theme_coverage

# Exact brand roots only. These pages share the data-phone-* contract.
PILOT = {
    "rtk": ("https://rtk-ru.online/", "tilda/form1/submitted"),
    "beeline": ("https://beeline-ru.online/", "thanks"),
    "mts": ("https://mts-home.online/", "tilda/form1/submitted"),
}
RESERVE_PHONE = "9999999999"
TIMEOUT = 8000
BLOCK = "[data-thanks-phone-history]:visible"


def selected(scope, cfg):
    return (scope in PILOT and cfg.get("_brand_scope") == scope
            and cfg.get("base_url") == PILOT[scope][0])


def next_candidate(scope, cfg):
    return scope == cfg.get("_brand_scope") == "rtk" and cfg.get("base_url") == rtk_next.ROOT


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


def claim(scope):
    # All seven scheduled builds share this directory. Never release on timeout:
    # an update may already have reached the server.
    env = os.getenv("TEST_ENV", "local").lower()
    require(env in {"local", "prod", "stage"}, "invalid_environment")
    root = os.getenv("THANKS_RESERVE_DIR")
    if env == "local" and not root:
        root = Path(__file__).resolve().parents[1] / "tmp" / "reserve-phone"
    require(root, "daily_directory_missing")
    folder = Path(root) / env / theme_coverage.now().date().isoformat()
    folder.mkdir(parents=True, exist_ok=True)
    slot = folder / (scope + ".json")
    try:
        slot.touch(exist_ok=False)
    except FileExistsError:
        return slot, False
    return slot, True


def current_application(page, scope, started, primary):
    # Only read the landing's own context. No fabricated order IDs or storage writes.
    seed = page.evaluate("""scope => {
        const s = JSON.parse(localStorage.getItem(scope + '_thanks_phone_seed_v1'));
        const h = JSON.parse(localStorage.getItem(scope + '_thanks_phone_history_v1'));
        if (!s || !h || !s.token || s.token !== h.activeId) return null;
        const context = h.contexts?.[h.activeId];
        return {id:h.activeId, ts:s.ts, phone:s.phone, segment:s.segment,
                linked:context?.linked, prior:context?.events?.length};
    }""", scope)
    require(seed and (seed.get("ts") or 0) >= started, "missing_or_stale_application")
    require(number(seed.get("phone")) == primary, "different_application_phone")
    require(seed.get("segment") == "apartment", "unexpected_service")
    require(seed.get("linked") and seed.get("prior") == 0, "not_fresh_linked_application")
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
    modern = endpoint == rtk_next.CHANGE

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

    page.route("**/*", guard)
    try:
        with page.expect_response(lambda r: bool(accepted) and r.request == accepted[0][0],
                                  timeout=TIMEOUT) as response:
            button.click(timeout=TIMEOUT)
        reply = response.value
        report["http"] = reply.status
        if modern:
            require(reply.status == 204, "update_rejected")
            page.get_by_test_id("rtk-phone-reserve").locator(
                '[data-testid=rtk-phone-label][data-saved=true]').wait_for(timeout=TIMEOUT)
            return
        require(reply.ok, "update_rejected")
        check_state(reply.json(), application, accepted[0][1], primary, reserve)
        page.wait_for_function("""block => {
            const row = block.querySelector('[data-phone-row=reserve]');
            const value = row.querySelector('[data-phone-display]');
            return !row.classList.contains('is-loading') && value && value.getClientRects().length;
        }""", arg=page.locator(BLOCK).element_handle(timeout=1500), timeout=TIMEOUT)
    finally:
        if modern:
            # Next can retry a 503 in the background. No second change on this page.
            page.route(rtk_next.CHANGE, lambda route: route.abort())
        page.unroute("**/*", guard)
        report["posts"] = len(accepted)
        if blocked:
            raise CheckError(blocked[0])


def check(page, scope, test_phone, started):
    """Always return sanitized evidence so the existing Thanks return still runs."""
    report = {"status": "failed", "step": "configuration"}
    try:
        primary, reserve = number(test_phone), number(RESERVE_PHONE)
        require(primary and reserve and primary != reserve, "invalid_test_phones")
        modern = scope == "rtk" and rtk_next.active(page)
        if modern:
            receipt = getattr(page, "_rtk_receipt", None)
            require(receipt and isinstance(receipt[0], str) and receipt[0]
                    and isinstance(receipt[1], bool), "missing_rtk_receipt")
            if not receipt[1]:
                return {"status": "skipped", "reason": "not_first_application"}
        slot, acquired = claim(scope)
        if not acquired:
            previous = json.loads(slot.read_text(encoding="utf-8") or "{}")
            # A skipped save must never look like recovery of an earlier failure.
            require(previous.get("status") == "passed", "daily_attempt_not_confirmed")
            return {"status": "skipped", "reason": "already_attempted_today"}
        if modern:
            report.update(check_next(page, receipt[0], primary, reserve))
        else:
            report.update(run_check(page, scope, primary, reserve, started))
        theme_coverage.write_json(slot, report)
    except CheckError as exc:
        report.update(status="failed", reason=str(exc))
    except Exception as exc:
        report.update(status="failed", reason=type(exc).__name__)
    return report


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


def run_check(page, scope, primary, reserve, started):
    report = {"status": "failed", "step": "thanks"}
    try:
        root, path = PILOT[scope]
        page.wait_for_url(lambda url: url.split("?")[0].split("#")[0].rstrip("/") == root + path,
                          wait_until="domcontentloaded", timeout=TIMEOUT)
        block = page.locator(BLOCK)
        block.wait_for(timeout=TIMEOUT)
        report["step"] = "application"
        application = current_application(page, scope, started, primary)
        phone_api = root + "wp-json/" + scope + "/v1/thanks-phone/"
        report["step"] = "history"
        wait_for_history(page, phone_api + "state", application)
        require(current_application(page, scope, started, primary) == application, "application_changed")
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
