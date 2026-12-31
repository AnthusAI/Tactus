"""
Fails when a JUnit XML report shows unexpected skipped tests or no passing tests.

Scheduled health checks use this so that a test that quietly skips itself, for example
because Docker or a key is missing, cannot make the check look green. Skips whose reason
contains one of the allowed substrings are reported but tolerated.

Usage: assert_no_skipped_tests.py REPORT.xml [--allow-skip-reason SUBSTRING ...]
"""

import argparse
import sys
import xml.etree.ElementTree as ElementTree


def main() -> int:
    argument_parser = argparse.ArgumentParser()
    argument_parser.add_argument("junit_report_path")
    argument_parser.add_argument("--allow-skip-reason", action="append", default=[])
    parsed_arguments = argument_parser.parse_args()

    test_cases = list(
        ElementTree.parse(parsed_arguments.junit_report_path).getroot().iter("testcase")
    )
    failed_count = 0
    passed_count = 0
    unexpected_skips = []
    tolerated_skip_count = 0
    for test_case in test_cases:
        skipped = test_case.find("skipped")
        if skipped is not None:
            reason = f"{skipped.get('message', '')} {skipped.text or ''}"
            if any(allowed in reason for allowed in parsed_arguments.allow_skip_reason):
                tolerated_skip_count += 1
            else:
                unexpected_skips.append(
                    f"{test_case.get('classname')}::{test_case.get('name')}: {reason}"
                )
        elif test_case.find("failure") is not None or test_case.find("error") is not None:
            failed_count += 1
        else:
            passed_count += 1

    print(
        f"{passed_count} passed, {failed_count} failed, "
        f"{tolerated_skip_count} tolerated skips, {len(unexpected_skips)} unexpected skips"
    )
    for skip in unexpected_skips:
        print(f"UNEXPECTED SKIP {skip}")
    if unexpected_skips or passed_count == 0:
        print("FAIL: a scheduled check must not skip tests unexpectedly and must pass at least one")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
