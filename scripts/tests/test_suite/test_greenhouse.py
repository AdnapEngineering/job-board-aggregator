"""
Offline tests for the Greenhouse rate limiting (GreenhouseClient) and the
per-status failure counts in fetch_all_jobs. No network and no real waiting.

Run from the repository root:
    python -m scripts.tests.test_suite.test_greenhouse
"""

import contextlib
import io
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import scraper
from scraper import GREENHOUSE_GIVE_UP_AFTER, GreenhouseClient, fetch_all_jobs


class FakeResponse:
    def __init__(self, status=200, headers=None, jobs=()):
        self.status_code = status
        self.headers = headers or {}
        self.jobs = list(jobs)

    def json(self):
        return {"jobs": self.jobs}


class FakeLimiter:
    def __init__(self):
        self.waits = 0
        self.pauses = []

    def wait(self):
        self.waits += 1

    def pause(self, seconds):
        self.pauses.append(seconds)


def client_for(*responses):
    """A client that gets these responses in order; the last one repeats."""
    queue = list(responses)

    def get(url, **kwargs):
        return queue.pop(0) if len(queue) > 1 else queue[0]

    return GreenhouseClient(get=get, limiter=FakeLimiter())


def test_refusal_is_retried_until_it_clears():
    client = client_for(FakeResponse(429), FakeResponse(403), FakeResponse(200))
    assert client.get("u").status_code == 200
    assert client.limiter.pauses == [15, 30], client.limiter.pauses
    assert client.limiter.waits == 3


def test_retry_after_is_honoured_up_to_the_maximum():
    client = client_for(
        FakeResponse(429, {"Retry-After": "45"}),
        FakeResponse(429, {"Retry-After": "9999"}),
        FakeResponse(429, {"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"}),
        FakeResponse(200),
    )
    assert client.get("u").status_code == 200
    assert client.limiter.pauses == [45, 120, 60], client.limiter.pauses


def test_missing_board_is_not_retried():
    client = client_for(FakeResponse(404))
    assert client.get("u").status_code == 404
    assert client.limiter.waits == 1 and client.limiter.pauses == []


def test_lasting_block_gives_up():
    client = client_for(FakeResponse(429))
    with contextlib.redirect_stdout(io.StringIO()) as out:
        for _ in range(GREENHOUSE_GIVE_UP_AFTER):
            client.get("u")
        sent = client.limiter.waits
        assert client.get("u").status_code == 429
    assert client.limiter.waits == sent, "still sending after giving up"
    assert out.getvalue().count("skipping the rest") == 1, out.getvalue()


def test_an_answer_resets_the_give_up_count():
    client = client_for(*[FakeResponse(429)] * 4, FakeResponse(200))
    client.get("u")
    assert client.refused_in_a_row == 1
    client.get("u")
    assert client.refused_in_a_row == 0


def test_failures_are_counted_by_status_and_refusals_are_not_dead():
    answers = {
        "good": FakeResponse(200, jobs=[{"title": "Engineer", "absolute_url": "https://x/1"}]),
        "empty": FakeResponse(200),
        "gone": FakeResponse(404),
        "refused": FakeResponse(429),
    }
    saved = []
    originals = scraper.GREENHOUSE_CLIENT, scraper.load_dead_slugs, scraper.save_dead_slugs
    scraper.GREENHOUSE_CLIENT = GreenhouseClient(
        get=lambda url, **kwargs: answers[url.split("/")[-2]], limiter=FakeLimiter()
    )
    scraper.load_dead_slugs = lambda platform: set()
    scraper.save_dead_slugs = lambda platform, slugs: saved.append(slugs)
    try:
        with contextlib.redirect_stdout(io.StringIO()) as out:
            active, jobs = fetch_all_jobs(set(answers), scraper.fetch_company_jobs_greenhouse, "GREENHOUSE")
    finally:
        scraper.GREENHOUSE_CLIENT, scraper.load_dead_slugs, scraper.save_dead_slugs = originals
    assert active == {"good": 1} and len(jobs) == 1, active
    assert saved == [{"gone"}], saved
    line = next(l for l in out.getvalue().splitlines() if "by status" in l)
    assert all(part in line for part in ("200: 1", "404: 1", "429: 1")), line


def run_unit_tests():
    tests = [v for k, v in globals().items() if k.startswith("test_") and callable(v)]
    passed, failed = 0, []
    for t in tests:
        try:
            t()
            print(f"  PASS  {t.__name__}")
            passed += 1
        except AssertionError as e:
            print(f"  FAIL  {t.__name__}: {e}")
            failed.append(t.__name__)
    return passed, failed


def main():
    passed, failed = run_unit_tests()
    print(f"Greenhouse unit tests: {passed} passed, {len(failed)} failed")
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
