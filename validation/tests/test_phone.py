from validation.flow import execute


def test_phone(case_id, run_case):
    execute("phone", case_id, run_case)
