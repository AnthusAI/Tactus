# Security policy

## Reporting a vulnerability

Please report a vulnerability privately, not in a public issue, discussion or pull request.

Use GitHub's private vulnerability reporting: open the [Security tab](https://github.com/AnthusAI/Tactus/security) of this repository and choose **Report a vulnerability**. Only the maintainers can see the report.

Include what you ran, which version (`tactus --version`), whether the Docker sandbox was on, and what you expected compared with what happened. A short procedure file that reproduces the problem is the most useful thing you can send.

If that button is missing, open a public issue that says only that you have a security report and want a private channel, with no details, and a maintainer will arrange one.

## What to expect

We will acknowledge a report, tell you whether we consider it a vulnerability, and tell you when a fix is released. We credit reporters in the changelog unless you ask us not to.

## Supported versions

Fixes go into the latest release on [PyPI](https://pypi.org/project/tactus/). Older releases do not get backports; upgrade first and check that the problem still occurs.

## What counts

Read the [trust model](docs/TRUST_MODEL.md) and the [threat model](docs/THREAT_MODEL.md) before you report. They say which boundaries Tactus promises and which it does not. For example, a procedure run with `--no-sandbox` can read your files and environment variables, and that is documented, not a vulnerability. A way past a boundary that the trust model says holds, such as policy, the Docker sandbox, or the operator's configuration, is exactly what we want to hear about. The [risk register](docs/THREAT_MODEL.md#risk-register) lists the risks we already know are open.
