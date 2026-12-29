"""Shared trigger classification and form boundaries for the brand scenarios."""
from collections import Counter
import re

from playwright.sync_api import Error, expect

MOBILE = ".open-popup-mobile,.button-mobile-application,.button-mobile,.mobile_connection_address_button"
CARD = ".connection_address_card_button"
ONLINE_CARD = ".TariffCard button[data-modal-open='address'],.TariffCard button.Button--action"
ONLINE_MODAL = ".Backdrop.is-open .AddressModal form[data-address-form]"
LEGACY_CARD_FORM = (
    "form:has(.connection_address_phone):has(.connection_address_button_send)"
    ":not(:has(.mobile_connection_address_button_send))"
)
NEXT_CARD = "[data-testid='mts-tariff-card-connect']"
NEXT_PLACEMENTS = {
    "mts-tariff-card-connect": "tariff-card",
    "mts-tariffs-address-button": "tariffs-address",
    "mts-floating-quick-connect": "floating-quick-connect",
    "mts-footer-address-check": "page-action",
    "mts-promo-cta": "promo",
}
NEXT_DIALOG = "[role=dialog]:has([data-testid='mts-address-phone-input'])"
UNDECIDED = {
    "street": "input[name='AddresStreet'], input.undecided_address_street",
    "house": "input[name='AddresHouse'], input.undecided_address_house:not([type=tel]):not([name=Phone])",
    "phone": "input[type=tel][name=Phone], input.undecided_address_phone",
    "submit": ".undecided_address_button_send",
    "no_house": False,
    "no_suggest": False,
}


def inline_address_form(page):
    """Choose one visible address form, never a wrapper shared by several forms."""
    return page.locator(
        "form:has(.checkaddress_address_phone:visible)"
        ":has(.checkaddress_address_street:visible)"
        ":has(.checkaddress_address_button_send:visible)"
        ":not(:has(.undecided_address_button_send))"
    ).filter(visible=True).first


def address_ready(button, phone_value):
    """Check the control belonging to this submit, including the CF7 payload."""
    try:
        button.click(trial=True, timeout=5000)
        return button.evaluate(r"""(button, expected) => {
            const form = button.form || button.closest('form');
            if (!form) return false;
            const phones = [...form.querySelectorAll('input[type=tel],input[name=Phone],input[data-testid=mts-address-phone-input]')]
                .filter(el => !el.disabled && el.getClientRects().length);
            if (phones.length !== 1) return false;
            const phone = phones[0];
            const matches = value => String(value).replace(/\D/g, '').endsWith(expected);
            if (phone.form !== form || !matches(phone.value)) return false;
            if (!form.classList.contains('wpcf7-form')) return true;
            const values = new FormData(form).getAll(phone.name);
            return values.length === 1 && matches(values[0]);
        }""", phone_value)
    except Error:
        return False


def undecided_form(page):
    """Never borrow a field or submit button from checkaddress."""
    form = page.locator("form:has(.undecided_address_button_send)").filter(visible=True)
    if form.count() != 1 or form.locator(".checkaddress_address_button_send").count():
        return None
    for key in ("street", "house", "phone", "submit"):
        control = form.locator(UNDECIDED[key])
        if control.count() != 1 or not control.is_visible():
            return None
    return form


def card_selector(page):
    if getattr(page, "_use_mts_next_locators", False):
        return NEXT_CARD
    if getattr(page, "_use_mts_online_locators", False):
        return ONLINE_CARD
    return CARD


def desktop(selector):
    return f":is({selector}):not(:is({MOBILE}))"


