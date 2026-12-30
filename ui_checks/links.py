import re
from urllib.parse import urlsplit

import allure
from playwright.sync_api import TimeoutError as PlaywrightTimeout, expect

from landing_checks.runtime import Incomplete
from landing_checks.visibility import center_in_view, obstruction
from scenarios import beeline_next, form_entries, rtk_next
from ui_checks.config import REGIONAL
from ui_checks.reference import layout_numbers, normalize
from ui_checks.variants import signals

# Connection lines only. Support and legal contact numbers are not layout references.
SELECTORS = {
    "RTK Next": "header a[data-testid=rtk-phone-connect], footer a[data-testid=rtk-phone-connect]",
    "WordPress": "header a.PHONE, footer a.PHONE",
    "Next": "header a:has([class*='phone-label']), footer a:has([class*='phone-label'])",
    "T2": "footer a.header__phone.phone-msk:not(p a)",
    "GPON Next": "header a[data-testid=mts-header-phone], footer a[data-testid=mts-footer-phone]",
    "MTS new": "header a.header__contact[data-ct-phone], footer a.footer__contact[data-ct-phone]",
}
TRACKING_WAIT_MS = 5000
LOAD_TIMEOUT_MS = 35000
READ = r"""el => {
    const node = el.querySelector('[data-testid=rtk-connect-number], [class*=phone-number], [data-ct-phone-text], [data-testid*=phone-number]') || el;
    let text = (el.isConnected ? node.innerText : node.textContent).trim();
    if (el.matches('[data-testid=mts-header-phone], [data-testid=mts-footer-phone]')) {
        // Some GPON links wrap the connection caption and number together.
        text = text.replace(/^(?:подключить интернет|подключение|для подключения)\s*|\s*(?:подключить интернет|подключение|для подключения)$/iu, '').trim();
    }
    const visible = node.isConnected && node.checkVisibility({checkOpacity:true, checkVisibilityCSS:true})
        && node.getClientRects().length > 0;
    return {text, visible, href: el.getAttribute('href') || '', block: el.closest('footer') ? 'footer' : 'header'};
}"""


def original(page, html, scope, primary="header"):
    # Inert template: no script execution, navigation, images or second theme request.
    return page.evaluate("""([html, selectors, scope, primary]) => {
        const template = document.createElement("template");
        template.innerHTML = html;
        const root = template.content;
        const profile = scope === 't2' ? 'T2' :
            scope === 'rtk' && root.querySelector('[data-testid=rtk-root]') ? 'RTK Next' :
            root.querySelector('header a[data-testid=mts-header-phone]') ? 'GPON Next' :
            root.querySelector('header a.header__contact[data-ct-phone]') ? 'MTS new' :
            root.querySelector(primary + ' a.PHONE') ? 'WordPress' :
            root.querySelector('header [class*=phone-label]') ? 'Next' : 'unknown';
        const read = """ + READ + """;
        const links = profile === 'unknown' ? [] : [...root.querySelectorAll(selectors[profile])]
            .filter(a => profile !== 'Next' || /подключ/i.test(a.textContent)).map(read);
        const engines = [];
        if (root.querySelector('script[src*="/_next/"],link[href*="/_next/"]')) engines.push("Next");
        if (root.querySelector('form.wpcf7-form,[src*="/wp-content/"],[href*="/wp-content/"]'))
            engines.push("WordPress");
        const scripts = [...root.querySelectorAll('script:not([src])')].map(s => s.textContent)
            .filter(s => /mtsMonoTarif|site[_-]?version/i.test(s));
        return {profile, links, engines, scripts};
    }""", [html, SELECTORS, scope, primary])


def digits(value):
    try:
        return normalize(value)
    except ValueError:
        return None


def masked(number):
    return "…" + number[-4:] if number else None


def pair(link):
    href = link["href"]
    return digits(link["text"]), digits(href[4:]) if href.lower().startswith("tel:") else None


def compare(link, expected=None):
    number, target = pair(link)
    result = {"block": link["block"], "consistent": bool(number and target == number),
              "text": masked(number), "tel": masked(target)}
    if expected:
        allowed = (expected,) if isinstance(expected, str) else expected
        result.update(text_matches=number in allowed, tel_matches=target in allowed)
    return result


