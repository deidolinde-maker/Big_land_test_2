"""Shared URL identity and region for validation and phone reports."""
from urllib.parse import urlsplit

CITIES = {"moskva": "Москва", "sankt-peterburg": "Санкт-Петербург", "barnaul": "Барнаул",
          "samara": "Самара", "vladimir": "Владимир", "birobidzhan": "Биробиджан"}


def page_identity(url, site):
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or parts.query or parts.fragment:
        raise ValueError("Ожидается HTTPS-адрес лендинга без параметров")
    city = parts.path.strip("/") or parts.hostname.split(".")[0]
    name = (parts.hostname + parts.path.rstrip("/")).replace("/", "-")
    return name, CITIES.get(city, site.get("city_name", ""))
