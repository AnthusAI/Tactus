# Contributing to Tactus

Thank you for helping. Bug reports, questions, documentation fixes and code are all welcome.

## Before you start

- **A bug or a question:** open an issue using the template. The best bug report is a short `.tac` file, the command you ran, what you expected and what happened. `tactus doctor` output helps.
- **A vulnerability:** do not open an issue. See [SECURITY.md](SECURITY.md).
- **A larger change:** open an issue first to agree on the shape. Tactus changes the language and the runtime together, and we sometimes make deliberate breaking changes (see [docs/UPGRADING.md](docs/UPGRADING.md)).
- **Is Tactus right for you?** [docs/WHEN_TO_USE_TACTUS.md](docs/WHEN_TO_USE_TACTUS.md).

## Set up

```bash
git clone https://github.com/AnthusAI/Tactus.git
cd Tactus
python3 -m pip install --upgrade pip poetry
python3 -m poetry install --extras "dev"
```

Tactus supports Python 3.10 to 3.13. Docker is needed only for sandbox tests and for regenerating parsers (`make generate-parsers`), and only when you change the grammar in `tactus/validation/grammar/`.

## Check your work

```bash
python3 -m poetry run pytest tests/ -m "not integration" -n0   # unit tests
python3 -m poetry run behave --summary                         # BDD feature tests
python3 -m poetry run black --check tactus tests
python3 -m poetry run ruff check tactus tests
```

CI runs the same checks. Tests that call a real model need your own key and are not required for a pull request. If you cannot run something, say so in the pull request.

Procedures and examples are checked without a model by `tactus validate` and `tactus test <file> --mock`.

## Open a pull request

- Branch from `develop` and open the pull request against `develop`. `main` is for releases.
- Keep one change per pull request, and add or update tests. A bug fix should include a test that fails without it.
- Update the docs that describe what you changed. The language reference is [SPECIFICATION.md](SPECIFICATION.md), and the guides live in [docs/](docs/README.md). If your change can break a working procedure, add an entry to [docs/UPGRADING.md](docs/UPGRADING.md).
- Follow the code style the checks enforce: Black and Ruff, line length 100.
- Fill in the pull request template. A maintainer reviews every pull request, and we may ask for changes or a smaller scope.

## How the maintainers track work

Maintainers and their coding agents track work on a Kanbus board that lives in this repository, in `project/`. **You do not need to use it.** An issue or a pull request is enough, and a maintainer will file the matching board item. If you are a maintainer or a coding agent working here, read [AGENTS.md](AGENTS.md) and [CONTRIBUTING_AGENT.md](CONTRIBUTING_AGENT.md) first: board work goes through the `kanbus` command only.

## Conduct

Be kind and be specific. Criticize the code and the design, not the person.

## License

By contributing you agree that your contribution is licensed under the [MIT License](LICENSE).
