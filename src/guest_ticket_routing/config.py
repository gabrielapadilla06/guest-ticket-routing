"""Where the incident files live and the fixed incident rules.

Every path can be overridden with an environment variable, so tests and other
machines can point the tools at their own copies of the files.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]

TICKETS_FILENAME = "Lisbon Stranded Guest Tickets (16 Nov 2026).csv"
LISTINGS_FILENAME = "Lisbon Open Listings Export (16 Nov 2026).csv"

#: A comparable home costs at most 120% of the original nightly price.
PRICE_CEILING = Decimal("1.20")

#: A guest on a safety ticket hears from us at least this often until a human replies.
DEFAULT_CHECK_IN_SECONDS = 120.0


@dataclass(frozen=True)
class Settings:
    tickets_csv: Path
    listings_csv: Path
    state_dir: Path
    check_in_seconds: float


def get_settings() -> Settings:
    """Read the settings at call time, so a changed environment takes effect."""
    data_dir = Path(os.environ.get("GTR_DATA_DIR", PROJECT_ROOT))
    return Settings(
        tickets_csv=Path(os.environ.get("GTR_TICKETS_CSV", data_dir / TICKETS_FILENAME)),
        listings_csv=Path(os.environ.get("GTR_LISTINGS_CSV", data_dir / LISTINGS_FILENAME)),
        state_dir=Path(os.environ.get("GTR_STATE_DIR", data_dir / "state")),
        check_in_seconds=float(
            os.environ.get("GTR_CHECK_IN_SECONDS", DEFAULT_CHECK_IN_SECONDS)
        ),
    )
