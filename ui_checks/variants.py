"""Signals from the same navigation. Neither phone digits nor DOM changes select a variant."""
import json
import re

from landing_checks.runtime import Incomplete
from ui_checks.config import VARIANTS

VERSION = re.compile(r"""\bsite[_-]?version\b['"\s]*[:=]\s*['"]([^'"]*)['"]""", re.I)
MONO = re.compile(r"\b(?:var|let|const)\s+mtsMonoTarif\s*=\s*")


def variant_domain(host):
    return next((d for d in VARIANTS if host == d or host.endswith("." + d)), None)


def signals(page, url, host, raw):
    domain = variant_domain(host)
    if not domain:
        return set()
    key = VARIANTS[domain][0]
    if key == "engine":
        return set(raw["engines"])
    if key == "site_version":
        return {v for script in raw["scripts"] for v in VERSION.findall(script.replace('\\"', '"'))}
    if key == "mtsMonoTarif.variant":
        found = set()
        for script in raw["scripts"]:
            for match in MONO.finditer(script):
                try:
                    obj, _ = json.JSONDecoder().raw_decode(script, match.end())
                except ValueError:
                    obj = None
                value = obj.get("variant") if isinstance(obj, dict) else None
                found.add(value if isinstance(value, str) else None)
        return found
    return {c["value"] for c in page.context.cookies([url]) if c["name"] == key}


def binding_for(domain, values, data):
    key, mapping, traffic, geo = VARIANTS[domain]
    data["variant_source"] = key
    if not values:
        raise Incomplete(f"Нет эталона: отсутствует признак {key}")
    if len(values) != 1:
        raise Incomplete(f"Нет эталона: противоречивые значения {key}")
    value, = values
    if value not in mapping:
        raise Incomplete(f"Нет эталона: неизвестное значение {key}")
    data.update(variant_signal=value, variant=mapping[value])
    return mapping[value], traffic, geo
