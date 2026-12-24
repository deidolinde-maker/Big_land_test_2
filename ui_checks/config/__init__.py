from urllib.parse import urlsplit

from config.brand_scope import available_brand_scopes
from config.url_loader import build_site_configs_from_brand_scope
from landing_checks.runtime import Case

WP = "https://beeline-ru.online/"
REGIONAL = "https://sankt-peterburg.beeline-ru.online/"

# Scope of the phone suite only. Mega Premium uses internal call tracking.
PHONE_EXCLUDED_HOSTS = {"mega-premium.ru"}

# Approved public connection numbers, 2026-12-24. Apply only to these exact
# registry URLs until Лист1 contains a layout rule for the domain.
TEMPORARY_LAYOUT_NUMBERS = {
    "https://beelline-internet.ru/": ("8003009452",),
    "https://rt-internet.online/": ("4950194858", "4950194884"),
    "https://rtk-home-internet.ru/": ("8002503274",),
}

CITIES = {"moskva": "Москва", "sankt-peterburg": "Санкт-Петербург", "barnaul": "Барнаул",
          "samara": "Самара", "vladimir": "Владимир", "birobidzhan": "Биробиджан"}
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
RTK_LAYOUT = {
    "https://rtk-home.ru/": "- 2",
    "https://rtk-home.ru/moskva": "- 2",
    "https://rtk-ru.online/": "",
    "https://moskva.rtk-ru.online/": "",
    "https://vladimir.rtk-ru.online/": "",
    "https://birobidzhan.rtk-ru.online/": "",
}
# The WordPress row is unlabelled. Keep the literal qualifier on rtk-home.ru.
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
            slug = parts.path.strip("/") or parts.hostname.split(".")[0]
            region = CITIES.get(slug, site.get("city_name", ""))
            key = (parts.hostname + parts.path.rstrip("/")).replace("/", "-")
            block = "footer" if brand == "t2" or parts.hostname == "internet-mts-home.online" else "header"
            result.append(Case(f"{brand}-{key}-phone", brand, url, region, block, "auto",
                               "number", "Исходные текст и tel совпадают с эталоном, текущая ссылка соответствует тексту"))
        if WP in sites:
            if REGIONAL not in sites:
                raise ValueError("Нет целевого региона CL-048")
            result.append(Case("beeline-change-region", brand, WP, "Москва", "header", "WordPress",
                               "region", "После смены города ссылки соответствуют видимым номерам"))
    return result
