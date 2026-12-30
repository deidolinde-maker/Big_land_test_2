"""Лист1. Only rows for the selected registry may enter the snapshot."""
import csv
from dataclasses import dataclass
from datetime import datetime, timezone
from io import StringIO
import re
from urllib.parse import urlsplit

import requests

from landing_checks.runtime import Incomplete
from ui_checks.config import BEELINE_AB, RTK_LAYOUT, RULE_BINDINGS, TEMPORARY_LAYOUT_NUMBERS
from ui_checks.variants import binding_for, variant_domain

SHEET = ("https://docs.google.com/spreadsheets/d/"
         "1UFBWXmVyAXZugtlBwmgnndUraiRCDclzgq1VYzNnnk4/export?format=csv&gid=0")
HOST = re.compile(r"(?<![\w.-])(?:[a-z0-9-]+\.)+[a-z]{2,}(?![\w.-])", re.I)
VARIANT = re.compile(r"\s*[-–]\s*([А-ЯA-Z])\s*$", re.I)


def normalize(value):
    raw = str(value).strip()
    if re.fullmatch(r"\d+\.0+", raw):
        raw = raw.split(".")[0]
    if not re.fullmatch(r"\+?[0-9()\s.-]+", raw):
        raise ValueError("Формат телефона")
    digits = re.sub(r"[^0-9]", "", raw)
    if len(digits) == 11 and digits[0] in "78":
        digits = digits[1:]
    if len(digits) != 10:
        raise ValueError("Длина телефона")
    return digits


@dataclass(frozen=True)
class Rule:
    row: int
    domain: str
    variant: str
    traffic: str
    geo: str
    raw: str


def parse(rows, domains):
    for index, row in enumerate(rows, 1):
        if len(row) < 4 or row[2].strip() != "Верстка":
            continue
        parts = [part.strip() for part in row[1].split("//")]
        label = parts[-1]
        matches = HOST.findall(label.lower())
        if len(matches) != 1 or matches[0] not in domains:
            continue
        domain = matches[0]
        variant = VARIANT.search(label)
        extra = VARIANT.sub("", label.lower()).replace(domain, "").strip()
        traffic = parts[1].lower() if len(parts) == 3 and parts[0].lower() == "динамика" else ""
        if len(parts) > 1 and not traffic:
            continue
        if extra == "контекст":
            traffic = extra
            extra = ""
        # Any additional qualification (including tests, geography and version
        # numbers) must match an explicit binding, never the default rule.
        yield Rule(index, domain, variant[1].upper() if variant else "", traffic, extra, row[3].strip())


def snapshot(cases):
    stamp = datetime.now(timezone.utc).isoformat()
    try:
        response = requests.get(SHEET, timeout=(5, 20))
        response.raise_for_status()
        rows = list(csv.reader(StringIO(response.content.decode("utf-8-sig"))))
        if not any(len(r) >= 4 and r[1].strip() == "Правило (ленд)" and
                   r[2].strip() == "Тип" and r[3].strip() == "Новый номер" for r in rows):
            return {"read_at": stamp, "error": "Изменились столбцы Лист1"}
        domains = {urlsplit(case.url).hostname for case in cases}
        # A new layout row with unfamiliar qualifiers still retires the
        # temporary value. Let the normal resolver report the ambiguity.
        listed = {host for r in rows if len(r) >= 3 and r[2].strip() == "Верстка"
                  for host in HOST.findall(r[1].lower()) if host in domains}
        return {"read_at": stamp, "rules": [vars(rule) for rule in parse(rows, domains)],
                "layout_domains": sorted(listed)}
    except (requests.RequestException, UnicodeError, csv.Error):
        return {"read_at": stamp, "error": "Лист1 недоступен"}


def select_rule(source, host, profile, data, bindings=RULE_BINDINGS, url=None, signals=()):
    data["read_at"] = source["read_at"]
    if source.get("error"):
        raise Incomplete(source["error"])
    rules = [Rule(**r) for r in source["rules"] if host == r["domain"] or host.endswith("." + r["domain"])]
    if any(r.domain == host for r in rules):
        rules = [r for r in rules if r.domain == host]
    data["rows"] = [r.row for r in rules]
    if not rules:
        raise Incomplete("Нет эталона: нет строки типа Верстка для домена")
    domain = rules[0].domain
    binding = bindings.get((url, profile), bindings.get((host, profile), bindings.get((domain, profile))))
    if url in RTK_LAYOUT:
        variants, qualifier = RTK_LAYOUT[url]
        data["layout_policy"] = "rtk_by_profile" if variants else "rtk_original_a"
        if variants:
            if profile not in variants:
                raise Incomplete("Нет эталона: неизвестный профиль Ростелекома")
            variant = variants[profile]
            data.update(variant_source="profile", variant_signal=profile, variant=variant)
        else:
            variant = "А"
        binding = (variant, "разные источники", qualifier)
    if binding is None and domain == variant_domain(host):
        binding = binding_for(domain, signals, data)
    if binding is None:
        if any(r.variant for r in rules):
            raise Incomplete("Нет эталона: нет привязки варианта для этого трафика и региона")
        candidates = [r for r in rules if not r.geo and r.traffic in ("", "весь трафик", "разные источники")]
    else:
        candidates = [r for r in rules if binding == (r.variant, r.traffic, r.geo)]
    if not candidates:
        raise Incomplete("Нет эталона: нет строки для варианта, трафика и региона")
    if len(candidates) != 1:
        raise Incomplete("Нет эталона: подходят несколько строк Верстка")
    rule = candidates[0]
    data.update(row=rule.row, variant=rule.variant, traffic=rule.traffic, geo=rule.geo)
    return rule


def reference(source, host, profile, data, bindings=RULE_BINDINGS, url=None, signals=()):
    rule = select_rule(source, host, profile, data, bindings, url, signals)
    try:
        return normalize(rule.raw)
    except ValueError:
        raise Incomplete("Нет эталона: пустой или некорректный D") from None


def layout_numbers(source, url, profile, data, signals=()):
    """Choose the allowed set before looking at any HTML or DOM phone digits."""
    host = urlsplit(url).hostname
    data["reference_source"] = "sheet"
    if (url in TEMPORARY_LAYOUT_NUMBERS and not source.get("error")
            and host not in source.get("layout_domains", ())
            and not any(r["domain"] == host for r in source["rules"])):
        data.update(reference_source="temporary_config", read_at=source["read_at"], rows=[])
        return tuple(normalize(value) for value in TEMPORARY_LAYOUT_NUMBERS[url])
    if url not in BEELINE_AB or not any(
            r["variant"] and r["domain"] in (host, "beeline-ru.online")
            for r in source.get("rules", [])):
        return (reference(source, host, profile, data, url=url, signals=signals),)

    data.update(layout_policy="beeline_a_or_b", read_at=source["read_at"])
    allowed = []
    rows = {}
    for variant in ("А", "Б"):
        details = {}
        bindings = {(url, profile): (variant, "разные источники", "")}
        try:
            number = reference(source, host, profile, details, bindings, url)
        finally:
            data["rows"] = details.get("rows", [])
        rows[variant] = details["row"]
        allowed.append(number)
    data["allowed_rows"] = rows
    return tuple(allowed)
