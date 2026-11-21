"""Structured JSON logs. Secrets are never passed to the logger; a redactor guards known keys."""

from __future__ import annotations

import logging
import sys

import structlog

SECRET_KEYS = {"qwen_token", "token", "api_key", "authorization", "author_hash_salt", "password"}


def _redact(_, __, event_dict):
    for k in list(event_dict):
        if k.lower() in SECRET_KEYS:
            event_dict[k] = "***"
    return event_dict


def setup_logging(level: str = "INFO", json: bool = True) -> None:
    logging.basicConfig(stream=sys.stderr, level=level, format="%(message)s")
    for noisy in ("httpx", "httpcore", "apscheduler"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            _redact,
            structlog.processors.JSONRenderer(ensure_ascii=False) if json else structlog.dev.ConsoleRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(logging.getLevelName(level)),
        logger_factory=structlog.PrintLoggerFactory(file=sys.stderr),
    )
