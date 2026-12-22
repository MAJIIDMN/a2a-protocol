# Contributing

Issues and pull requests are welcome. The project is pre-alpha, so open an issue before starting
on anything large.

## Setup

You need Python 3.12 or newer and [uv](https://docs.astral.sh/uv/).

```bash
make setup                 # install the package, dev tools and all extras
uv run pre-commit install  # ruff, gitleaks and file checks on every commit
make check                 # ruff, mypy --strict, pytest
```

Tests that need PostgreSQL read `A2A_TEST_POSTGRES_URL` (see `.env.example`) and are skipped
when it is not set. CI runs them against a PostgreSQL 16 service.

## Changing an extension

The documents in `spec/extensions/` are the contract. Change the document in the same pull request
as the code, and follow the versioning rules in [spec/README.md](spec/README.md): a breaking
change gets a new extension URI.

## Changing a command or MCP tool

[docs/cli.md](docs/cli.md) lists every `a2a` and `a2a-hub` command and every MCP tool. Add a line
there when you add one, and give each command and argument a `help=` text;
`tests/test_cli_reference.py` fails otherwise.

## Commits and pull requests

- One logical change per commit, written as a
  [Conventional Commit](https://www.conventionalcommits.org/en/v1.0.0/), for example
  `feat(inbox): add Ack method`.
- New behaviour comes with tests. Extension methods need a success test, an auth failure test and
  a test that another agent cannot read the data.
- Never commit keys, tokens or `.env` files. The pre-commit hooks and CI run gitleaks.
- Contributions are accepted under the [Apache License 2.0](LICENSE), the project's license
  (section 5 of the license covers what you submit).
