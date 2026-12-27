from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from conftest import BASE, TOKEN
from fake_api import FakeApi, Fault, edit_sample

import basecrate
from basecrate import client as client_module
from basecrate.cli import main


@pytest.fixture(autouse=True)
def environment(api: FakeApi, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(client_module, "MIN_INTERVAL", 0)
    monkeypatch.setenv("AIRTABLE_TOKEN", TOKEN)
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.chdir(tmp_path)


def run(api: FakeApi, command: str, *args: str) -> int:
    return main([command, "--api-url", api.url, "--retry-wait", "0", *args])


def output(capsys: pytest.CaptureFixture[str]) -> Any:
    return json.loads(capsys.readouterr().out)


def test_bases(api: FakeApi, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(api, "bases") == 0
    assert "appStudio00000001  Studio projects  create" in capsys.readouterr().out
    assert run(api, "bases", "--json") == 0
    assert output(capsys)["bases"] == [{"id": BASE, "name": "Studio projects", "permissionLevel": "create"}]


def test_pull_then_diff(api: FakeApi, capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    assert run(api, "pull", BASE) == 0
    text = capsys.readouterr()
    assert "Projects        5      5" in text.out
    assert "4 files downloaded" in text.out
    assert "Reading Tasks" in text.err
    assert (tmp_path / "backup" / BASE / "index.html").is_file()

    edit_sample(api.bases)
    assert run(api, "pull", BASE, "--json") == 0
    [base] = output(capsys)["bases"]
    assert base["files_downloaded"] == 1

    assert main(["diff", f"backup/{BASE}"]) == 1
    text = capsys.readouterr()
    assert "Status: Active -> Done" in text.out
    assert "Files: harbour.png, brief.txt -> harbour.png, brief.txt, invoice-2031.txt" in text.out
    assert "records: 1 added, 1 removed, 1 changed" in text.out
    assert main(["diff", f"backup/{BASE}", "--json"]) == 1
    assert output(capsys)["summary"]["changed"] == 1
    assert main(["diff", f"backup/{BASE}", f"backup/{BASE}"]) == 0
    assert "No differences" in capsys.readouterr().out


def test_a_missing_file_gives_exit_code_1(api: FakeApi, capsys: pytest.CaptureFixture[str]) -> None:
    del api.files["attBrief000000003"]
    assert run(api, "pull", BASE) == 1
    assert "missing: brief.txt (Projects, recProject0000000): HTTP 404" in capsys.readouterr().out


def test_one_failing_base_does_not_stop_the_others(api: FakeApi, capsys: pytest.CaptureFixture[str]) -> None:
    api.bases = {"appBroken": copy.deepcopy(api.bases[BASE]), **api.bases}
    api.faults = [Fault("appBroken/tables", 403)]
    assert run(api, "pull", "--all", "--json") == 1
    result = output(capsys)
    assert [b["base_id"] for b in result["bases"]] == [BASE]
    assert [e["base_id"] for e in result["errors"]] == ["appBroken"]


def test_errors_give_exit_code_2(
    api: FakeApi, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    assert run(api, "pull") == 2
    assert run(api, "pull", BASE, "--all") == 2
    assert run(api, "pull", "appUnknown") == 2
    assert "Access denied" in capsys.readouterr().err
    assert main(["diff", "nowhere"]) == 2
    monkeypatch.setenv("AIRTABLE_TOKEN", "patWrong")
    assert run(api, "pull", BASE) == 2
    assert "The token was not accepted" in capsys.readouterr().err
    monkeypatch.delenv("AIRTABLE_TOKEN")
    assert run(api, "bases") == 2
    for wrong in (["pull", "tblX"], ["bases", "--retry-wait", "nan"], []):
        with pytest.raises(SystemExit) as stop:
            main(wrong)
        assert stop.value.code == 2


def test_the_token_is_never_printed(api: FakeApi, capsys: pytest.CaptureFixture[str]) -> None:
    api.faults = [Fault("bases", 429), Fault("tables", 503), Fault("/tblTasks", 403)]
    run(api, "pull", BASE)
    run(api, "pull", BASE, "--json")
    run(api, "bases")
    text = capsys.readouterr()
    assert "429" in text.err
    assert TOKEN not in text.out + text.err


def test_control_characters_in_names_are_not_printed(
    api: FakeApi, capsys: pytest.CaptureFixture[str]
) -> None:
    api.bases[BASE]["name"] = "Bad\x1b[2Jname"
    run(api, "pull", BASE)
    text = capsys.readouterr()
    assert "\x1b" not in text.out + text.err


def test_module_and_version() -> None:
    done = subprocess.run(
        [sys.executable, "-m", "basecrate", "--version"], capture_output=True, text=True, env=os.environ
    )
    assert (done.returncode, done.stdout.strip()) == (0, f"basecrate {basecrate.__version__}")
