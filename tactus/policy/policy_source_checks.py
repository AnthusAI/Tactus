from __future__ import annotations


def policy_syntax_error_messages(policy_source: str) -> list[str]:
    import dogwood

    try:
        dogwood.check_parse(policy_source)
    except dogwood.DogwoodError as parse_error:
        return [
            f"Policy error: {describe_dogwood_diagnostic(parse_error.diagnostic, policy_source)}"
        ]
    return []


def describe_dogwood_diagnostic(diagnostic: dict, policy_source: str = "") -> str:
    message = diagnostic.get("message", "invalid policy")
    labels = diagnostic.get("labels") or []
    if policy_source and labels and "start" in labels[0]:
        line_number = policy_source.count("\n", 0, labels[0]["start"]) + 1
        message = f"line {line_number} of the policy: {message}"
    help_text = diagnostic.get("help")
    if help_text:
        message = f"{message} ({help_text})"
    return message
