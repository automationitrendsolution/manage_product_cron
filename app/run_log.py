"""The start and result blocks of a run: what a person reads first in the log."""

from __future__ import annotations

import time
from collections.abc import Sequence
from typing import Any

from .exceptions import ManageProductsError
from .logging_config import get_logger

logger = get_logger("run")

_LINE = "=" * 70

class RunLog:
    def __init__(self) -> None:
        self._started = time.monotonic()

    def start(self, what: str) -> None:
        logger.info(_LINE)
        logger.info("START    : %s", what)
        logger.info(_LINE)

    def success(self, lines: Sequence[tuple[str, str]]) -> None:
        self._block(logger.info, [("RESULT", "SUCCESS"), *lines, ("Time", self._took())])

    def failure(self, exc: BaseException) -> None:
        if isinstance(exc, ManageProductsError):
            problem, advice = str(exc), exc.advice
        else:
            problem = f"Unexpected error: {type(exc).__name__}: {exc}"
            advice = "Send the lines above to a developer"
        self._block(logger.error, [
            ("RESULT", "FAILED"),
            ("Problem", _one_line(problem)),
            ("Do this", advice),
            ("Database", "Not changed. The data from earlier runs is still there"),
            ("Time", self._took()),
        ])

    def _took(self) -> str:
        seconds = round(time.monotonic() - self._started)
        minutes, seconds = divmod(seconds, 60)
        return f"{minutes} min {seconds} s" if minutes else f"{seconds} s"

    @staticmethod
    def _block(log: Any, lines: Sequence[tuple[str, str]]) -> None:
        log(_LINE)
        for label, text in lines:
            log("%-9s: %s", label, text)
        log(_LINE)


def _one_line(text: str, limit: int = 400) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[: limit - 3] + "..."
