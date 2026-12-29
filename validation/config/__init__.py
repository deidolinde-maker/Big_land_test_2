from config.url_loader import build_site_configs_from_brand_scope
from landing_checks.runtime import Case
from scenarios.beeline import FORM_CONFIGS, PHONE_TEST_VALUE

URL = "https://beeline-home.online/"
PROFILE = "WordPress-CF7"
FIELDS = FORM_CONFIGS["checkaddress"]
INVALID_PHONE = PHONE_TEST_VALUE  # CL-003, confirmed by QA
PHONE = "9999999999"  # NewAdressPoisk/sender/config/sender.json
# NewAdressPoisk/config/search_cases.json, beeline_home_moscow_ryazansky_83_2_k2
STREET = "Рязанский проспект"
STREET_LABEL = r"(?:пр-(?:к)?т\s+Рязанский|Рязанский\s+пр-(?:к)?т)"
STREET_OPTION = rf"(?:{STREET_LABEL}[\s\S]*Москва|Москва[\s\S]*{STREET_LABEL})"
HOUSE = "83/2 к2"
HOUSE_OPTION = r"^\s*83/2\s*к\s*2\s*$"
EDIT = "Ленина"

# Treat a candidate as absent only after a successful empty lookup on the landing.
MISSING = {"street": STREET.split()[0] * 2, "house": HOUSE.split("/")[0] * 2}
NEGATIVE = "Форма отклоняет ввод, заявка не отправлена, видна общая ошибка или подсказка у поля"

RULES = {
    "missing_address": [
        ("missing-" + field, field, "missing", NEGATIVE) for field in MISSING
    ],
    "required_fields": [("required-phone", "phone", "omit", "Пустое обязательное поле блокирует отправку")],
    "phone": [("phone-" + action, "phone", action, NEGATIVE if action == "partial" else "Ошибка телефона или блокировка после blur")
              for action in ("empty", "partial", "invalid")],
    "address": [
        ("address-street", "street", "omit", "Улица обязательна, дом недоступен"),
        ("address-house", "house", "omit", "Дом обязателен"),
        ("address-unselected", "street", "unselected", "Видимая ошибка, затем дом доступен после выбора"),
        ("address-edited", "street", "edit", "Сброшены дом и ID, отправка недоступна"),
    ],
}


def cases(group):
    site = build_site_configs_from_brand_scope(scope="beeline").get(URL)
    if site is None:
        return []  # The historical pilot is outside the active registry.
    if "checkaddress" not in site["_expected_form_types"]:
        raise ValueError("Нет ожидаемой формы пилота")
    return pilot_cases(group)


def pilot_cases(group):
    return [Case("beeline-home-" + key, "beeline", URL, "Москва", "checkaddress", PROFILE,
                 action, expected, field) for key, field, action, expected in RULES[group]]
