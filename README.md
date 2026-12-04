# MyTube

A personal, fair, randomised YouTube feed built from your own subscriptions.

## Run

```
uv sync
uv run mytube
```

Then open http://127.0.0.1:8000 in the browser.

### Desktop shortcut (Windows)

```
powershell -ExecutionPolicy Bypass -File scripts\install-shortcut.ps1
```

This creates a **MyTube** shortcut on the desktop. Double-clicking it:

- starts the app in a minimized window called "MyTube", unless it is already running;
- opens it in Brave, or in the default browser if Brave isn't installed.

Close the "MyTube" window to stop the app.

### Settings

The **Settings** page changes the main feed options without editing files. Changes are stored in
`data/settings.json` on top of `config.toml`, and "Reset to defaults" removes them.
Everything else is configured in `config.toml`.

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
