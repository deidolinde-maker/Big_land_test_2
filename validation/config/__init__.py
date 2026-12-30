from scenarios.beeline import FORM_CONFIGS, PHONE_TEST_VALUE

FIELDS = FORM_CONFIGS["checkaddress"]
INVALID_PHONE = PHONE_TEST_VALUE  # CL-003, confirmed by QA
PHONE = "9999999999"  # NewAdressPoisk/sender/config/sender.json
STREET = "Рязанский проспект"
HOUSE = "83/2 к2"

# Treat a candidate as absent only after a successful empty lookup on the landing.
MISSING = {"street": STREET.split()[0] * 2, "house": HOUSE.split("/")[0] * 2}
NEGATIVE = "Форма отклоняет ввод, заявка не отправлена, видна общая ошибка или подсказка у поля"
