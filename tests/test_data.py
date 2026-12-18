import shutil
from pathlib import Path

import pytest

from guest_ticket_routing import data
from guest_ticket_routing.config import PROJECT_ROOT, LISTINGS_FILENAME

FIXTURES = Path(__file__).parent / "fixtures"


def _ticket():
    return {
        "check_in_date": "2026-11-16",
        "check_out_date": "2026-11-19",
        "party_size": "2",
        "bedrooms": "0",
        "nightly_price": "92.00",
    }


def _listings():
    return {row["listing_id"]: row for row in data.load_listings(FIXTURES / "listings.csv")}


@pytest.mark.parametrize(
    "listing_id, failed",
    [
        ("LST-100001", None),
        ("LST-100002", None),  # exactly at the 120% ceiling: passes
        ("LST-100003", "price"),  # one cent over: fails
        ("LST-100004", None),
        ("LST-100005", "dates"),
        ("LST-100006", "guests"),
        ("LST-100007", "status"),
        ("LST-100008", "status"),
        ("LST-100010", "dates"),
    ],
)
def test_comparable_home_tests(listing_id, failed):
    failures = data.comparable_failures(_listings()[listing_id], _ticket())
    if failed is None:
        assert failures == []
    else:
        assert [f.split(":")[0] for f in failures] == [failed]


def test_rewriting_status_changes_nothing_else(tmp_path):
    path = tmp_path / "listings.csv"
    shutil.copy(FIXTURES / "listings.csv", path)
    before = path.read_bytes()
    data.write_listing_statuses(path, {"LST-100001": "on_hold"})
    after = path.read_bytes()
    assert after != before
    assert after.replace(b"2026-11-25,on_hold,True,4.70", b"2026-11-25,available,True,4.70") == before
    data.write_listing_statuses(path, {"LST-100001": "available"})
    assert path.read_bytes() == before


def test_real_listings_file_round_trips_unchanged(tmp_path):
    real = PROJECT_ROOT / LISTINGS_FILENAME
    if not real.exists():
        pytest.skip("The Lisbon open listings export is not in the project folder.")
    path = tmp_path / "listings.csv"
    shutil.copy(real, path)
    data.write_listing_statuses(path, {})
    assert path.read_bytes() == real.read_bytes()


def test_unknown_status_and_listing_are_refused(tmp_path):
    path = tmp_path / "listings.csv"
    shutil.copy(FIXTURES / "listings.csv", path)
    with pytest.raises(data.DataError):
        data.write_listing_statuses(path, {"LST-100001": "reserved"})
    with pytest.raises(data.DataError):
        data.write_listing_statuses(path, {"LST-999999": "on_hold"})
