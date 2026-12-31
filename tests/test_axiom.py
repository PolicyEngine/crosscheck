import json
from dataclasses import asdict
from functools import partial

import pytest

from crosscheck import compare
from crosscheck.readers import axiom
from crosscheck.readers.axiom import IncompleteReport

read_axiom_report = partial(axiom.read_axiom_report, case_set="hedges", publishable=True)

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
    count = len(case.get("matches") or []) + len(case.get("mismatches", []))
    data = {"cases": [case], "case_count": 1, "validation_year": 2041, "tolerance": 0}
    if "left_engine" in case:
        data["summary"] = {"comparison_count": count}
    path.write_text(json.dumps(data | updates))
    return path


def limits_of(table):
    return list(zip(table.tolerance, table.relative))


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
            "axiom_built_by": "robin.smith",
            "axiom_rules_engine_version": "7.2",
            "binary": "/private/file",
        },
        "oracle": {"name": "policyengine", "policyengine_us": "8.1", "policyengine_core": "~/x"},
        "policyengine_host": "robins-laptop.local",
        "rulespecs": [{"repo": "garden/rulespec-xx", "sha": "abcdef2", "path": "/private/rule"}],
    }
    path = report(tmp_path, case, provenance=provenance, summary={"comparison_count": 2})
    runs, table = read_axiom_report(path)
    assert [r.law for r, _ in runs] == ["2041", "2041", "2037"]
    assert runs[0][1].entity_type.item() == "tax_unit"
    assert [r.release for r, _ in runs] == ["7.2", "8.1", None]
    assert runs[0][0].packages == {
        "axiom_rules_engine_version": "7.2",
        "axiom_rules_engine_sha": "abcdef1",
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
    assert limits_of(table) == [(0.5, 0.1)]


def test_tolerance_of_a_concept(tmp_path):
    """An entry without a tolerance takes its concept's, and then the report's."""
    entries = [{"concept": q, "left": 1, "right": 1} for q in ("water", "mud")]
    concepts = [{"id": "water", "tolerance": 3, "relative_tolerance": 0.2}]
    case = PAIR | {"matches": entries, "mismatches": []}
    path = report(tmp_path, case, concepts=concepts)
    _, table = read_axiom_report(path, entity_type="person")
    assert limits_of(table) == [(3, 0.2), (0, 0)]
    path = report(tmp_path, case, concepts=concepts, tolerance=None)
    _, table = read_axiom_report(path, entity_type="person")
    assert table.tolerance.isna().tolist() == [False, True]


def test_pairs(tmp_path):
    """Keep side names, tolerances, nulls and errors without guessing the law."""
    entry = {"concept": "water", "left": 9, "right": 10, "tolerance": 0, "relative_tolerance": 0.1}
    path = report(tmp_path, PAIR | {"matches": [entry]}, validation_year=None)
    runs, table = read_axiom_report(path, entity_type="family", period="2042")
    assert [r.engine for r, _ in runs] == ["alpha", "beta"]
    assert runs[0][0].law is None
    assert runs[0][1].reason.iloc[1] == "the report holds no value"
    assert list(table.match) == [True, False]
    assert limits_of(table)[0] == (0, 0.1)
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
        ({"cases": [], "case_count": 0}, "missing cases"),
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


def test_case_set_is_the_callers(tmp_path):
    """A suite keeps its name when its households change, so it never names them."""
    with pytest.raises(TypeError, match="case_set"):
        axiom.read_axiom_report(report(tmp_path), publishable=True)
    runs, _ = read_axiom_report(report(tmp_path, suite="weekly"))
    assert {run.case_set for run, _ in runs} == {"hedges"}


def test_year_of_a_case(tmp_path):
    """One label can't cover answers for two years."""
    cases = [CASE | {"validation_year": 2041}, CASE | {"case_id": "b", "validation_year": 2044}]
    with pytest.raises(ValueError, match="Split the report by year"):
        read_axiom_report(report(tmp_path, cases=cases, case_count=2))
    for field, other in (
        ("tax_year", "2044-45"),
        ("fiscal_year", "2042-43"),
        ("period", "2042-07"),
        ("period", 2044),
        ("period", "2041-07-01"),
        ("period", "FY2041"),
    ):
        with pytest.raises(ValueError, match=f"another {field}"):
            read_axiom_report(report(tmp_path, CASE | {field: other}))
    for own in ({"validation_year": "2041"}, {"validation_year": None}, {"tax_year": "2041-42"}):
        (_, frame), *_ = read_axiom_report(report(tmp_path, CASE | own))[0]
        assert frame.period.item() == "2041"
    path = report(tmp_path, CASE | {"validation_year": 2041}, validation_year=None)
    assert read_axiom_report(path, period="2041")
    (_, frame), *_ = read_axiom_report(report(tmp_path, CASE | {"period": "2041-07"}))[0]
    assert frame.period.item() == "2041-07"
    path = report(tmp_path, CASE | {"period": "2041-07"}, validation_year=None)
    with pytest.raises(ValueError, match="another period"):
        read_axiom_report(path, period="2041-04")
    assert read_axiom_report(path, period="2041-07")
    case = PAIR | {"period": "2041-07", "matches": [], "right_errors": []}
    verdicts = read_axiom_report(report(tmp_path, case), entity_type="person")[1]
    assert list(verdicts.period) == ["2041-07"]


def test_mismatches_without_a_count(tmp_path):
    """A report that lists only mismatches must state how many comparisons it made."""
    path = report(tmp_path, PAIR, summary={})
    with pytest.raises(IncompleteReport, match="no matches and no comparison_count"):
        read_axiom_report(path, entity_type="person")
    counts = {"match_count": 9, "mismatch_count": 1}
    for case in (PAIR, PAIR | {"matches": []}):
        with pytest.raises(IncompleteReport, match="comparison_count differs"):
            read_axiom_report(report(tmp_path, case, summary=counts), entity_type="person")


def test_nothing_local_gets_through(tmp_path):
    """No path, user or machine name of the person who made the report is stored."""
    case = PAIR | {"left_errors": ["no file: /Users/robin smith/x", "late"]}
    runs, _ = read_axiom_report(report(tmp_path, case, suite="/Users/robin/s"), entity_type="x")
    assert runs[0][1].reason.item() == "no file: [path removed]"
    assert "robin" not in str(runs)
    for text in ("read `/Users/robin/x`", "path:/home/robin/x", "-I/tmp/robin", r"at C:\\robin"):
        case = PAIR | {"left_errors": [text]}
        runs, _ = read_axiom_report(report(tmp_path, case), entity_type="x")
        assert "robin" not in runs[0][1].reason.item()
    for name in ("/Users/robin/alpha", "~/alpha", "C:/alpha"):
        with pytest.raises(ValueError, match="Take local paths out"):
            read_axiom_report(report(tmp_path, PAIR | {"left_engine": name}), entity_type="x")


def test_reason_for_an_undetermined_value(tmp_path):
    """A report's own reason for a missing value is kept, on the side it belongs to."""
    why = {"side": "left", "outputs": {"fish": "the pond is frozen"}}
    entry = PAIR["mismatches"][0] | {"undetermined": why}
    runs, _ = read_axiom_report(report(tmp_path, PAIR | {"mismatches": [entry]}), entity_type="x")
    assert runs[0][1].reason.item() == "the pond is frozen"


def test_engine_the_reader_does_not_know(tmp_path):
    """An engine that the report names and the reader can't read isn't dropped quietly."""
    engines = {"axiom": "a", "policyengine": "b", "gamma": "c", "versions": {}}
    with pytest.raises(IncompleteReport, match="no readable answers of .*gamma"):
        read_axiom_report(report(tmp_path, CASE | {"gamma": 1}, engines=engines))
    with pytest.raises(IncompleteReport, match="no readable answers of .*gamma"):
        read_axiom_report(report(tmp_path, engines=["axiom", "policyengine", "gamma"]))


def test_listed_law_year(tmp_path):
    """An engine listed with a law year needs answers for that year."""
    case = {"case_id": "bed", "concept": "seeds", "axiom": 1, "taxsim_2037": 2}
    for engines in (["axiom", "taxsim_2037"], ["axiom", "taxsim"]):
        path = report(tmp_path, case, engines=engines)
        assert len(read_axiom_report(path, entity_type="person")[0]) == 2
    path = report(tmp_path, case, engines=["axiom", "taxsim_2037", "taxsim_2024"])
    with pytest.raises(IncompleteReport, match="no readable answers of .*taxsim_2024"):
        read_axiom_report(path, entity_type="person")


def test_unit_names(tmp_path):
    """SPMUnit and TaxUnit are the units spm_unit and tax_unit."""
    for name, unit in {"SPMUnit": "spm_unit", "TaxUnit": "tax_unit", "Person": "person"}.items():
        case = CASE | {"metadata": {"axiom_entity": name}}
        assert read_axiom_report(report(tmp_path, case))[0][0][1].entity_type.item() == unit


def test_two_releases_are_not_a_guess(tmp_path):
    """The release stays unknown when a report states one for each of two countries."""
    oracle = {"name": "policyengine", "policyengine_us": "8.1", "policyengine_uk": "3.2"}
    runs, _ = read_axiom_report(report(tmp_path, provenance={"oracle": oracle}))
    assert runs[1][0].release is None and len(runs[1][0].packages) == 2
