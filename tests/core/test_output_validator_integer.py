from tactus.core.output_validator import OutputValidator


def test_integer_outputs_accept_whole_numbers_and_refuse_fractions_and_booleans():
    validator = OutputValidator()
    assert validator._check_type(3, "integer")
    assert validator._check_type(3.0, "integer")
    assert not validator._check_type(3.5, "integer")
    assert not validator._check_type(True, "integer")
