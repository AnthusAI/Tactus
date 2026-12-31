"""
Validates every complete procedure listing published in Markdown files.

A listing is a fenced lua or tactus code block that declares a Procedure. Fragments that
do not declare a Procedure are not checked. Place an HTML comment on the line directly
above a fence to change how it is treated:

    <!-- listing: skip because it is a fragment that depends on another listing -->
    <!-- listing: invalid because this page demonstrates a validation error -->

A listing marked invalid must fail validation, so the demonstration stays truthful.
Listings that currently fail and are owned elsewhere are recorded in the known failures
file, and the run fails when a recorded listing starts passing so the record gets cleaned.
"""

import argparse
import hashlib
import re
import sys
from dataclasses import dataclass
from pathlib import Path

from tactus.validation import TactusValidator

LISTING_FENCE_PATTERN = re.compile(
    r"^(?P<marker><!-- listing: (?P<directive>skip|invalid)[^\n]*-->\n)?"
    r"```(?:lua|tactus)\n(?P<body>.*?)^```",
    re.DOTALL | re.MULTILINE,
)
PROCEDURE_DECLARATION_PATTERN = re.compile(r"\bProcedure\s*[\{\(]")
DEFAULT_MARKDOWN_ROOTS = ["README.md", "docs"]
DEFAULT_KNOWN_FAILURES_PATH = "scripts/published_listings_known_failures.txt"


@dataclass
class Listing:
    markdown_path: str
    line_number: int
    body: str
    directive: str

    @property
    def known_failure_key(self) -> str:
        body_digest = hashlib.sha1(self.body.encode()).hexdigest()[:10]
        return f"{self.markdown_path}::{body_digest}"


def collect_markdown_files(roots: list[str]) -> list[Path]:
    markdown_files: list[Path] = []
    for root in roots:
        root_path = Path(root)
        if root_path.is_dir():
            markdown_files.extend(sorted(root_path.rglob("*.md")))
        elif root_path.exists():
            markdown_files.append(root_path)
    return markdown_files


def extract_listings(markdown_path: Path) -> list[Listing]:
    text = markdown_path.read_text()
    listings = []
    for match in LISTING_FENCE_PATTERN.finditer(text):
        body = match.group("body")
        if not PROCEDURE_DECLARATION_PATTERN.search(body):
            continue
        fence_start = match.start() + len(match.group("marker") or "")
        listings.append(
            Listing(
                markdown_path=markdown_path.as_posix(),
                line_number=text[:fence_start].count("\n") + 1,
                body=body,
                directive=match.group("directive") or "validate",
            )
        )
    return listings


def load_known_failures(known_failures_path: Path) -> set[str]:
    if not known_failures_path.exists():
        return set()
    return {
        line.rstrip("\n")
        for line in known_failures_path.read_text().splitlines()
        if line.strip() and not line.startswith("#")
    }


def first_error_message(validation_result) -> str:
    if validation_result.errors:
        return validation_result.errors[0].message
    return "unknown error"


def main() -> int:
    argument_parser = argparse.ArgumentParser(description=__doc__)
    argument_parser.add_argument("roots", nargs="*", default=DEFAULT_MARKDOWN_ROOTS)
    argument_parser.add_argument("--known-failures", default=DEFAULT_KNOWN_FAILURES_PATH)
    parsed_arguments = argument_parser.parse_args()

    known_failures = load_known_failures(Path(parsed_arguments.known_failures))
    validator = TactusValidator()
    problems: list[str] = []
    checked_count = 0
    stale_known_failures = set(known_failures)

    for markdown_file in collect_markdown_files(parsed_arguments.roots):
        for listing in extract_listings(markdown_file):
            if listing.directive == "skip":
                continue
            checked_count += 1
            validation_result = validator.validate(listing.body)
            location = f"{listing.markdown_path}:{listing.line_number}"

            if listing.directive == "invalid":
                if validation_result.valid:
                    problems.append(f"{location}: marked invalid but it validates")
                continue

            if listing.known_failure_key in known_failures:
                stale_known_failures.discard(listing.known_failure_key)
                if validation_result.valid:
                    problems.append(
                        f"{location}: listed as a known failure but now passes; "
                        "remove it from the known failures file"
                    )
                continue

            if not validation_result.valid:
                problems.append(
                    f"{location}: {first_error_message(validation_result)} [key {listing.known_failure_key}]"
                )

    for missing_key in sorted(stale_known_failures):
        problems.append(f"known failures file lists a listing that no longer exists: {missing_key}")

    print(f"Checked {checked_count} published listings.")
    for problem in problems:
        print(f"FAIL {problem}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
