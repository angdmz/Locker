import os
from pathlib import Path

import pytest

from locker import image_wm as wm
from resilience.report import write_report

ROOT = Path(__file__).resolve().parents[1]
PHOTOS = ROOT / "testdata" / "photos"
REPORTS = ROOT / "reports"
KEY = bytes.fromhex(os.environ.get("LOCKER_TEST_KEY", "11" * 32))
RESULTS: list[dict] = []


@pytest.fixture(scope="session")
def corpus():
    paths = sorted(p for p in PHOTOS.glob("*") if p.suffix.lower() in {".jpg", ".jpeg", ".png"})
    if not paths:
        pytest.skip("no photos in testdata/photos")
    items = []
    for p in paths:
        token = wm.new_token()
        items.append((p, wm.encode(wm.embed(wm.load(p), token, KEY)), token))
    return items


def pytest_sessionfinish(session, exitstatus):
    if RESULTS:
        write_report(RESULTS, REPORTS)
