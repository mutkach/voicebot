"""Entrypoint for voicebot."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import sys
from pathlib import Path

from voicebot.bot.runner import MultiBotRunner
from voicebot.config import ConfigError, load_config


def _configure_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def main() -> None:
    config_path = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("config.toml")
    try:
        config = load_config(config_path=config_path)
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        sys.exit(1)

    _configure_logging(config.general.log_level)
    runner = MultiBotRunner(config)
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(runner.run())


if __name__ == "__main__":
    main()
