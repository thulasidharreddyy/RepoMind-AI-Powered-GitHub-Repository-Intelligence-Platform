"""
RepoMind Backend – Structured Logging Setup
============================================
Uses structlog for structured JSON logging.

Why structured logging?
  - JSON logs can be parsed by log aggregators (Datadog, Loki, CloudWatch)
  - Every log entry includes timestamp, level, module, and context
  - Much easier to filter and search than plain text logs
  - In development, pretty-prints for readability
"""

import logging
import sys
import structlog
from app.core.config import settings


def setup_logging() -> None:
    """
    Configure structlog and standard library logging.
    Call this once at application startup in main.py.
    """

    log_level = getattr(logging, settings.log_level.upper(), logging.INFO)

    # Configure Python's standard library logging
    logging.basicConfig(
        format="%(message)s",
        stream=sys.stdout,
        level=log_level,
    )

    # Shared processors applied to every log event
    shared_processors = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_logger_name,
        structlog.stdlib.add_log_level,
        structlog.stdlib.PositionalArgumentsFormatter(),
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.processors.StackInfoRenderer(),
    ]

    if settings.is_development:
        # Pretty console output during development
        processors = shared_processors + [
            structlog.dev.ConsoleRenderer(colors=True)
        ]
    else:
        # JSON output for production log aggregation
        processors = shared_processors + [
            structlog.processors.dict_tracebacks,
            structlog.processors.JSONRenderer(),
        ]

    structlog.configure(
        processors=processors,
        wrapper_class=structlog.stdlib.BoundLogger,
        context_class=dict,
        logger_factory=structlog.stdlib.LoggerFactory(),
        cache_logger_on_first_use=True,
    )


def get_logger(name: str) -> structlog.stdlib.BoundLogger:
    """
    Get a named logger. Usage:
        logger = get_logger(__name__)
        logger.info("event", key="value")
    """
    return structlog.get_logger(name)
