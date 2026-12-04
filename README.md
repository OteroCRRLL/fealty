# MyTube

A personal, fair, randomised YouTube feed built from your own subscriptions.

## Run

```
uv sync
uv run mytube
```

Then open http://127.0.0.1:8000 in the browser.

## Develop

```
uv run pytest          # tests (network tests are opt-in)
uv run ruff check .    # lint
uv run ruff format .   # format
```

## Docs

- Architecture: [docs/architecture.md](docs/architecture.md)
- Plan: [docs/plan.md](docs/plan.md)
- Status and decisions: [docs/PROJECT_STATUS.md](docs/PROJECT_STATUS.md)