def baselines(links):
    # Desktop and mobile may repeat a number. Do not silently pick the first
    # when two different lines appear in the same block of the source HTML.
    groups = {}
    for link in links:
        number, target = pair(link)
        groups.setdefault(link["block"], set()).add(number if number == target else None)
    return {block: next(iter(values)) if len(values) == 1 else None
            for block, values in groups.items()}


def observation(link, baseline):
    result = compare(link)
    number, _ = pair(link)
    expected = baseline.get(link["block"])
    if not result["consistent"]:
        status = "invalid"
    elif not expected:
        status = "unknown"
    elif number == expected:
        status = "unchanged"
    else:
        status = "changed"
    result.update(expected_html=masked(expected), change=status,
                  tracking_number=masked(number) if status == "changed" else None)
    return result


def tracking_outcome(data):
    """Keep the visible replacement independent from a vendor or pool attribution."""
    rows = data["observed"]
    if data["missing_blocks"] or not rows or any(not row["ui_ok"] for row in rows):
        return "ui_error"
    if not data["load_complete"] or data["layout_status"] != "matched":
        return "incomplete"
    if any(row["change"] == "unknown" for row in rows):
        return "incomplete"
    if any(row["tracking_confirmed"] for row in rows):
        return "changed"
    return "script_unavailable" if data["uis_script_failed"] else "unchanged"


def report_numbers(data):
    labels = {"changed": "номер изменился", "unchanged": "без подмены",
              "invalid": "ошибка текста или tel", "unknown": "нет однозначного номера в HTML"}
    blocks = {"header": "Шапка", "footer": "Футер"}
    temporary = data.get("reference_source") == "temporary_config"
    source = "Временный эталон из конфигурации" if temporary else "Лист1"
    lines = [f"{source} · {data.get('directory_number') or data.get('layout_gap', 'нет эталона')}"]
    match = "совпадает с временным эталоном" if temporary else "совпадает с таблицей"
    lines.append("Вёрстка · " + {"matched": match, "mismatch": "расхождение",
                                 "incomplete": "проверка неполная"}[data["layout_status"]])
    if data.get("allowed_rows"):
        lines.append("Допустимы " + ", ".join(f"{v} (строка {n})" for v, n in data["allowed_rows"].items()))
        if data.get("matched_variants"):
            lines.append("Номер шапки в HTML совпал с " + ", ".join(data["matched_variants"]))
    if data.get("variant_signal"):
        lines.append(f"{data['variant_source']} = {data['variant_signal']} → вариант {data['variant']}")
    if data.get("row"):
        lines.append(f"Строка {data['row']} · {data['traffic'] or 'без уточнения трафика'}")
    if not data.get("load_complete"):
        lines.append("Страница не завершила загрузку за отведённое время")
    if data.get("uis_script_failed"):
        lines.append("Скрипт app.uiscom.ru не загрузился")
    if data.get("tracking_status") == "script_unavailable":
        lines.append("Подмены не наблюдалось. Работа коллтрекинга не подтверждена")
    if data.get("layout_rows"):
        lines.append(f"Совпадения с D ({blocks[data['primary_block']]}) · строки " +
                     ", ".join(map(str, data["layout_rows"])))
    for row in data["observed"]:
        label = "Коллтрекинг · подмена успешна" if row["tracking_confirmed"] else labels[row["change"]]
        ui = "номер виден, tel совпадает, ссылка доступна" if row["ui_ok"] else "ошибка проверки UI"
        if row.get("obstruction"):
            lines.append(f"{blocks[row['block']]} · поверх ссылки — {row['obstruction']}")
        if row.get("cookie_dismissed"):
            lines.append("Баннер cookies Tilda закрыт кнопкой OK, ссылка проверена повторно")
        if row.get("fragments", 0) > 1:
            lines.append(f"Частей ссылки: {row['fragments']}, перекрыто: {len(row['blocked_fragments'])}")
        if row.get("click_error"):
            ui = row["click_error"]
        lines.append(f"{blocks[row['block']]} · HTML {row['expected_html'] or '—'} → "
                     f"DOM {row['text'] or '—'} (tel {row['tel'] or '—'}) · {label} · {ui}")
    for block in data["missing_blocks"]:
        lines.append(f"{blocks[block]} · нет видимой ссылки в UI")
    allure.attach("\n".join(lines), "Номера вёрстки и коллтрекинг", allure.attachment_type.TEXT)


