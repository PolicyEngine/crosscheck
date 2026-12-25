"""Check provenance on synthetic exports and keep generated reports out of the tree."""

import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    ("script", "fixture"),
    [("axiom_oracles_census", "axiom_oracles"), ("keycheck_differential", "keycheck/results")],
)
def test_evidence_provenance(tmp_path, script, fixture):
    out = tmp_path / "report.json"
    before = datetime.now(timezone.utc).date().isoformat()
    subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / f"{script}.py"),
            str(ROOT / "tests" / "fixtures" / fixture),
            "--source-commit",
            "a" * 40,
            "--out",
            str(out),
        ],
        check=True,
        cwd=tmp_path,
    )
    report = json.loads(out.read_text())
    assert report["source"]["commit"] == "a" * 40
    assert report["date"] in (before, datetime.now(timezone.utc).date().isoformat())
    assert (
        report["crosscheck_commit"]
        == subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    )


def test_generated_reports_are_untracked():
    tracked = subprocess.check_output(
        [
            "git",
            "ls-files",
            "evidence/axiom_oracles_round_trips.json",
            "evidence/keycheck_differential.json",
        ],
        cwd=ROOT,
        text=True,
    )
    assert not tracked


def test_git_ignores_the_evidence_folder():
    ignored = subprocess.run(["git", "check-ignore", "-q", "evidence/any.json"], cwd=ROOT)
    assert ignored.returncode == 0