def collect(driver, page, allowed, generic, dedupe):
    """Classify each DOM node once. A card opens connection, but has its own entry kind."""
    next_site = getattr(page, "_use_mts_next_locators", False)
    online = getattr(page, "_use_mts_online_locators", False)
    rules = [("connection_card", card_selector(page))]
    if next_site:
        rules.extend(driver.MTS_NEXT_POPUP_BUTTONS.items())
    elif online:
        rules.extend((hint, css) for css, hint in driver.MTS_ONLINE_POPUP_BUTTON_GROUPS)
    rules.extend((hint, css) for hint, css in driver.POPUP_BUTTON_CLASSES.items()
                 if hint not in {"connection_card", "business", "undecided"})
    # Take one snapshot so the generic text pass cannot claim a card first.
    nodes = page.locator("button," + ",".join(css for _, css in rules)).evaluate_all(
        """(els, {rules, mobile, nextSite}) => {
            const buttons = [...document.querySelectorAll('button')];
            const result = [];
            for (const el of els) {
                if (el.closest(mobile) || el.closest('.checkaddress-undecided')) continue;
                const [kind, css] = rules.find(([, s]) => el.matches(s)) || ['generic', 'button'];
                if (kind === 'generic' && el.closest('form')) continue;
                const rect = el.getBoundingClientRect();
                if (!rect.width || !rect.height || getComputedStyle(el).visibility === 'hidden'
                    || el.matches(':disabled,[aria-disabled=true]')) continue;
                const specific = nextSite && kind !== 'generic' &&
                    el.dataset.testid ? '[data-testid="' + CSS.escape(el.dataset.testid) + '"]' +
                    (el.dataset.testid === 'mts-promo-cta' ? '[data-cta-kind=button]' : '') : css;
                const matches = document.querySelectorAll(':is(' + specific + '):not(:is(' + mobile + '))');
                result.push({index: buttons.indexOf(el), css: specific, css_nth: [...matches].indexOf(el),
                    trigger_kind: kind,
                    testid: el.dataset.testid, text: (el.innerText || '').trim().toLowerCase()});
            }
            return result;
        }""", {"rules": rules, "mobile": MOBILE, "nextSite": next_site})
    result = []
    counts = Counter()
    for node in nodes:
        kind, text = node["trigger_kind"], node["text"]
        hint = "connection" if kind == "connection_card" else kind
        if kind == "generic":
            if not generic or next_site or not any(k in text for k in driver.POPUP_OPEN_KEYWORDS):
                continue
            if any(k in text for k in driver.POPUP_SKIP_KEYWORDS):
                continue
            if driver._is_mts_internet_runtime_url(page.url) and (
                text == driver.MTS_INTERNET_SKIP_BUTTON_TEXT
                or any(k in text for k in driver.MTS_INTERNET_SKIP_BUTTON_KEYWORDS)
            ):
                continue
            hint = None
        elif allowed is not None and hint not in allowed:
            continue
        if next_site:
            placement = NEXT_PLACEMENTS.get(node.get("testid"))
            if not placement:
                continue
            node["placement"] = placement
        if (kind == "generic" or dedupe) and not (next_site or online):
            counts[kind, text] += 1
            if counts[kind, text] > driver.POPUP_MAX_BUTTONS_PER_TEXT:
                continue
        node["form_hint"] = hint
        result.append(node)
    return result


def locate(page, entry):
    """Re-resolve by selector and ordinal within the same selector after navigation."""
    if entry.get("rtk_card"):
        from scenarios.rtk_next import card_button
        return card_button(page, entry)
    if entry.get("beeline_card"):
        button = page.locator(entry["css"]).nth(entry["css_nth"])
        expect(button).to_have_text(re.compile("^подключить$", re.I), timeout=5000)
        if button.evaluate("(el, css) => !!el.closest(css)", MOBILE):
            raise RuntimeError("Mobile entry after navigation")
        return button
    css = entry.get("css")
    if css:
        button = page.locator(desktop(css)).nth(entry.get("css_nth", 0))
        if button.evaluate("(el, css) => !!el.closest(css)", MOBILE):
            raise RuntimeError("Mobile entry after navigation")
        return button
    return page.locator(desktop("button")).filter(has_text=entry.get("text", "")).first


