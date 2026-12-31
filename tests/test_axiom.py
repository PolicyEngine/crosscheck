import json
from dataclasses import asdict
from functools import partial

import pytest

from crosscheck import compare
from crosscheck.readers import axiom
from crosscheck.readers.axiom import IncompleteReport

read_axiom_report = partial(axiom.read_axiom_report, publishable=True)

CASE = {
    "case_id": "garden",
    "metadata": {"axiom_entity": "Tax Unit"},
    "concept": "seeds",
    "axiom": True,
    "policyengine": 1,
}
PAIR = {
    "case_id": "pond",
    "left_engine": "alpha",
    "right_engine": "beta",
    "left_errors": [],
    "right_errors": [],
    "mismatches": [{"concept": "fish", "left": None, "right": 5}],
}


def report(tmp_path, case=CASE, **updates):
    path = tmp_path / "garden.json"
    data = {"cases": [case], "case_count": 1, "validation_year": 2041, "tolerance": 0}
    path.write_text(json.dumps(data | updates))
    return path


def test_columns(tmp_path):
    """One Axiom row serves both pairs, and report paths stay private."""
    case = CASE | {
        "taxsim_2037": 4,
        "axiom_vs_policyengine": {"difference": 0, "match": True},
        "axiom_vs_taxsim_2037": {"difference": -3, "match": False},
    }
    provenance = {
        "generated_at": "2041-04-03T05:06:07Z",
        "engine": {
            "axiom_rules_engine_sha": "abcdef1",
            "axiom_rules_engine_version": "7.2",
            "binary": "/private/file",
        },
        "oracle": {"name": "policyengine", "policyengine_us": "8.1", "policyengine_core": "~/x"},
        "rulespecs": [{"repo": "garden/rulespec-xx", "sha": "abcdef2", "path": "/private/rule"}],
    }
    path = report(tmp_path, case, provenance=provenance, summary={"comparison_count": 2})
    runs, table = read_axiom_report(path)
    assert [r.law for r, _ in runs] == ["2041", "2041", "2037"]
    assert runs[0][1].entity_type.item() == "tax_unit"
    assert [r.release for r, _ in runs] == ["7.2", "8.1", None]
    assert runs[0][0].packages == {
        "axiom_rules_engine": "7.2",
        "axiom_rules_engine_commit": "abcdef1",
        "rulespec-xx": "abcdef2",
    }
    assert runs[1][0].packages == {"policyengine_us": "8.1"}
    assert runs[2][0].packages == {}
    assert runs[0][0].made_on == "2041-04-03T05:06:07Z"
    for run, _ in runs:
        assert "/private" not in json.dumps(asdict(run)) and "~" not in json.dumps(asdict(run))
    assert list(table.match) == [True, False]
    for right, flag in zip(runs[1:], table.match, strict=True):
        assert (compare(runs[0], right, tolerance=0).rows.outcome.item() == "within") == flag


def test_optional_verdict(tmp_path):
    """Two columns may have a case verdict or no verdict at all."""
    assert read_axiom_report(report(tmp_path))[1].empty
    _, table = read_axiom_report(report(tmp_path, CASE | {"difference": 0, "match": True}))
    assert table.match.item()
    limits = {"absolute": 0.5, "relative": 0.1}
    _, table = read_axiom_report(report(tmp_path, CASE | {"match": True}, tolerance=limits))
    assert table.attrs["tolerances"] == [(0.5, 0.1)]


def test_tolerance_of_a_concept(tmp_path):
    """An entry without a tolerance takes its concept's, and then the report's."""
    entries = [{"concept": q, "left": 1, "right": 1} for q in ("water", "mud")]
    concepts = [{"id": "water", "tolerance": 3, "relative_tolerance": 0.2}]
    case = PAIR | {"matches": entries, "mismatches": []}
    path = report(tmp_path, case, concepts=concepts)
    _, table = read_axiom_report(path, entity_type="person")
    assert table.attrs["tolerances"] == [(3, 0.2), (0, 0)]
    path = report(tmp_path, case, concepts=concepts, tolerance=None)
    _, table = read_axiom_report(path, entity_type="person")
    assert table.attrs["tolerances"] == [(3, 0.2), (None, 0)]


def test_pairs(tmp_path):
    """Keep side names, tolerances, nulls and errors without guessing the law."""
    entry = {"concept": "water", "left": 9, "right": 10, "tolerance": 0, "relative_tolerance": 0.1}
    path = report(tmp_path, PAIR | {"matches": [entry]}, validation_year=None)
    runs, table = read_axiom_report(path, entity_type="family", period="2042")
    assert [r.engine for r, _ in runs] == ["alpha", "beta"]
    assert runs[0][0].law is None
    assert runs[0][1].reason.iloc[1] == "the report holds no value"
    assert list(table.match) == [True, False]
    assert table.attrs["tolerances"][0] == (0, 0.1)
    result = compare(*runs, tolerance=0, relative=0.1)
    assert list(result.rows.outcome) == ["right_only", "within"]
    path = report(tmp_path, PAIR | {"right_errors": "failed"})
    runs, _ = read_axiom_report(path, entity_type="person")
    assert runs[1][1].status.item() == "error"
    assert runs[1][1].reason.item() == "failed"


@pytest.mark.parametrize(
    "updates, hint",
    [
        ({"cases": None}, "missing cases"),
        ({"case_count": 2}, "case_count"),
        ({"dashboard_truncation": {"shown": 1}}, "dashboard_truncation"),
        ({"summary": {"comparison_count": 2}}, "comparison_count"),
        ({"cases": [CASE | {"axiom_vs_taxsim": {}}]}, "missing engine"),
        ({"cases": [PAIR | {"mismatches": [{"left": 1}]}]}, "missing left or right"),
        ({"cases": [PAIR | {"mismatches": []}]}, "no comparison values"),
    ],
)
def test_incomplete(tmp_path, updates, hint):
    """Every sign of truncation or a missing side must identify the failed check."""
    with pytest.raises(IncompleteReport, match="Supply a complete report.*" + hint):
        read_axiom_report(report(tmp_path, **updates), entity_type="family")


def test_arguments(tmp_path):
    """Demand an explicit period and unit when absent, consistent dates and numeric answers."""
    with pytest.raises(ValueError, match="Supply period"):
        read_axiom_report(report(tmp_path, validation_year=None))
    with pytest.raises(ValueError, match="Use a period equal"):
        read_axiom_report(report(tmp_path), period="2042")
    with pytest.raises(ValueError, match="Supply entity_type"):
        read_axiom_report(report(tmp_path, PAIR))
    with pytest.raises(ValueError, match="Supply a number"):
        read_axiom_report(report(tmp_path, CASE | {"axiom": "1"}))


def test_invalid_pairs(tmp_path):
    """Require usable entries even when a side reports errors."""
    case = PAIR | {"matches": [{"left": 1, "right": 1}]}
    with pytest.raises(IncompleteReport, match="Supply a complete report.*concept"):
        read_axiom_report(report(tmp_path, case), entity_type="family")
    case = PAIR | {"left_errors": "failed", "matches": None}
    with pytest.raises(IncompleteReport, match="supply a list for matches"):
        read_axiom_report(report(tmp_path, case), entity_type="family")
    case = CASE | {"axiom": float("inf")}
    with pytest.raises(ValueError, match="Supply only finite"):
        read_axiom_report(report(tmp_path, case))
