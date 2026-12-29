"""CLI entry point for running the Photo Archive scanning station."""

from __future__ import annotations

import logging

import uvicorn

from photo_archive.config import get_settings


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    settings = get_settings()
    uvicorn.run(
        "photo_archive.api:create_app",
        factory=True,
        host=settings.host,
        port=settings.port,
    )


if __name__ == "__main__":
    main()
