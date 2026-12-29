from __future__ import annotations

import time
from pathlib import Path

import pytest
from conftest import BASE, TOKEN
from fake_api import FakeApi, Fault

from basecrate.client import ApiError, BasecrateError, Client, DownloadError, is_safe_url, read_token

TASKS = "tblTasks000000003"
BUSY = {"error": {"type": "RATE_LIMIT_REACHED", "message": "Rate limit exceeded. Please try again later"}}
EXPIRED_CURSOR = {"error": {"type": "LIST_RECORDS_ITERATOR_NOT_AVAILABLE"}}


def test_records_are_read_across_pages(api: FakeApi, client: Client) -> None:
    records = client.records(BASE, TASKS)
    assert len({r["id"] for r in records}) == 240
    paths = api.paths(TASKS)
    assert len(paths) == 3
    assert all("pageSize=100" in p and "returnFieldsByFieldId=true" in p for p in paths)
    assert ["offset=" in p for p in paths] == [False, True, True]


def test_bases_are_read_across_pages(api: FakeApi, client: Client) -> None:
    for number in range(4):
        api.bases[f"appOther{number}"] = {"name": f"Other {number}", "tables": []}
    api.bases_page = 2
    assert [b["id"] for b in client.bases()] == list(api.bases)
    assert len(api.paths("/v0/meta/bases")) == 3


def test_429_waits_30_seconds_and_retries(api: FakeApi, client: Client, waits: list[float]) -> None:
    api.faults = [Fault(TASKS, 429, BUSY), Fault("offset", 429, BUSY)]
    assert len(client.records(BASE, TASKS)) == 240
    assert waits == [30, 30]


def test_429_honours_a_longer_retry_after(api: FakeApi, client: Client, waits: list[float]) -> None:
    api.faults = [
        Fault("bases", 429, BUSY, {"Retry-After": "45"}),
        Fault("bases", 429, BUSY, {"Retry-After": "2"}),
    ]
    client.bases()
    assert waits == [45, 30]


def test_429_gives_up_and_names_both_causes(api: FakeApi, client: Client, waits: list[float]) -> None:
    api.faults = [Fault("bases", 429, BUSY) for _ in range(10)]
    with pytest.raises(ApiError, match="monthly API calls") as error:
        client.bases()
    assert error.value.status == 429
    assert len(waits) == 5


def test_server_errors_back_off(api: FakeApi, client: Client, waits: list[float]) -> None:
    api.faults = [Fault("bases", status) for status in (500, 502, 503)]
    assert client.bases()
    assert waits == [1, 2, 4]


def test_an_expired_cursor_restarts_the_table(api: FakeApi, client: Client) -> None:
    api.faults = [Fault("offset", 422, EXPIRED_CURSOR)]
    assert len(client.records(BASE, TASKS)) == 240
    assert len(api.paths(TASKS)) == 2 + 3


def test_a_cursor_that_keeps_expiring_is_an_error(api: FakeApi, client: Client) -> None:
    api.faults = [Fault("offset", 422, EXPIRED_CURSOR) for _ in range(10)]
    with pytest.raises(ApiError, match="LIST_RECORDS_ITERATOR_NOT_AVAILABLE"):
        client.records(BASE, TASKS)


def test_a_repeated_cursor_does_not_loop(api: FakeApi, client: Client) -> None:
    page = {"records": [], "offset": "itrSame"}
    api.faults = [Fault(TASKS, 200, page) for _ in range(5)]
    with pytest.raises(ApiError, match="same page cursor"):
        client.records(BASE, TASKS)


@pytest.mark.parametrize(
    ("status", "body", "expected"),
    [
        (401, {"error": {"type": "AUTHENTICATION_REQUIRED"}}, "AIRTABLE_TOKEN"),
        (403, {"error": {"type": "INVALID_PERMISSIONS", "message": "No."}}, "schema.bases:read.*No\\."),
        (404, {"error": "NOT_FOUND"}, "Not found.*NOT_FOUND"),
        (418, b"<html>", "HTTP 418"),
    ],
)
def test_errors_are_not_retried(
    api: FakeApi, client: Client, waits: list[float], status: int, body: object, expected: str
) -> None:
    api.faults = [Fault("bases", status, body)]
    with pytest.raises(ApiError, match=expected):
        client.bases()
    assert waits == []


