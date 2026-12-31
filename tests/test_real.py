import os
from pathlib import Path

import pytest

from crosscheck import compare
from crosscheck.readers.axiom import read_axiom_report
from crosscheck.readers.policybench import read_policybench

REPORTS = os.getenv("CROSSCHECK_AXIOM_REPORTS")
BENCH = os.getenv("CROSSCHECK_POLICYBENCH")


@pytest.mark.skipif(not REPORTS, reason="CROSSCHECK_AXIOM_REPORTS is unset")
def test_reports():
    """For each readable report reproduce all verdicts under the stated tolerances."""
    paths = list(Path(REPORTS).rglob("*.json"))
    assert paths, "Supply a folder of reports"
    for path in paths:
        try:
            runs, verdicts = read_axiom_report(path)
        except ValueError as exc:
            if not str(exc).strip():
                pytest.fail("Report refusal needs an explanation")
            continue
        engines = {run.engine: (run, frame) for run, frame in runs}
        groups = {}
        for pair, limits in zip(verdicts.itertuples(), verdicts.attrs["tolerances"], strict=True):
            absolute, relative = limits
            if isinstance(absolute, dict):
                absolute = absolute[pair.question]
            key = pair.left, pair.right, absolute, relative
            if key not in groups:
                result = compare(
                    engines[pair.left], engines[pair.right], tolerance=absolute, relative=relative
                )
                groups[key] = result.rows.set_index(["case_id", "question"]).outcome
            if (groups[key].loc[pair.case_id, pair.question] == "within") != pair.match:
                pytest.fail("Stored verdict differs from comparison")


@pytest.mark.skipif(not BENCH, reason="CROSSCHECK_POLICYBENCH is unset")
def test_memory():
    """Read the published folder under the peak resident memory budget on Linux."""
    import resource

    runs = read_policybench(BENCH, country="xx", period="2041")
    if not runs or resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024 >= 2_000_000_000:
        pytest.fail("Expected a nonempty run within the memory budget")
