"""RTK Next desktop adapter. Only the existing brand sender opens these forms."""
from urllib.parse import urlsplit

from playwright.sync_api import Error, expect

from scenarios import form_entries as entries

ROOT = "https://rtk-home.ru/"
THANKS = ROOT + "tilda/form1/submitted"
ORDER = ROOT + "api/orders"
CHANGE = ORDER + "/phone-change"
HOME = 'form[data-testid="rtk-home-first-form"]'
DIALOG = 'dialog[data-testid="rtk-dialog-tariff"]'
TARIFF = DIALOG + ' form[data-testid="rtk-popup-tariff"]'
CARD = '[data-testid^="rtk-card-"] [data-testid="rtk-tariff-connect"]'


def active(page):
    return getattr(page, "_rtk_next", False) is True


def detect(page):
    """Use the document the proxy assigned. Never switch themes mid-scenario."""
    if urlsplit(page.url).hostname != "rtk-home.ru":
        if active(page):
            raise RuntimeError("RTK Next: неожиданный домен после перехода")
        return
    modern = page.get_by_test_id("rtk-root").count() == 1
    if hasattr(page, "_rtk_next") and active(page) != modern:
        raise RuntimeError("RTK: версия страницы изменилась в ходе сценария")
    page._rtk_next = modern
    if modern:
        # The server renders enabled inputs before React attaches handlers.
        page.wait_for_function("""selector => {
            const tab = document.querySelector(selector + ' [data-testid=rtk-tab-flat]');
            return typeof tab?.onclick === 'function';
        }""", arg=HOME, timeout=10000)


def banners(page):
    for key in ("rtk-cookie-accept", "rtk-city-yes"):
        button = page.get_by_test_id(key).filter(visible=True)
        if button.count():
            button.click(timeout=4000)


def cards(page):
    # Keep the selected tariff identity across re-navigation. No second CTA
    # on a missing confirmation and no substitution by the mobile offer.
    button = page.locator(CARD).filter(visible=True).first
    if not button.count():
        return []
    card = button.evaluate("b => b.closest('[data-testid^=rtk-card-]').dataset.testid")
    if not card.removeprefix("rtk-card-").isdigit():
        return []
    return [dict(trigger_kind="connection_card", form_hint="connection",
                 text="Подключить", rtk_card=card)]


def card_button(page, entry):
    if not active(page) or page.locator(DIALOG).is_visible():
        raise RuntimeError("RTK: карточка недоступна или диалог уже открыт")
    return page.get_by_test_id(entry["rtk_card"]).get_by_test_id("rtk-tariff-connect").filter(visible=True)


def fill(driver, page, form, form_type):
    try:
        if form_type == "checkaddress":
            flat = form.get_by_test_id("rtk-tab-flat")
            if flat.get_attribute("aria-pressed") != "true":
                flat.click(timeout=3500)
            expect(flat).to_have_attribute("aria-pressed", "true")
        for key, value in (("street", driver._street_value_for_url(page)), ("house", "1")):
            field = form.get_by_test_id("rtk-" + key + "-input")
            field.fill(value, timeout=5000)
            choices = form.get_by_test_id("rtk-" + key + "-list")
            choices.get_by_test_id("rtk-suggestion").filter(visible=True).first.click(timeout=8000)
            expect(field).not_to_have_value("")
        phone = form.get_by_test_id("rtk-phone-input")
        phone.fill("+7" + driver.PHONE_TEST_VALUE, timeout=5000)
        phone.blur()
        return entries.address_ready(form.get_by_test_id("rtk-submit"), driver.PHONE_TEST_VALUE)
    except (Error, AssertionError):
        return False


def submit(page, button, form_type, primary, timeout):
    """Correlate one guarded click with its own /api/orders response."""
    if not entries.address_ready(button, primary):
        return False
    sent = []
    blocked = []
    page._rtk_receipt = None

    def guard(route):
        req = route.request
        if req.method != "POST":
            return route.fallback()
        try:
            data = req.post_data_json
            valid = (not sent and req.url == ORDER and data.get("attempt_id")
                     and data.get("Phone") == "7" + primary
                     and data.get("Place") == "В квартиру" and data.get("house_id")
                     and bool(data.get("tariff_id")) == (form_type == "connection"))
        except (Error, ValueError, AttributeError):
            valid = False
        if not valid:
            blocked.append(True)
            return route.abort()
        sent.append(req)
        return route.fallback()

    page.route(ORDER, guard)
    try:
        with page.expect_response(lambda r: bool(sent) and r.request == sent[0], timeout=timeout) as reply:
            button.click(timeout=5000)
        response = reply.value
        if not response.ok:
            return False
        body = response.json()
        if body.get("success") is not True:
            return False
        page.wait_for_url(lambda u: u.split("?")[0].rstrip("/") == THANKS, timeout=timeout)
        page.get_by_test_id("rtk-thanks-result").wait_for(timeout=8000)
        if blocked:
            return False
        if form_type == "checkaddress":
            page._rtk_receipt = (body.get("rtkUuid"), body.get("rtkFirst"))
        return True
    except (Error, ValueError, AttributeError):
        return False
    finally:
        page.unroute(ORDER, guard)
