import glob
from pathlib import Path

import pytest

from tactus.validation import TactusValidator, ValidationMode

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]


def validate(source: str):
    return TactusValidator().validate(source, ValidationMode.FULL)


def messages(result):
    return [message.message for message in result.errors]


def test_unknown_block_reports_line_and_suggestion():
    result = validate("\n\nProceduer {\n  function(input) return {} end\n}\n")
    assert not result.valid
    assert any("Unknown block 'Proceduer'" in text for text in messages(result))
    assert any("Did you mean 'Procedure'?" in text for text in messages(result))
    assert result.errors[0].location == (3, 0)


def test_unknown_field_type_suggests_close_match():
    result = validate(
        "Procedure {\n  input = { n = field.strng{} },\n  function(input) return {} end\n}"
    )
    assert any("Unknown field type 'field.strng'" in text for text in messages(result))
    assert any("field.string" in text for text in messages(result))


def test_unknown_procedure_key_suggests_input():
    result = validate("Procedure {\n  inputs = {},\n  function(input) return {} end\n}")
    assert any("Unknown key 'inputs'" in text for text in messages(result))
    assert any("Did you mean 'input'?" in text for text in messages(result))


def test_undefined_name_suggests_local():
    source = (
        "local search_web = Tool { description = 'x', input = {}, function(a) return {} end }\n"
        "helper = Agent { provider = 'openai', model = 'm', system_prompt = 'p',"
        " tools = {serch_web} }\n"
        "Procedure { function(input) return {} end }\n"
    )
    result = validate(source)
    assert any("Undefined name 'serch_web'" in text for text in messages(result))
    assert any("Did you mean 'search_web'?" in text for text in messages(result))


def test_string_tool_close_to_declared_tool_is_a_warning_not_an_error():
    source = (
        "local search_web = Tool { description = 'x', input = {}, function(a) return {} end }\n"
        "helper = Agent { provider = 'openai', model = 'm', system_prompt = 'p',"
        " tools = {'search_wbe', search_web} }\n"
        "Procedure { function(input) return {} end }\n"
    )
    result = validate(source)
    assert result.valid
    assert any("search_wbe" in warning.message for warning in result.warnings)


def test_string_tool_from_configuration_is_not_reported():
    source = (
        "helper = Agent { provider = 'openai', model = 'm', system_prompt = 'p',"
        " tools = {'weather'} }\n"
        "Procedure { function(input) return {} end }\n"
    )
    result = validate(source)
    assert result.valid
    assert not any("weather" in warning.message for warning in result.warnings)


def test_locals_parameters_and_loop_variables_are_defined():
    source = (
        "Procedure {\n"
        "  function(input)\n"
        "    local total = 0\n"
        "    for index, value in ipairs({1, 2}) do total = total + value + index end\n"
        "    for counter = 1, 2 do total = total + counter end\n"
        "    local function helper(argument) return argument + total end\n"
        "    return {total = helper(1)}\n"
        "  end\n"
        "}\n"
    )
    assert validate(source).valid


def test_global_function_defined_after_use_is_defined():
    source = (
        "Procedure { function(input) return {value = later()} end }\n"
        "function later() return 1 end\n"
    )
    assert validate(source).valid


def test_curried_procedure_name_is_defined_as_a_global():
    source = (
        "Procedure 'helper' { function(input) return {} end }\n"
        "Procedure { function(input) return helper({}) end }\n"
    )
    result = validate(source)
    assert not any("helper" in text for text in messages(result))


def test_quick_mode_skips_mistake_checks():
    result = TactusValidator().validate("Proceduer { }", ValidationMode.QUICK)
    assert result.valid


def repository_tac_files():
    paths = []
    for pattern in ("examples/*.tac", "tactus/stdlib/**/*.tac", "tests/**/*.tac"):
        paths.extend(glob.glob(str(REPOSITORY_ROOT / pattern), recursive=True))
    return sorted(paths)


@pytest.mark.parametrize("path", repository_tac_files())
def test_repository_tac_files_have_no_mistake_findings(path):
    source = Path(path).read_text()
    result = TactusValidator().validate(source, ValidationMode.FULL)
    mistake_markers = ("Unknown block", "Unknown field type", "Unknown key", "Undefined name")
    findings = [text for text in messages(result) if text.startswith(mistake_markers)]
    assert findings == []
