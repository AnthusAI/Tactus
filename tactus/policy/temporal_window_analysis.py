"""
Finds how far back a Dogwood policy can look, so old history can be dropped safely.

Every temporal operator Dogwood supports takes a `within` window. The longest
window in a policy is the furthest back any verdict can depend on. A temporal
operator that has no readable window, or a policy that uses temporal conditions
in a way this analysis does not recognise, makes the horizon unbounded: nothing
may be pruned, because a verdict might still depend on any past event.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable, Optional

SECONDS_PER_DURATION_UNIT = {"ms": 0.001, "s": 1.0, "m": 60.0, "h": 3600.0, "d": 86400.0}
DURATION_TEXT = r"(\d+)(ms|s|m|h|d)\b"
WINDOWED_OPERATOR_PATTERN = re.compile(
    r"\b(formerly|previous|since)\b(\s+within\s+" + DURATION_TEXT + r")?"
)
WINDOWED_MACRO_PATTERN = re.compile(
    r"\b(count_within|sum_within|distinct_within)\s*\(\s*(?:" + DURATION_TEXT + r")?"
)
TEMPORAL_BLOCK_PATTERN = re.compile(r"\b(?:unless|when)\s+temporal\b")
RULE_IDENTIFIER_PATTERN = re.compile(r'@id\("((?:[^"\\]|\\.)*)"\)')


@dataclass(frozen=True)
class TemporalWindowAnalysis:
    longest_window_seconds: float = 0.0
    unbounded_rule_descriptions: tuple[str, ...] = ()

    @property
    def is_bounded(self) -> bool:
        return not self.unbounded_rule_descriptions

    def combined_with(self, other: "TemporalWindowAnalysis") -> "TemporalWindowAnalysis":
        return TemporalWindowAnalysis(
            longest_window_seconds=max(self.longest_window_seconds, other.longest_window_seconds),
            unbounded_rule_descriptions=self.unbounded_rule_descriptions
            + other.unbounded_rule_descriptions,
        )


def duration_text_in_seconds(quantity_text: str, unit_text: str) -> float:
    return int(quantity_text) * SECONDS_PER_DURATION_UNIT[unit_text]


def blank_out_comments_and_string_contents(policy_source: str) -> str:
    blanked_characters: list[str] = []
    position = 0
    while position < len(policy_source):
        character = policy_source[position]
        if character == '"':
            blanked_characters.append(character)
            position += 1
            while position < len(policy_source) and policy_source[position] != '"':
                if policy_source[position] == "\\" and position + 1 < len(policy_source):
                    blanked_characters.append(" ")
                    position += 1
                blanked_characters.append(" ")
                position += 1
            if position < len(policy_source):
                blanked_characters.append('"')
                position += 1
            continue
        if policy_source.startswith("//", position):
            while position < len(policy_source) and policy_source[position] != "\n":
                blanked_characters.append(" ")
                position += 1
            continue
        blanked_characters.append(character)
        position += 1
    return "".join(blanked_characters)


def policy_chunk_boundaries(blanked_source: str) -> list[tuple[int, int]]:
    boundaries = []
    chunk_start = 0
    brace_depth = 0
    for position, character in enumerate(blanked_source):
        if character == "{":
            brace_depth += 1
        elif character == "}":
            brace_depth = max(0, brace_depth - 1)
        elif character == ";" and brace_depth == 0:
            boundaries.append((chunk_start, position + 1))
            chunk_start = position + 1
    if blanked_source[chunk_start:].strip():
        boundaries.append((chunk_start, len(blanked_source)))
    return boundaries


def description_of_policy_chunk(original_chunk: str, chunk_index: int) -> str:
    identifier_match = RULE_IDENTIFIER_PATTERN.search(original_chunk)
    if identifier_match:
        return identifier_match.group(1)
    return f"rule {chunk_index + 1}"


def analyze_temporal_windows(policy_source: str) -> TemporalWindowAnalysis:
    blanked_source = blank_out_comments_and_string_contents(policy_source)
    longest_window_seconds = 0.0
    unbounded_rule_descriptions: list[str] = []
    for chunk_index, (chunk_start, chunk_end) in enumerate(policy_chunk_boundaries(blanked_source)):
        blanked_chunk = blanked_source[chunk_start:chunk_end]
        if not TEMPORAL_BLOCK_PATTERN.search(blanked_chunk) and not WINDOWED_MACRO_PATTERN.search(
            blanked_chunk
        ):
            continue
        chunk_windows: list[float] = []
        chunk_is_unbounded = False
        operator_count = 0
        for operator_match in WINDOWED_OPERATOR_PATTERN.finditer(blanked_chunk):
            operator_count += 1
            if operator_match.group(2) is None:
                chunk_is_unbounded = True
                continue
            chunk_windows.append(
                duration_text_in_seconds(operator_match.group(3), operator_match.group(4))
            )
        for macro_match in WINDOWED_MACRO_PATTERN.finditer(blanked_chunk):
            operator_count += 1
            if macro_match.group(2) is None:
                chunk_is_unbounded = True
                continue
            chunk_windows.append(
                duration_text_in_seconds(macro_match.group(2), macro_match.group(3))
            )
        if operator_count == 0:
            chunk_is_unbounded = True
        if chunk_is_unbounded:
            unbounded_rule_descriptions.append(
                description_of_policy_chunk(policy_source[chunk_start:chunk_end], chunk_index)
            )
        if chunk_windows:
            longest_window_seconds = max(longest_window_seconds, max(chunk_windows))
    return TemporalWindowAnalysis(
        longest_window_seconds=longest_window_seconds,
        unbounded_rule_descriptions=tuple(unbounded_rule_descriptions),
    )


def combine_temporal_window_analyses(
    analyses: Iterable[Optional[TemporalWindowAnalysis]],
) -> Optional[TemporalWindowAnalysis]:
    combined: Optional[TemporalWindowAnalysis] = None
    for analysis in analyses:
        if analysis is None:
            return None
        combined = analysis if combined is None else combined.combined_with(analysis)
    return combined