def click(page, button, entry):
    if entry.get("rtk_card"):
        return button.click(timeout=7000)
    if entry.get("beeline_card"):
        from scenarios.beeline_next import click_card
        return click_card(page, button, entry)
    if entry.get("placement") == "floating-quick-connect":
        page.evaluate("window.scrollTo(0, window.innerHeight * 1.35)")
    if entry.get("placement") and page.locator(NEXT_DIALOG).filter(visible=True).count():
        raise RuntimeError("Address dialog was already open")
    if entry.get("trigger_kind") == "connection_card":
        if not entry.get("placement"):
            selector = ONLINE_MODAL if getattr(page, "_use_mts_online_locators", False) else LEGACY_CARD_FORM
            if page.locator(selector).filter(visible=True).count():
                raise RuntimeError("Connection form was already open before the card click")
        if entry.get("placement") == "tariff-card":
            entry["tariff"] = button.evaluate("""el => {
                const card = el.closest('[data-testid="mts-tariff-card"]');
                const title = card?.querySelector('h2,h3,h4,[data-testid*=title]');
                const speed = card?.querySelector('[data-testid="mts-tariff-card-speed-option"][aria-pressed=true]');
                return [title?.innerText.trim(), speed?.innerText.trim()].filter(Boolean);
            }""")
        if getattr(page, "_use_mts_online_locators", False):
            entry["title"] = button.get_attribute("data-modal-title")
    button.scroll_into_view_if_needed()
    if entry.get("placement") or entry.get("trigger_kind") == "connection_card":
        button.click(timeout=7000)
    else:
        button.click(force=True)


def next_form(page, placement, timeout_ms):
    """Inline and dialog inputs share test IDs. A missing dialog must never select the page underneath."""
    selector = f'[data-form-placement="{placement}"] form'
    if placement not in {"home-primary", "home-secondary"}:
        selector = f"{NEXT_DIALOG} {selector}"
    return visible_form(page, selector, timeout_ms)


def visible_form(page, selector, timeout_ms):
    form = page.locator(selector).filter(visible=True)
    try:
        form.first.wait_for(state="visible", timeout=timeout_ms)
    except Error:
        return None
    return form if form.count() == 1 else None


def wait_for_entry(driver, page, entry, form_hint, timeout_ms=10_000):
    if entry.get("rtk_card"):
        from scenarios.rtk_next import TARIFF
        form = visible_form(page, TARIFF, timeout_ms)
        return ("connection", form) if form is not None else (None, None)
    if entry.get("beeline_card"):
        from scenarios.beeline_next import DIALOG, ADDRESS
        form = visible_form(page, f"{DIALOG} {ADDRESS}", timeout_ms)
        if form is not None and entry.get("title"):
            expect(page.locator(DIALOG).filter(visible=True)).to_contain_text(
                entry["title"], use_inner_text=True, timeout=timeout_ms)
        return ("connection", form) if form is not None else (None, None)
    if entry.get("placement"):
        form = next_form(page, entry["placement"], timeout_ms)
        if form is not None and entry.get("tariff"):
            dialog = page.locator(NEXT_DIALOG).filter(visible=True)
            if dialog.count() != 1:
                return None, None
            # The dialog shell may become visible before the tariff title is rendered.
            tokens = [r"\s+".join(map(re.escape, value.split())) for value in entry["tariff"]]
            title = re.compile(r"^[^\n]*?" + r"[^\n]*?".join(
                rf"(?<!\w){token}(?!\w)" for token in tokens), re.I)
            try:
                expect(dialog).to_contain_text(title, use_inner_text=True, timeout=timeout_ms)
            except AssertionError:
                return None, None
    elif entry.get("trigger_kind") == "connection_card" and getattr(page, "_use_mts_online_locators", False):
        form = visible_form(page, ONLINE_MODAL, timeout_ms)
        if form is not None and entry.get("title"):
            try:
                expect(form.locator("xpath=parent::*")).to_contain_text(entry["title"], timeout=timeout_ms)
            except AssertionError:
                return None, None
    elif entry.get("trigger_kind") == "connection_card":
        form = visible_form(page, LEGACY_CARD_FORM, timeout_ms)
    else:
        return driver.wait_for_popup_with_fields(page, timeout_ms=timeout_ms, form_hint=form_hint)
    if form is None:
        return None, None
    if not entry.get("placement") and not getattr(page, "_use_mts_online_locators", False):
        return form_hint, form
    cfg = driver.form_config_for_page(page, form_hint)
    try:
        for key in ("street", "house", "phone", "submit"):
            expect(form.locator(cfg[key])).to_be_visible(timeout=timeout_ms)
    except (AssertionError, Error):
        return None, None
    return form_hint, form