def dismiss_tilda_cookie(page):
    # Only the visible cookie notice. An unrelated dialog or CTA is not consent.
    banner = page.locator(".t886:visible").filter(has_text=re.compile(r"используем cookies", re.I))
    ok = banner.locator(".t886__btn:visible").filter(has_text=re.compile(r"^\s*(OK|ОК)\s*$", re.I))
    if (banner.count() != 1 or ok.count() != 1
            or ok.evaluate("e=>!!e.closest('a,form')")):
        return False
    ok.click(timeout=3000)
    banner.wait_for(state="hidden", timeout=3500)
    return True


def check_click(link):
    info = {}
    try:
        link.scroll_into_view_if_needed(timeout=4000)
        covered = obstruction(link)
        if covered:
            info["obstruction"] = covered
            if covered == "панель Tilda":
                info["cookie_dismissed"] = dismiss_tilda_cookie(link.page)
            center_in_view(link)
        # Trial may scroll or target just the first line. Check every fragment afterwards.
        link.click(trial=True, timeout=4000)
        blocked = obstruction(link, evidence=info)
        if blocked:
            info["click_error"] = "перекрыта" if blocked != "вне окна" else blocked
            info["remaining_obstruction"] = blocked
    except PlaywrightTimeout:
        blocked = obstruction(link, evidence=info)
        info["trial_timeout"] = True
        info["remaining_obstruction"] = blocked
        info["click_error"] = ("вне окна" if blocked == "вне окна" else
                               "перекрыта" if blocked else "тайм-аут проверки ссылки")
    return info


def current(page, profile, baseline=None):
    selector = SELECTORS.get(profile, "header a.PHONE, header a[data-ct-phone], header a[data-testid=mts-header-phone]")
    links = page.locator(selector).filter(visible=True)
    if profile == "Next":
        links = links.filter(has_text=re.compile("подключ", re.I))
    if profile == "unknown" and not links.count():
        raise Incomplete("Не определена ссылка подключения в DOM")
    if baseline is None:
        expect(links.first).to_be_visible(timeout=7000)
    # Re-resolve after load. The tracker may replace the whole anchor.
    page.wait_for_timeout(TRACKING_WAIT_MS if baseline is not None else 1200)
    # Next dialogs can first appear after hydration, during the tracking wait.
    if profile == "RTK Next":
        rtk_next.banners(page)
    elif profile == "GPON Next":
        form_entries.dismiss_next_banners(page)
    # The region selector can appear after load. Close only its own control.
    close = page.locator("#popup-select-region:visible button#yesButton.popup__close:visible")
    if close.count() == 1 and close.evaluate("el => !el.form"):
        close.click(timeout=3500)
        expect(close).to_be_hidden()
    cookie = page.locator("#cookieCloud:visible button#cookieAccept:visible")
    if cookie.count() == 1 and cookie.evaluate("el => !el.form"):
        cookie.click(timeout=3500)
        expect(cookie).to_be_hidden()
    results = []
    for link in links.all():
        evidence = check_click(link)
        clickable = "click_error" not in evidence
        item = link.evaluate(READ)
        row = compare(item) if baseline is None else observation(item, baseline)
        row.update(visible=item["visible"], clickable=clickable,
                   ui_ok=clickable and item["visible"] and row["consistent"])
        row.update(evidence)
        results.append(row)
    if baseline is None:
        assert any(r["block"] == "header" for r in results)
    return results


def change_region(page, guard, data):
    city = page.locator("header #city").filter(visible=True).first
    expect(city).to_have_text("Москва")
    guard.documents.add(REGIONAL.rstrip("/"))
    page.locator(f'a.city-coverage__link:is([href="{REGIONAL}"],[href="{REGIONAL.rstrip("/")}"])').filter(
        visible=True).first.click()
    page.wait_for_url(lambda url: url.rstrip("/") == REGIONAL.rstrip("/"))
    beeline_next.banners(page)
    expect(city).to_have_text(re.compile(r"^(?:Санкт-Петербург|Вы находитесь в Санкт-Петербурге)$"))
    data.update(region_after="Санкт-Петербург", url_after=REGIONAL)


