"""Read the assigned landing theme. Probes never call form handlers."""
import os
import uuid
from urllib.parse import urlsplit

from playwright.sync_api import Error

from scenarios import theme_coverage as coverage


def gpon_signal(page):
    try:
        storage = page.evaluate("key => localStorage.getItem(key) !== null", "landing-yandex-events:v1")
    except Error:
        storage = False
    modern = page.locator("[data-testid='mts-address-street-input'], "
                          "[data-testid='mts-tariffs-address-button'], "
                          "[data-testid='mts-tariff-card-connect']").count() > 0
    classic = page.locator(".checkaddress_address_street, .checkaddress_address_button_send").count() > 0
    if classic and (modern or storage):
        return "unknown", "conflict"
    if storage or modern:
        return "Next", "localStorage" if storage else "dom_next"
    return ("legacy", "dom_legacy") if classic else ("unknown", "missing")


def signal(scope, page):
    console = getattr(page, "_console_site_version", None) or getattr(page, "_mts_console_site_version", None)
    if scope == coverage.HOME:
        if console in coverage.VERSIONS[scope]:
            return console, "console"
        return "unknown", "dom_address_form" if getattr(page, "_use_mts_online_locators", False) else "missing"
    if scope == coverage.GPON:
        return getattr(page, "_gpon_signal", ("unknown", "missing"))
    if scope == coverage.BEELINE:
        if getattr(page, "_beeline_next", False):
            if str(console).lower() == "wordpress":
                return "unknown", "conflict"
            return "Next", "console" if str(console).lower() == "next" else "localStorage"
        if str(console).lower() == "wordpress":
            return "WordPress", "console"
    return "unknown", "missing"


def bind(page, scope):
    """Do not transfer a previous page's version to an unmarked page."""
    version, source = signal(scope, page)
    context = page.context
    prior = getattr(context, "_assigned_theme", None)
    if source == "conflict" or (prior and version != "unknown" and prior != version):
        context._theme_conflict = True
    if getattr(context, "_theme_conflict", False):
        return "unknown", "conflict"
    if version != "unknown":
        context._assigned_theme = version
    return version, source


def probe(context, scope, listen):
    page = context.new_page()
    try:
        listen(page)
        page.route("**/*", lambda route: route.fallback() if route.request.method in ("GET", "HEAD", "OPTIONS")
                   else route.abort("blockedbyclient"))
        url = coverage.ROOTS[scope]
        response = page.goto(url + "?_ym_debug=1", wait_until="domcontentloaded", timeout=15000)
        if not response or not response.ok or urlsplit(page.url).hostname != urlsplit(url).hostname:
            return "unknown", "navigation"
        for _ in range(8):
            page.wait_for_timeout(250)
            if scope == coverage.GPON:
                version, source = gpon_signal(page)
            elif scope == coverage.BEELINE:
                if str(getattr(page, "_console_site_version", "")).lower() == "next":
                    return "Next", "console"
                page._beeline_next = page.evaluate("() => localStorage.getItem('landing-yandex-events:v1') !== null")
                version, source = signal(scope, page)
            else:
                version, source = signal(scope, page)
            if version != "unknown":
                return version, source
        return "unknown", "missing"
    except Error:
        return "unknown", "navigation"
    finally:
        video = page.video
        page.close()
        if video:
            video.delete()


def choose_context(browser, args, scope, listen):
    """Reassign only before a scheduled run. Even on exhaustion there is one normal pass."""
    budget = int(os.getenv("THEME_RETRIES", "0"))
    if not 0 <= budget <= 3:
        raise ValueError("THEME_RETRIES must be between 0 and 3")
    preferred = None
    if budget and os.getenv("THEME_DIR") and os.getenv("BROWSER_PROXY"):
        day, env = coverage.now().date().isoformat(), os.environ["TEST_ENV"]
        report = coverage.summarize(coverage.read_records(day, env), day, env)
        preferred = coverage.preferred_version(scope, report)
    probes = []
    for attempt in range(budget + 1):
        options = {k: v for k, v in args.items() if k != "storage_state"}
        if preferred:
            options["service_workers"] = "block"
        context = browser.new_context(**options)
        context._theme_session = uuid.uuid4().hex
        context._theme_probes = probes
        if not preferred:
            return context
        try:
            version, source = probe(context, scope, listen)
        except BaseException:
            context.close()
            raise
        probes.append(dict(attempt=attempt + 1, version=version, source=source, wanted=preferred))
        if version == preferred or attempt == budget:
            if version != "unknown":
                context._assigned_theme = version
            return context
        context.close()
