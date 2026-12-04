"""Entry point: ``uv run mytube`` or ``python -m mytube``."""

from __future__ import annotations

import uvicorn

from mytube.config import load_settings
from mytube.logging_setup import setup_logging
from mytube.web.app import create_app


def main() -> None:
    settings = load_settings()
    setup_logging(settings.logging)
    app = create_app(settings)
    # log_config=None keeps our own logging setup instead of uvicorn's; access_log=False
    # because the app already logs every request (with its duration).
    uvicorn.run(
        app,
        host=settings.server.host,
        port=settings.server.port,
        log_config=None,
        access_log=False,
    )


if __name__ == "__main__":
    main()