def check_links(page, response, case, guard, data, directory):
    data["stage"] = "layout"
    primary = case.form
    raw = original(page, response.text(), case.scope, primary)
    profile = raw["profile"]
    data["profile"] = profile
    data["primary_block"] = primary
    host = urlsplit(case.url).hostname
    markers = signals(page, case.url, host, raw)
    if profile not in ("RTK Next", "GPON Next"):
        beeline_next.banners(page)
    if case.action == "region":
        data["stage"] = "region"
        page.wait_for_load_state("load", timeout=LOAD_TIMEOUT_MS)
        data["before"] = current(page, profile)
        change_region(page, guard, data)
        page.wait_for_load_state("load", timeout=LOAD_TIMEOUT_MS)
        data["after"] = current(page, profile)
        assert all(x["ui_ok"] for x in data["before"] + data["after"])
        return

    # The sheet or approved configuration supplies the independent reference. HTML is the
    # baseline for DOM changes in this navigation only, even if D is missing.
    baseline = baselines(raw["links"])
    data["expected_html"] = {key: masked(value) for key, value in baseline.items()}
    expected = None
    try:
        expected = layout_numbers(directory, case.url, profile, data, markers)
        data["directory_number"] = " / ".join(masked(n) for n in expected)
    except Incomplete as exc:
        data["layout_gap"] = str(exc)
    # A matching candidate is diagnostic only. Never select the expected D by its own value.
    data["layout_rows"] = [rule["row"] for rule in directory.get("rules", [])
                           if rule["row"] in data.get("rows", []) and baseline.get(primary)
                           and digits(rule["raw"]) == baseline[primary]]
    if data.get("allowed_rows"):
        data["matched_variants"] = [v for v, row in data["allowed_rows"].items() if row in data["layout_rows"]]
    data["layout"] = [compare(link, expected) for link in raw["links"]]
    if not baseline.get(primary):
        data["source_gap"] = "Нет однозначного исходного номера подключения в " + (
            "футере" if primary == "footer" else "шапке")
    mismatch = any(not x["consistent"] or (expected and not (x["text_matches"] and x["tel_matches"]))
                   for x in data["layout"])
    if expected and len(expected) > 1:
        # Different numbers are allowed across visits, not mixed within one page.
        mismatch |= len({pair(link)[0] for link in raw["links"]}) > 1
    data["layout_status"] = "matched"
    if mismatch:
        data["layout_status"] = "mismatch"
    elif not expected or data.get("source_gap"):
        data["layout_status"] = "incomplete"

    data["stage"] = "tracking"
    data["tracking_wait_ms"] = TRACKING_WAIT_MS
    try:
        page.wait_for_load_state("load", timeout=LOAD_TIMEOUT_MS)
        data["load_complete"] = True
    except PlaywrightTimeout:
        # Link evidence remains useful even when a third-party script stalls.
        data["load_complete"] = False
    data["observed"] = current(page, profile, baseline)
    required = {primary}
    if data.get("layout_policy") in ("rtk_by_profile", "rtk_original_a"):
        required.update(baseline)
    data["missing_blocks"] = sorted(required - {row["block"] for row in data["observed"]})
    for row in data["observed"]:
        row["tracking_confirmed"] = (row["change"] == "changed" and row["ui_ok"]
                                     and data["load_complete"] and data["layout_status"] == "matched")
    data["uis_script_failed"] = bool(guard and guard.uis_script_failed)
    data["tracking_status"] = tracking_outcome(data)
    data["tracking_pool"] = "Не оценивается без правил привязки"
    report_numbers(data)
    if any(not x["ui_ok"] for x in data["observed"]):
        data["reason"] = ", ".join(
            f"{row['block']} #{index} — {row.get('click_error', 'проверка номера или видимости')}"
            for index, row in enumerate(data["observed"], 1) if not row["ui_ok"])
    assert not data["missing_blocks"] and all(x["ui_ok"] for x in data["observed"])
    data["stage"] = "layout"
    assert not mismatch
    if data.get("source_gap"):
        raise Incomplete(data["source_gap"])
    if any(x["change"] == "unknown" for x in data["observed"]):
        raise Incomplete("Нет однозначного исходного номера для блока")
    if data.get("layout_gap"):
        raise Incomplete(data["layout_gap"])
    if not data["load_complete"]:
        raise Incomplete("Не дождались события load, результат подмены не подтверждён")
