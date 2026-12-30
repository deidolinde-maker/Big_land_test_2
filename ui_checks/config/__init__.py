from urllib.parse import urlsplit

from config.brand_scope import available_brand_scopes
from config.url_loader import build_site_configs_from_brand_scope
from landing_checks.registry import page_identity
from landing_checks.runtime import Case

WP = "https://beeline-ru.online/"
REGIONAL = "https://sankt-peterburg.beeline-ru.online/"

# Scope of the phone suite only. Mega Premium uses internal call tracking.
PHONE_EXCLUDED_HOSTS = {"mega-premium.ru"}

TEMPORARY_LAYOUT_NUMBERS = {}

# Observed on 2026-12-23. Keys are domains, never phone numbers or sheet rows.
# Signal, explicit site value -> sheet variant, traffic, geography.
VARIANTS = {
    "beeline-internet.online": ("engine", {"WordPress": "А", "Next": "Б"}, "разные источники", ""),
    "mts-home-gpon.ru": ("engine", {"WordPress": "А", "Next": "Б"}, "разные источники", ""),
    "mts-home-online.ru": ("site_version", {"wordpress_old": "А", "wordpress_new": "Б"}, "весь трафик", ""),
    "mts-home.online": ("mtsMonoTarif.variant", {"on": "А", "off": "Б"}, "разные источники", ""),
    "mega-home-internet.ru": ("AB_variant_lovec", {"A": "А", "B": "Б"}, "разные источники", ""),
    "dom-provider.online": ("AB_telefon_all_page_variant", {"A": "А", "B": "Б"}, "разные источники", ""),
}
# Direct traffic approved for these registry entries only.
BEELINE_AB = {WP, REGIONAL, "https://moskva.beeline-ru.online/", "https://barnaul.beeline-ru.online/"}
# Direct visits, confirmed by QA. The engine is identified from the same HTML
# as the connection links, independently of the numbers and the sheet row order.
RTK_HOME_VARIANTS = {"WordPress": "А", "RTK Next": "Б"}
RTK_LAYOUT = {
    "https://rtk-home.ru/": (RTK_HOME_VARIANTS, "- 2"),
    "https://rtk-home.ru/moskva": (RTK_HOME_VARIANTS, "- 2"),
    "https://rtk-ru.online/": (None, ""),
    "https://moskva.rtk-ru.online/": (None, ""),
    "https://vladimir.rtk-ru.online/": (None, ""),
    "https://birobidzhan.rtk-ru.online/": (None, ""),
}
# The online-beeline.ru WordPress row is unlabelled.
RULE_BINDINGS = {
    ("https://online-beeline.ru/", "WordPress"): ("", "контекст", ""),
    ("https://online-beeline.ru/", "Next"): ("Б", "контекст", ""),
}


def phones(scope=None):
    result = []
    for brand in [scope] if scope else available_brand_scopes():
        sites = build_site_configs_from_brand_scope(scope=brand)
        for url, site in sites.items():
            parts = urlsplit(url)
            if parts.hostname in PHONE_EXCLUDED_HOSTS:
                continue
            key, region = page_identity(url, site)
            block = "footer" if brand == "t2" else "header"
            result.append(Case(f"{brand}-{key}-phone", brand, url, region, block, "auto",
                               "number", "Исходные текст и tel совпадают с эталоном, текущая ссылка соответствует тексту"))
        if WP in sites:
            if REGIONAL not in sites:
                raise ValueError("Нет целевого региона CL-048")
            result.append(Case("beeline-change-region", brand, WP, "Москва", "header", "WordPress",
                               "region", "После смены города ссылки соответствуют видимым номерам"))
    return result
