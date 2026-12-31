import importlib.util
from pathlib import Path

import pytest

SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "check_published_listings.py"
script_specification = importlib.util.spec_from_file_location(
    "check_published_listings", SCRIPT_PATH
)
check_published_listings = importlib.util.module_from_spec(script_specification)
script_specification.loader.exec_module(check_published_listings)

VALID_LISTING = "Procedure {\n    function(input)\n        return {}\n    end\n}\n"


def write_markdown(tmp_path, content):
    markdown_path = tmp_path / "page.md"
    markdown_path.write_text(content)
    return markdown_path


def test_fragments_without_a_procedure_are_not_collected(tmp_path):
    markdown_path = write_markdown(tmp_path, "```lua\nlocal value = 1\n```\n")
    assert check_published_listings.extract_listings(markdown_path) == []


def test_procedure_listing_is_collected_with_its_line_number(tmp_path):
    markdown_path = write_markdown(tmp_path, f"Intro\n\n```lua\n{VALID_LISTING}```\n")
    listings = check_published_listings.extract_listings(markdown_path)
    assert len(listings) == 1
    assert listings[0].line_number == 3
    assert listings[0].directive == "validate"


@pytest.mark.parametrize("directive", ["skip", "invalid"])
def test_marker_comment_sets_the_directive(tmp_path, directive):
    markdown_path = write_markdown(
        tmp_path, f"<!-- listing: {directive} because reason -->\n```lua\n{VALID_LISTING}```\n"
    )
    listings = check_published_listings.extract_listings(markdown_path)
    assert listings[0].directive == directive


def test_known_failure_key_is_stable_for_the_same_body(tmp_path):
    markdown_path = write_markdown(tmp_path, f"```lua\n{VALID_LISTING}```\n")
    first_key = check_published_listings.extract_listings(markdown_path)[0].known_failure_key
    second_key = check_published_listings.extract_listings(markdown_path)[0].known_failure_key
    assert first_key == second_key
