import json
import sys

COVERAGE_COLOR_THRESHOLDS = [
    (95, "brightgreen"),
    (90, "green"),
    (80, "yellowgreen"),
    (70, "yellow"),
    (60, "orange"),
]


def choose_coverage_color(percentage):
    for minimum_percentage, color in COVERAGE_COLOR_THRESHOLDS:
        if percentage >= minimum_percentage:
            return color
    return "red"


def main():
    coverage_report_path = sys.argv[1]
    badge_output_path = sys.argv[2]
    with open(coverage_report_path) as coverage_report_file:
        coverage_report = json.load(coverage_report_file)
    percent_covered = float(coverage_report["totals"]["percent_covered"])
    badge_payload = {
        "schemaVersion": 1,
        "label": "coverage",
        "message": f"{percent_covered:.1f}%",
        "color": choose_coverage_color(percent_covered),
    }
    with open(badge_output_path, "w") as badge_output_file:
        json.dump(badge_payload, badge_output_file)
        badge_output_file.write("\n")
    print(f"Measured coverage: {percent_covered:.1f}%")


if __name__ == "__main__":
    main()
