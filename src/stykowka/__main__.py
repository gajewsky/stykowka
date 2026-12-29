"""CLI entry point for running the Stykówka scanning station."""

from __future__ import annotations

import logging

import uvicorn

from stykowka.config import get_settings


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    settings = get_settings()
    uvicorn.run(
        "stykowka.api:create_app",
        factory=True,
        host=settings.host,
        port=settings.port,
    )


if __name__ == "__main__":
    main()