def fill_next(driver, page, form):
    """Follow the address widget's state transitions inside this form only."""
    cfg = driver.MTS_NEXT_CHECKADDRESS_CONFIG
    try:
        for key, value in (("street", driver._street_value_for_url(page)), ("house", "1")):
            field = form.locator(cfg[key])
            expect(field).to_be_enabled(timeout=driver.HOUSE_ENABLE_TIMEOUT_MS)
            field.click()
            field.fill(value)
            option = form.locator(f'[data-testid="mts-address-{key}-suggestion"]').filter(visible=True).first
            option.click(timeout=max(4000, driver.browser_timeout(
                page, driver.SUGGEST_TIMEOUT_MS, driver.FIREFOX_SUGGEST_TIMEOUT_MS)))
        phone = form.locator(cfg["phone"])
        phone.click()
        phone.press_sequentially(driver.PHONE_TEST_VALUE, delay=driver.browser_timeout(
            page, driver.PHONE_INPUT_DELAY_MS, driver.FIREFOX_PHONE_INPUT_DELAY_MS))
        phone.blur()
        if not re.sub(r"\D", "", phone.input_value()).endswith(driver.PHONE_TEST_VALUE):
            return False
        submit = form.locator(cfg["submit"])
        expect(submit).to_be_enabled(timeout=driver.HOUSE_ENABLE_TIMEOUT_MS)
        submit.click(trial=True, timeout=driver.HOUSE_ENABLE_TIMEOUT_MS)
        return True
    except (Error, AssertionError) as exc:
        print(f"[MTS Next] Address form not ready ({type(exc).__name__})")
        return False


def is_new_theme(page):
    return bool(getattr(page, "_use_mts_next_locators", False) or
                getattr(page, "_use_mts_online_locators", False))


def dismiss_next_banners(page):
    for selector in ("[data-testid=cookie-ok-button]", "[data-testid=mts-city-selector-accept]"):
        button = page.locator(selector).filter(visible=True)
        if button.count() == 1:
            button.click(timeout=3000)


def close_next(page):
    dialog = page.locator(NEXT_DIALOG).filter(visible=True)
    if dialog.count() == 1:
        dialog.locator("[data-testid=mts-overlay-close]").click()
        expect(dialog).to_have_count(0)


def card_presence(driver, page):
    buttons = driver.collect_popup_buttons(page, allowed_form_hints={"connection"},
                                           include_generic_buttons=False)
    entry = next((b for b in buttons if b["trigger_kind"] == "connection_card"), None)
    if not entry:
        return False, "no desktop connection_card trigger"
    try:
        click(page, locate(page, entry), entry)
        _, form = wait_for_entry(driver, page, entry, "connection", driver.popup_wait_timeout_ms(page))
        if form is None or not driver._presence_container_has_required_fields(form, "connection", page):
            return False, "connection_card did not open a complete form"
        return True, "connection_card opened"
    except (Error, AssertionError, RuntimeError) as exc:
        return False, f"connection_card: {type(exc).__name__}"
    finally:
        driver.close_popup_or_page(page)
