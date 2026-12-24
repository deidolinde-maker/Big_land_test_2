from validation.flow import execute


def test_missing_address(case_id, run_case):
    execute("missing_address", case_id, run_case)
