"""Phone templates and non-submitting overlays for the desktop phone suite."""
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

from ui_checks import links
from ui_checks.config import phones
from validation.config import PHONE, INVALID_PHONE


@pytest.mark.parametrize("scope,url,attrs", [
    ("t2", "https://t2-ru.online/", 'class="header__phone phone-msk"'),
])
def test_footer_is_a_primary_contact_only_on_configured_templates(page, monkeypatch, scope, url, attrs):
    case = next(c for c in phones(scope) if c.url == url)
    assert case.form == "footer"
    source = {"read_at": "fixture", "rules": [
        dict(row=1, domain=urlsplit(url).hostname, variant="", traffic="", geo="", raw=PHONE)]}
    monkeypatch.setattr(links, "TRACKING_WAIT_MS", 10)
    markup = f'<footer><a {attrs} href="tel:{PHONE}">{PHONE}</a></footer>'
    page.set_content(markup)
    data = {}
    links.check_links(page, SimpleNamespace(text=lambda: markup), case, None, data, source)
    assert data["primary_block"] == "footer" and data["layout_rows"] == [1]
    assert data["observed"][0]["ui_ok"] and not data["missing_blocks"]
    wrong = markup.replace(PHONE, INVALID_PHONE)
    with pytest.raises(AssertionError):
        links.check_links(page, SimpleNamespace(text=lambda: wrong), case, None, {}, source)
    assert all(c.form == "header" for c in phones("beeline") if c.action == "number")


@pytest.mark.parametrize("outer,control", [
    ("popup-select-region", 'id="yesButton" class="popup__close"'),
    ("cookieCloud", 'id="cookieAccept"'),
])
def test_late_overlay_closed_before_trial_without_phone_click(page, monkeypatch, outer, control):
    monkeypatch.setattr(links, "TRACKING_WAIT_MS", 100)
    page.set_content(f"""<header><a class=PHONE href="tel:{PHONE}"
        onclick="window.called=true;return false">{PHONE}</a></header>
        <div hidden id="{outer}" style="position:fixed;inset:0;background:white">
        <button type=button {control} onclick="this.parentNode.hidden=true">Закрыть</button></div>
        <script>setTimeout(()=>document.querySelector('div').hidden=false,20)</script>""")
    result = links.current(page, "WordPress", {"header": PHONE})
    assert result[0]["ui_ok"] and not page.evaluate("window.called")
    assert not page.locator("#" + outer).is_visible()


@pytest.mark.parametrize("profile,link,control", [
    ("GPON Next", "mts-header-phone", "mts-city-selector-accept"),
    ("GPON Next", "mts-header-phone", "cookie-ok-button"),
    ("RTK Next", "rtk-phone-connect", "rtk-city-yes"),
    ("RTK Next", "rtk-phone-connect", "rtk-cookie-accept"),
])
def test_next_dialog_during_tracking(page, monkeypatch, profile, link, control):
    monkeypatch.setattr(links, "TRACKING_WAIT_MS", 100)
    page.set_content(f"""<header><a data-testid="{link}" href="tel:{PHONE}"
        onclick="window.called=true;return false">{PHONE}</a></header>
        <aside hidden style="position:fixed;inset:0;background:white">
        <button data-testid="{control}" type=button onclick="this.parentNode.hidden=true">Принять</button>
        </aside><script>setTimeout(()=>document.querySelector('aside').hidden=false,20)</script>""")
    result = links.current(page, profile, {"header": PHONE})
    assert result[0]["ui_ok"] and not page.evaluate("window.called")
    assert not page.locator("aside").is_visible()
