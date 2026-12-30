"""Load the in-memory data sets when the server starts instead of on the first request."""

from __future__ import annotations

import logging
import threading

logger = logging.getLogger(__name__)


def _warm_up() -> None:
    from .places import get_gazetteer
    from .stations import get_station_index

    try:
        len(get_gazetteer())
        get_station_index()
    except Exception:  # e.g. migrations have not been run yet
        logger.info("Skipped warm-up; data will be loaded on first use.", exc_info=True)


def warm_up_in_background() -> None:
    threading.Thread(target=_warm_up, name="planner-warm-up", daemon=True).start()