@pytest.mark.parametrize("body", [b"not json", [], {"bases": {}}, {"bases": [{"name": "no id"}]}])
def test_malformed_answers_are_errors(api: FakeApi, client: Client, body: object) -> None:
    api.faults = [Fault("bases", 200, body)]
    with pytest.raises(ApiError):
        client.bases()


def test_half_a_surrogate_pair_is_replaced(api: FakeApi, client: Client) -> None:
    api.faults = [Fault("bases", 200, b'{"bases": [{"id": "appX", "name": "cut \\uD83D"}]}')]
    client.bases()[0]["name"].encode("utf-8")


def test_an_unreachable_api_is_reported(waits: list[float]) -> None:
    client = Client(TOKEN, "http://127.0.0.1:19059", sleep=waits.append)  # nothing listens here
    with pytest.raises(ApiError, match="Cannot reach the API"):
        client.bases()
    # The waits between tries double. Pacing waits lie in between and depend on how fast the machine is.
    backoff = [1.0, 2.0, 4.0, 8.0, 16.0]
    assert [w for w in waits if w in backoff] == backoff


def test_api_redirects_are_not_followed(api: FakeApi, client: Client) -> None:
    api.faults = [Fault("bases", 302, {}, {"Location": f"{api.url}/elsewhere"})]
    with pytest.raises(ApiError, match="redirect"):
        client.bases()
    assert api.paths("elsewhere") == []


def test_requests_stay_under_five_per_second(api: FakeApi) -> None:
    api.rate_limit = True
    waits: list[str] = []
    client = Client(TOKEN, api.url, log=waits.append)
    started = time.monotonic()
    for _ in range(12):
        client.tables(BASE)
    assert waits == []  # the fake sends 429 for a sixth request within one second
    assert time.monotonic() - started > 2


def test_download_does_not_send_the_token(api: FakeApi, client: Client, tmp_path: Path) -> None:
    size, _ = client.download(api.link("attBrief000000003"), tmp_path / "brief.txt", None)
    assert (tmp_path / "brief.txt").read_bytes() == api.files["attBrief000000003"]
    assert size == len(api.files["attBrief000000003"])
    path, headers = api.requests[-1]
    assert path.startswith("/files/")
    assert TOKEN not in str(headers)


def test_a_cut_off_download_is_retried(api: FakeApi, client: Client, tmp_path: Path) -> None:
    api.faults = [Fault("/files/", 200, truncate=True)]
    client.download(api.link("attBrief000000003"), tmp_path / "brief.txt", None)
    assert (tmp_path / "brief.txt").read_bytes() == api.files["attBrief000000003"]
    assert len(api.paths("/files/")) == 2
    assert [p.name for p in tmp_path.iterdir()] == ["brief.txt"]


def test_an_expired_link_is_refused(api: FakeApi, client: Client, tmp_path: Path) -> None:
    api.link_seconds = -1
    with pytest.raises(DownloadError, match="410") as error:
        client.download(api.link("attBrief000000003"), tmp_path / "brief.txt", None)
    assert error.value.refused


@pytest.mark.parametrize("url", ["file:///etc/passwd", "ftp://example.com/x", "http://example.com/x", ""])
def test_unsafe_links_are_not_opened(client: Client, tmp_path: Path, url: str) -> None:
    with pytest.raises(DownloadError, match="https"):
        client.download(url, tmp_path / "x", None)


def test_safe_urls() -> None:
    assert is_safe_url("https://api.airtable.com")
    assert is_safe_url("http://127.0.0.1:19040")
    assert is_safe_url("http://[::1]:19040")
    assert not is_safe_url("http://127.0.0.1.example.com")
    assert not is_safe_url("https://")
    with pytest.raises(BasecrateError, match="--api-url"):
        Client(TOKEN, "http://example.com")


def test_token_is_read_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AIRTABLE_TOKEN", f" {TOKEN}\n")
    assert read_token() == TOKEN
    monkeypatch.delenv("AIRTABLE_TOKEN")
    with pytest.raises(BasecrateError, match="AIRTABLE_TOKEN is not set"):
        read_token()


def test_a_broken_token_is_not_repeated(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AIRTABLE_TOKEN", "patSecret\nX-Other: 1")
    with pytest.raises(BasecrateError) as error:
        read_token()
    assert "patSecret" not in str(error.value)
    assert TOKEN not in repr(Client(TOKEN, "http://127.0.0.1:19059"))
