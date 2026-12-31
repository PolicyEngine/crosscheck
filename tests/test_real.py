"""Checks on real files. They print and store no figures."""

import os
import resource
import sys
from pathlib import Path

import pytest

from crosscheck import IncompleteReport, compare, read_axiom_report, read_policybench

REPORTS = os.getenv("CROSSCHECK_AXIOM_REPORTS")
BENCH = os.getenv("CROSSCHECK_POLICYBENCH")


def read(path):
    """Read a report, supplying a unit and a period only where the report states none."""
    given = {}
    while True:
        try:
            return read_axiom_report(path, publishable=False, **given)
        except IncompleteReport:
            return None
        except ValueError as problem:
            known = {
                "Supply period": ("period", "2041"),
                "Supply entity_type": ("entity_type", "x"),
            }
            name, value = next((v for k, v in known.items() if k in str(problem)), (None, None))
            if name is None or name in given:
                raise
            given[name] = value


@pytest.mark.skipif(not REPORTS, reason="CROSSCHECK_AXIOM_REPORTS is unset")
def test_reports():
    """Every readable report's stored verdicts follow from compare and its own tolerances."""
    checked = 0
    for path in sorted(Path(REPORTS).glob("axiom-*.json")):
        if (found := read(path)) is None:
            continue
        runs, verdicts = found
        engines = {run.engine: (run, frame) for run, frame in runs}
        seen = {}
        for pair, limits in zip(verdicts.itertuples(), verdicts.attrs["tolerances"], strict=True):
            absolute, relative = limits
            if absolute is None:  # the report doesn't say how it judged this pair
                continue
            key = pair.left, pair.right, absolute, relative
            if key not in seen:
                sides = engines[pair.left], engines[pair.right]
                result = compare(*sides, tolerance=absolute, relative=relative)
                seen[key] = result.rows.set_index(["case_id", "question"]).outcome
            if (seen[key].loc[(pair.case_id, pair.question)] == "within") != pair.match:
                pytest.fail(f"A stored verdict in {path.name} differs from compare")
            checked += 1
    assert checked, "No report in that folder could be read"


@pytest.mark.skipif(not BENCH, reason="CROSSCHECK_POLICYBENCH is unset")
def test_memory():
    """The published folder reads in under 2 GB."""
    assert read_policybench(BENCH, publishable=True, country="xx", period="2041")
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    assert peak * (1 if sys.platform == "darwin" else 1024) < 2e9
