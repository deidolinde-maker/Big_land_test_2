from validation.flow import execute


def test_required_fields(case_id, run_case):
    execute("required_fields", case_id, run_case)
