"""Tests for the key-check exporter (synthetic fixtures only: invented ids, text and numbers)."""

from __future__ import annotations

import csv
import dataclasses
import hashlib
import importlib.util
import json
import math
import random
import re
import shutil
import tempfile
from pathlib import Path

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from crosscheck.cli import build_parser, main
from crosscheck.exporters import keycheck
from crosscheck.exporters.keycheck import (
    AI_MODEL_NAME,
    ANSWERS_COLUMNS,
    BINDINGS_COLUMNS,
    BINDINGS_FROM_BINDINGS_CSV,
    BINDINGS_FROM_RUNS_CSV,
    KEYCHECK_TOOL,
    MODELS_COLUMNS,
    RUN_SOURCE_ROLE,
    RUNS_COLUMNS,
    RUNS_COLUMNS_EARLIER,
    SCHEMA_GAPS,
    TABLE_SOURCE_ROLE,
    WITHIN_ONE_DOLLAR,
    KeycheckError,
    author_kind,
    bindings_path,
    differential,
    export_keycheck,
    lineage_report,
    project_answers,
    project_bindings,
    project_models,
    project_runs,
)
from crosscheck.lineage import lineages
from crosscheck.records import (
    AuthorKind,
    CellStatus,
    ModelKind,
    Source,
    Switch,
    ValueStatus,
    ValueType,
)
from crosscheck.registry import KNOWN_MODELS, TOOL_NAMES, known_model
from crosscheck.status import cell_status
from crosscheck.store import read_store
from crosscheck.table import IntegrityError, Table

FIXTURES = Path(__file__).parent / "fixtures" / "keycheck"
RESULTS = FIXTURES / "results"
ROOT = Path(__file__).resolve().parents[1]
WORLD_2026 = "us.2026"
CASE_SET = "invented-3"
BETA_AUTHOR = (
    "an invented session (Claude Fable 5.2) wrote it; two Claude Opus 5.5 agents reviewed it"
)
ALPHA_AUTHOR = "Invented Alpha maintainers (the invented builder)"
RUNS_NOT_HELD = ("inputs_from_other_runs", "shares_with_other_runs")
CAUSE_TABLES = ("causes.csv", "cause_cells.csv")


def read_rows(path: Path) -> list[dict[str, str]]:
    with open(path, newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def write_rows(path: Path, columns, rows) -> None:
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)


def copy_results(tmp_path: Path, *, with_bindings: bool = False) -> Path:
    target = tmp_path / "results"
    shutil.copytree(RESULTS, target)
    if with_bindings:
        shutil.copy(FIXTURES / "bindings.csv", target / "bindings.csv")
    return target


def edit(results: Path, name: str, columns, change) -> None:
    """Rewrite one table of a copied results directory: `change(rows)` edits rows in place."""
    rows = read_rows(results / name)
    change(rows)
    write_rows(results / name, columns, rows)


def set_cell(results: Path, name: str, columns, match: dict, column: str, value: str) -> None:
    def change(rows):
        hits = [r for r in rows if all(r[k] == v for k, v in match.items())]
        assert hits, f"no {name} row matches {match}"
        for row in hits:
            row[column] = value

    edit(results, name, columns, change)


def blank(results: Path, name: str, columns, blanked) -> None:
    """Empty the given columns in every row of one table."""

    def change(rows):
        for row in rows:
            for column in blanked:
                row[column] = ""

    edit(results, name, columns, change)


def drop_run_rows(results: Path, run_id: str) -> None:
    """Drop a run's answers.csv rows, and the cause tables, whose cells reach every run's cases."""
    edit(
        results,
        "answers.csv",
        ANSWERS_COLUMNS,
        lambda rows: rows.__setitem__(slice(None), [r for r in rows if r["run"] != run_id]),
    )
    for name in CAUSE_TABLES:
        (results / name).unlink()


def assert_differences_only_where_not_held(result: dict) -> None:
    assert set(result["differences_by_column"]) <= set(result["columns_not_held"])


@pytest.fixture(scope="module")
def table() -> Table:
    return export_keycheck(RESULTS)


@pytest.fixture(scope="module")
def written() -> Table:
    return export_keycheck(RESULTS, models="as_written")


def values_by_cell(table: Table) -> dict:
    return {(v.case_id, v.quantity, v.run): v for v in table.values}


def answers_sha256() -> str:
    return hashlib.sha256((RESULTS / "answers.csv").read_bytes()).hexdigest()


# The differential


def test_differential_on_fixture_gives_every_held_column_back(tmp_path):
    result = differential(RESULTS, work_dir=tmp_path)
    assert result["models_mode"] == "as_written"
    assert result["answers_identical"] is True
    assert result["models_identical"] is True
    assert result["bindings_identical"] is None
    assert result["store_identical"] is True
    assert (result["rows"], result["runs"], result["models"]) == (27, 3, 2)
    assert result["bindings_path"] == BINDINGS_FROM_RUNS_CSV
    assert result["table_sha256"] == export_keycheck(RESULTS, models="as_written").content_sha256()
    # runs.csv's two columns with no field differ, and only they.
    assert result["runs_identical"] is False
    assert result["differences_by_column"] == {
        "runs.csv:inputs_from_other_runs": 1,
        "runs.csv:shares_with_other_runs": 2,
    }
    assert result["difference_count"] == 3
    assert result["columns_not_held"] == [
        "runs.csv:inputs_from_other_runs",
        "runs.csv:shares_with_other_runs",
    ]
    # The fixture lists runs and quantities in the key-check's own order, which the table
    # does not hold; the differential says so rather than hiding it.
    assert result["row_order"] == {"answers.csv": False, "runs.csv": False, "models.csv": True}
    gaps = result["schema_gaps"]
    assert any("row order of answers.csv" in gap for gap in gaps)
    assert any("runs.csv inputs_from_other_runs" in gap for gap in gaps)
    assert any("runs.csv shares_with_other_runs" in gap for gap in gaps)
    assert all(gap in gaps for gap in SCHEMA_GAPS)


def test_differential_is_identical_once_the_columns_not_held_are_empty(tmp_path):
    results = copy_results(tmp_path)
    blank(results, "runs.csv", RUNS_COLUMNS, RUNS_NOT_HELD)
    result = differential(results, work_dir=tmp_path)
    assert result["answers_identical"] and result["runs_identical"]
    assert result["models_identical"] and result["store_identical"]
    assert result["differences"] == [] and result["difference_count"] == 0
    assert result["columns_not_held"] == []
    assert not any("runs.csv inputs_from_other_runs" in gap for gap in result["schema_gaps"])


def test_differential_without_work_dir_leaves_no_store(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    result = differential(RESULTS)
    assert result["answers_identical"] and result["registry"]["store_identical"]
    assert list(tmp_path.iterdir()) == []


def test_differential_reports_a_run_with_no_rows(tmp_path):
    results = copy_results(tmp_path)
    blank(results, "runs.csv", RUNS_COLUMNS, RUNS_NOT_HELD)
    set_cell(results, "runs.csv", RUNS_COLUMNS, {"run": "alpha-1.1-2025"}, "input_map_author", "x")
    # A run with no rows in answers.csv: its period and input map have nowhere to live.
    drop_run_rows(results, "alpha-1.1-2025")
    result = differential(results, work_dir=tmp_path)
    assert result["answers_identical"] is True
    assert result["runs_identical"] is False
    assert result["differences_by_column"] == {
        "runs.csv:input_map": 1,
        "runs.csv:input_map_author": 1,
        "runs.csv:period": 1,
    }
    assert_differences_only_where_not_held(result)
    assert any("run alpha-1.1-2025" in gap for gap in result["schema_gaps"])


def test_comparison_finds_a_tampered_value(table):
    file_rows = read_rows(RESULTS / "answers.csv")
    changed = [
        dataclasses.replace(v, raw="1200.01", value=1200.01)
        if (v.case_id, v.quantity, v.run) == ("case_a", "income_tax_line", "beta-2.0-2026")
        else v
        for v in table.values
    ]
    tampered = dataclasses.replace(table, values=tuple(changed))
    found, counts, _ = keycheck._compare(
        "answers.csv", ANSWERS_COLUMNS, file_rows, project_answers(tampered)
    )
    assert counts == {"answers.csv:value": 1}
    assert "1200.01" in found[0]


def test_comparison_finds_missing_extra_and_repeated_rows():
    rows = [{"model": "m", "kind": "rules model", "maintainer": "x", "lineage": "e", "note": ""}]
    other = [{**rows[0], "model": "n"}, {**rows[0], "model": "n"}]
    found, counts, same_order = keycheck._compare("models.csv", MODELS_COLUMNS, rows, other)
    assert counts == {
        "models.csv:repeated key": 1,
        "models.csv:row missing from the table": 1,
        "models.csv:row the file lacks": 1,
    }
    assert same_order is False
    assert len(found) == 3


# Models: the registry and models.csv's own words


def test_registry_mode_is_the_default_and_takes_the_registry_records(table):
    assert [m.id for m in table.models] == ["policyengine-us", "tax-calculator"]
    assert table.model("policyengine-us") == known_model("policyengine-us", ("1.0", "1.1"))
    assert table.model("tax-calculator") == known_model("tax-calculator", ("2.0",))
    assert table.run("beta-2.0-2026").model == "tax-calculator"
    with pytest.raises(KeyError):
        table.model("taxcalc")


def test_as_written_mode_keeps_models_csv_words(written):
    alpha = written.model("policyengine-us")
    assert (alpha.name, alpha.kind, alpha.maintainer, alpha.engine) == (
        "policyengine-us",
        ModelKind.rules_model,
        "Invented Alpha maintainers",
        "policyengine",
    )
    assert alpha.releases == ("1.0", "1.1")
    assert alpha.note == "An invented model, for tests."
    beta = written.model("taxcalc")
    assert (beta.maintainer, beta.engine, beta.releases) == (
        "Invented Beta group",
        "beta-engine",
        ("2.0",),
    )
    assert written.run("beta-2.0-2026").model == "taxcalc"


def test_projections_give_back_the_key_checks_own_model_names(table, written):
    assert project_answers(table) == project_answers(written)
    assert project_runs(table) == project_runs(written)
    assert project_bindings(table) == project_bindings(written)
    assert {r["model"] for r in project_answers(table)} == {"policyengine-us", "taxcalc"}
    models = {r["model"]: r for r in project_models(table)}
    assert set(models) == {"policyengine-us", "taxcalc"}
    # The registry's words, not models.csv's.
    assert models["taxcalc"]["maintainer"] == KNOWN_MODELS["tax-calculator"].maintainer
    assert models["taxcalc"]["lineage"] == "tax-calculator"
    assert project_models(written) == read_rows(RESULTS / "models.csv")


def test_registry_pass_counts_where_the_registry_words_a_model_differently(tmp_path):
    result = differential(RESULTS, work_dir=tmp_path)
    registry = result["registry"]
    assert registry["exported"] is True
    assert registry["store_identical"] is True
    assert registry["model_ids"] == {
        "policyengine-us": "policyengine-us",
        "taxcalc": "tax-calculator",
    }
    assert registry["model_fields_worded_differently"] == {
        "id": 1,
        "name": 2,
        "kind": 0,
        "maintainer": 2,
        "engine": 1,
        "note": 1,
    }
    # Only models.csv words move; answers and runs come back as in the exactness pass.
    assert registry["answers_identical"] is True
    assert registry["models_identical"] is False
    models_only = {
        k: v for k, v in registry["differences_by_column"].items() if k.startswith("models.csv")
    }
    assert models_only == {
        "models.csv:lineage": 1,
        "models.csv:maintainer": 2,
        "models.csv:note": 1,
    }
    others = {k: v for k, v in registry["differences_by_column"].items() if k not in models_only}
    assert others == result["differences_by_column"]
    assert registry["table_sha256"] == export_keycheck(RESULTS).content_sha256()


def rename_beta_model(results: Path, name: str) -> None:
    set_cell(results, "models.csv", MODELS_COLUMNS, {"model": "taxcalc"}, "model", name)
    set_cell(results, "runs.csv", RUNS_COLUMNS, {"model": "taxcalc"}, "model", name)
    set_cell(results, "answers.csv", ANSWERS_COLUMNS, {"model": "taxcalc"}, "model", name)


def test_registry_mode_refuses_a_model_the_registry_does_not_name(tmp_path):
    results = copy_results(tmp_path)
    rename_beta_model(results, "gamma-model")
    with pytest.raises(KeycheckError, match="registry names no model 'gamma-model'"):
        export_keycheck(results)
    assert export_keycheck(results, models="as_written").model("gamma-model")
    result = differential(results, work_dir=tmp_path)
    assert result["answers_identical"] and result["models_identical"]
    assert result["registry"]["exported"] is False
    assert "gamma-model" in result["registry"]["reason"]


def test_registry_mode_refuses_a_kind_the_registry_does_not_give(tmp_path, monkeypatch):
    monkeypatch.setattr(
        keycheck,
        "_KIND_WORDS",
        {"rules model": ModelKind.rules_model, "AI model": ModelKind.ai_model},
    )
    results = copy_results(tmp_path)
    set_cell(results, "models.csv", MODELS_COLUMNS, {"model": "taxcalc"}, "kind", "AI model")
    with pytest.raises(KeycheckError, match="does not choose between them"):
        export_keycheck(results)
    assert export_keycheck(results, models="as_written").model("taxcalc").kind is (
        ModelKind.ai_model
    )


def test_export_refuses_an_unknown_models_mode():
    with pytest.raises(ValueError, match="models must be one of registry, as_written"):
        export_keycheck(RESULTS, models="registry-ish")


def test_the_registry_never_names_a_key_check_model_by_the_key_checks_own_name():
    """An as-written record never equals a registry record, so its id is never mapped back."""
    for name, model_id in TOOL_NAMES[KEYCHECK_TOOL].items():
        assert KNOWN_MODELS[model_id].name != name


def test_a_registry_table_merges_with_another_tools_table_and_still_projects(table, written):
    other = Table(models=(known_model("policyengine-us", ("9.9",)), known_model("taxsim")))
    merged = Table.merge(table, other).check()
    assert merged.model("policyengine-us").releases == ("1.0", "1.1", "9.9")
    assert project_answers(merged) == project_answers(table)
    # models.csv's own words give a record the other tool's table does not hold.
    with pytest.raises(IntegrityError):
        Table.merge(written, other)


# Records


def test_export_builds_every_record(table):
    assert [w.id for w in table.policy_worlds] == ["us.2025", "us.2026"]
    assert {w.law_as_of for w in table.policy_worlds} == {"2025", "2026"}
    assert {w.jurisdiction for w in table.policy_worlds} == {"us"}
    assert len(table.cases) == 6  # three cases in each of two periods
    assert all(c.facts == () and c.facts_complete is False for c in table.cases)
    assert {c.source for c in table.cases} == {""}
    assert [q.id for q in table.quantities] == [
        "credit_line",
        "income_tax_line",
        "state_payroll_line",
    ]
    for quantity in table.quantities:
        assert (quantity.value_type, quantity.unit, quantity.period) == (
            ValueType.amount,
            "currency:USD",
            "year",
        )
    assert len(table.values) == 27
    assert len(table.bindings) == 9  # one per case and run that answers.csv names
    assert len(table.ledger) == 5  # one entry per causes.csv row
    assert table.tolerance_profiles == ()


def test_runs_keep_their_cells_and_two_sources(table):
    beta = table.run("beta-2.0-2026")
    assert beta.release == "2.0"
    assert beta.view == ""
    assert beta.convention_files == ()  # the text names no file
    assert beta.switches == (Switch(name="conventions", value="Beta's current law; exact=True"),)
    assert table.run("alpha-1.0-2026").convention_files == ("conv/alpha.py",)
    assert beta.note == 'Two passes, the second with "quotes"'
    assert beta.sources == (
        Source(tool=KEYCHECK_TOOL, uri="results/beta/beta_2026.csv", role=RUN_SOURCE_ROLE),
        Source(
            tool=KEYCHECK_TOOL, uri="answers.csv", sha256=answers_sha256(), role=TABLE_SOURCE_ROLE
        ),
    )
    assert table.run("alpha-1.1-2025").convention_files == ()
    assert table.run("alpha-1.1-2025").switches == ()


@pytest.mark.parametrize(
    ("text", "files"),
    [
        ("none", ()),
        ("none (schema: docs/schema.json)", ()),
        ("does not apply conv/a.py", ()),
        ("./conv/a.py, conv/a.py, conv/./a.py", ("conv/a.py",)),
        ("none (schema: docs/schema.json); use conv/b.py", ("conv/b.py",)),
        ("Model 6.9.0's current law; exact=True; state 0", ()),
        ("b/x.py, then a-1.yaml; b/x.py again (see c.json).", ("b/x.py", "a-1.yaml", "c.json")),
    ],
)
def test_only_the_files_a_conventions_cell_names_become_convention_files(tmp_path, text, files):
    results = copy_results(tmp_path)
    match = {"run": "beta-2.0-2026"}
    set_cell(results, "runs.csv", RUNS_COLUMNS, match, "conventions", text)
    table = export_keycheck(results)
    assert table.run("beta-2.0-2026").convention_files == files
    (row,) = [r for r in project_runs(table) if r["run"] == "beta-2.0-2026"]
    assert row["conventions"] == text  # the whole cell comes back


def _three_model_status(directory: Path, conventions: str):
    """Alpha 1200, Beta 1000 and Gamma 1200 on one cell; Alpha and Beta state `conventions`."""
    directory.mkdir()
    models = (("policyengine-us", 1200, conventions), ("taxcalc", 1000, conventions))
    models = (*models, ("taxsim", 1200, ""))
    model = dict.fromkeys(MODELS_COLUMNS, "") | {"kind": "rules model", "maintainer": "x"}
    run = dict.fromkeys(RUNS_COLUMNS, "") | {"period": "2026"}
    answer = dict.fromkeys(ANSWERS_COLUMNS, "")
    answer |= {"case_set": "s", "case_id": "c", "period": "2026", "quantity": "q", "status": "ok"}
    write_rows(
        directory / "models.csv",
        MODELS_COLUMNS,
        [model | {"model": m, "lineage": f"engine-{m}"} for m, _, _ in models],
    )
    write_rows(
        directory / "runs.csv",
        RUNS_COLUMNS,
        [run | {"run": f"run-{m}", "model": m, "conventions": text} for m, _, text in models],
    )
    write_rows(
        directory / "answers.csv",
        ANSWERS_COLUMNS,
        [answer | {"run": f"run-{m}", "model": m, "value": str(x)} for m, x, _ in models],
    )
    cell = ("s", "c", WORLD_2026, "q", "")
    return cell_status(export_keycheck(directory), "run-policyengine-us", cell, WITHIN_ONE_DOLLAR)


def test_conventions_prose_two_runs_share_hides_no_disagreement(tmp_path):
    for i, text in enumerate(
        (
            "",
            "none",
            "none: current law",
            "none (schema: docs/schema.json)",
            "does not apply conv/a.py",
        )
    ):
        report = _three_model_status(tmp_path / str(i), text)
        assert report.status is CellStatus.contested, text
        assert report.disagreeing == ("run-taxcalc",) and report.same_lineage == (), text
    # Nor does a file that both apply: it doesn't by itself explain why two engines differ.
    shared_file = _three_model_status(tmp_path / "file", "the rules of conv/a.py")
    assert shared_file.status is CellStatus.contested
    assert shared_file.disagreeing == ("run-taxcalc",) and shared_file.same_lineage == ()


def test_the_answers_source_names_the_tables_location():
    uri = "Example/invented@0000000:results"
    run = export_keycheck(RESULTS, source_uri=uri + "/").run("alpha-1.0-2026")
    (answers,) = [s for s in run.sources if s.role == TABLE_SOURCE_ROLE]
    assert answers.uri == uri + "/answers.csv"
    assert answers.sha256 == answers_sha256()


def test_a_run_gets_only_the_sources_its_tables_give(tmp_path):
    results = copy_results(tmp_path)
    set_cell(results, "runs.csv", RUNS_COLUMNS, {"run": "beta-2.0-2026"}, "source", "")
    drop_run_rows(results, "alpha-1.1-2025")
    sha = hashlib.sha256((results / "answers.csv").read_bytes()).hexdigest()
    exported = export_keycheck(results)
    assert exported.run("beta-2.0-2026").sources == (
        Source(tool=KEYCHECK_TOOL, uri="answers.csv", sha256=sha, role=TABLE_SOURCE_ROLE),
    )
    assert exported.run("alpha-1.1-2025").sources == (
        Source(tool=KEYCHECK_TOOL, uri="results/alpha/alpha_2025.csv", role=RUN_SOURCE_ROLE),
    )
    rows = {r["run"]: r for r in project_runs(exported)}
    assert rows["beta-2.0-2026"]["source"] == ""
    assert rows["alpha-1.1-2025"]["source"] == "results/alpha/alpha_2025.csv"


def test_status_words_map_and_stay_as_written(table):
    cells = values_by_cell(table)
    answered = cells[("case_a", "income_tax_line", "alpha-1.0-2026")]
    assert answered.status is ValueStatus.answered
    assert (answered.raw, answered.value, answered.source_status) == ("1200.00", 1200.0, "ok")
    unpublished = cells[("case_c", "state_payroll_line", "alpha-1.0-2026")]
    assert unpublished.status is ValueStatus.not_covered
    assert (unpublished.raw, unpublished.value) == (None, None)
    assert unpublished.source_status == "not_published"
    uncovered = cells[("case_a", "state_payroll_line", "beta-2.0-2026")]
    assert uncovered.status is ValueStatus.not_covered
    assert uncovered.source_status == "not_covered"
    failed = cells[("case_c", "credit_line", "beta-2.0-2026")]
    assert failed.status is ValueStatus.error
    assert failed.source_status == "error"


def test_every_value_says_its_producer_is_not_stated(table, written):
    assert {v.producer for v in table.values} == {"not_stated"}
    assert {v.producer for v in written.values} == {"not_stated"}
    assert all(v.entity == "" for v in table.values)


def test_negative_zero_keeps_its_sign_and_text(table):
    value = values_by_cell(table)[("case_b", "credit_line", "alpha-1.1-2025")]
    assert value.raw == "-0.00"
    assert value.value == 0.0 and math.copysign(1.0, value.value) == -1.0


def test_answered_values_hold_the_number_their_text_states(table):
    for value in table.values:
        if value.status is ValueStatus.answered:
            assert value.value == float(value.raw)


def test_notes_carry_the_quantities_of_their_rows_in_an_order_every_row_keeps(table):
    binding = table.binding(CASE_SET, "case_a", WORLD_2026, "beta-2.0-2026")
    assert [(n.text, n.quantities) for n in binding.facts_not_taken] == [
        ("invented fact A", ("credit_line",)),
        ("invented fact B", ("credit_line", "income_tax_line")),
        ("invented fact C", ("credit_line", "income_tax_line")),
        ("the invented model has no state payroll line", ("state_payroll_line",)),
    ]
    assert [(n.text, n.quantities) for n in binding.transform] == [
        ("an invented amount; computed from the statute", ("income_tax_line",)),
    ]
    rows = {(r["case_id"], r["quantity"], r["run"]): r for r in project_answers(table)}
    income = rows[("case_a", "income_tax_line", "beta-2.0-2026")]
    assert income["unexpressed_facts"] == "invented fact B || invented fact C"
    credit = rows[("case_a", "credit_line", "beta-2.0-2026")]
    assert credit["unexpressed_facts"] == "invented fact A || invented fact B || invented fact C"


def test_input_map_becomes_layers_a_borrowed_input_and_an_author(table):
    for binding in table.bindings_for_run("beta-2.0-2026"):
        assert binding.input_maps == ("maps/map_beta.py 2026-01-01.1", "maps/unit.py 2026-01-01.1")
        (borrowed,) = binding.inputs_from_runs
        assert borrowed.run == "alpha-1.0-2026"
        assert borrowed.what == "an invented deduction shared from alpha-1.0-2026"
        assert borrowed.quantities == ()
        assert borrowed.bears_on_answer is None  # runs.csv does not say for which cases
        assert binding.input_map_author == BETA_AUTHOR
        assert binding.input_map_author_kind is AuthorKind.ai_model
    for binding in table.bindings_for_run("alpha-1.0-2026"):
        assert binding.input_maps == ("Alpha's own builder",)
        assert binding.inputs_from_runs == ()
        assert binding.input_map_author == ALPHA_AUTHOR
        assert binding.input_map_author_kind is AuthorKind.unknown
    for binding in table.bindings_for_run("alpha-1.1-2025"):
        assert (binding.input_map_author, binding.input_map_author_kind) == (
            "",
            AuthorKind.unknown,
        )


def test_source_uri_goes_on_every_case():
    uri = "Example/invented@0000000:results"
    assert {c.source for c in export_keycheck(RESULTS, source_uri=uri).cases} == {uri}


def test_export_is_deterministic():
    assert export_keycheck(RESULTS) == export_keycheck(RESULTS)
    assert export_keycheck(RESULTS).content_sha256() == export_keycheck(RESULTS).content_sha256()


# The author kind


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("the session that ran it (Claude Fable 5.2) wrote it", AuthorKind.ai_model),
        ("three Claude Opus 5.5 agents reviewed it", AuthorKind.ai_model),
        ("Claude 3.5 Sonnet", AuthorKind.ai_model),
        ("drafted with GPT-6.1 Sol", AuthorKind.ai_model),
        ("Gemini 4 Argon", AuthorKind.ai_model),
        ("Llama 3", AuthorKind.ai_model),
        ("Grok-4", AuthorKind.ai_model),
        ("An invented person and Claude Opus 5.5", AuthorKind.ai_model),
        ("", AuthorKind.unknown),
        ("Invented maintainers (the invented builder)", AuthorKind.unknown),
        ("An Invented Person", AuthorKind.unknown),
        ("Claude Shannon", AuthorKind.unknown),  # a name with no version names no model
        ("a claude 5 session", AuthorKind.unknown),  # lower case is not a model's name
        ("GPT", AuthorKind.unknown),
        ("Claudette 5", AuthorKind.unknown),
    ],
)
def test_author_kind_reads_ai_model_names_and_never_infers_a_person(text, kind):
    assert author_kind(text) is kind
    assert (AI_MODEL_NAME.search(text) is not None) is (kind is AuthorKind.ai_model)


# A runs.csv in the earlier layout


def test_runs_csv_with_the_earlier_eight_columns_still_reads(tmp_path):
    results = copy_results(tmp_path)
    rows = read_rows(results / "runs.csv")
    write_rows(
        results / "runs.csv",
        RUNS_COLUMNS_EARLIER,
        [{c: r[c] for c in RUNS_COLUMNS_EARLIER} for r in rows],
    )
    exported = export_keycheck(results)
    assert {b.input_map_author for b in exported.bindings} == {""}
    assert {b.input_map_author_kind for b in exported.bindings} == {AuthorKind.unknown}
    result = differential(results, work_dir=tmp_path)
    assert result["answers_identical"] and result["runs_identical"]
    assert result["models_identical"] and result["store_identical"]
    assert result["difference_count"] == 0 and result["columns_not_held"] == []


# Projections


def test_projections_have_the_files_columns(table):
    assert all(tuple(r) == ANSWERS_COLUMNS for r in project_answers(table))
    assert all(tuple(r) == RUNS_COLUMNS for r in project_runs(table))
    assert all(tuple(r) == MODELS_COLUMNS for r in project_models(table))
    assert all(tuple(r) == BINDINGS_COLUMNS for r in project_bindings(table))
    assert all(isinstance(v, str) for r in project_answers(table) for v in r.values())


def test_projection_refuses_what_the_tables_cannot_hold(table):
    value = table.values[0]
    with_entity = dataclasses.replace(
        table, values=(dataclasses.replace(value, entity="head"),) + table.values[1:]
    )
    with pytest.raises(KeycheckError, match="entity"):
        project_answers(with_entity)
    run = table.runs[0]
    unnamed = dataclasses.replace(run, convention_files=("a.py", "b.py"))
    with pytest.raises(KeycheckError, match="convention files"):
        project_runs(dataclasses.replace(table, runs=(unnamed,) + table.runs[1:]))
    two_sources = dataclasses.replace(
        run,
        sources=(
            Source(tool=KEYCHECK_TOOL, uri="a.csv", role=RUN_SOURCE_ROLE),
            Source(tool=KEYCHECK_TOOL, uri="b.csv", role=RUN_SOURCE_ROLE),
        ),
    )
    with pytest.raises(KeycheckError, match="one source per run"):
        project_runs(dataclasses.replace(table, runs=(two_sources,) + table.runs[1:]))
    model = dataclasses.replace(table.models[0], kind=ModelKind.ai_model)
    with pytest.raises(KeycheckError, match="no word"):
        project_models(dataclasses.replace(table, models=(model,) + table.models[1:]))


# Lineage


def test_a_borrowed_input_puts_two_runs_in_one_lineage(tmp_path, table):
    pair = ["alpha-1.0-2026", "beta-2.0-2026"]
    assert lineages(table, pair) == (frozenset(pair),)
    results = copy_results(tmp_path)
    set_cell(
        results,
        "runs.csv",
        RUNS_COLUMNS,
        {"run": "beta-2.0-2026"},
        "input_map",
        "maps/map_beta.py 2026-01-01.1",
    )
    set_cell(
        results, "runs.csv", RUNS_COLUMNS, {"run": "beta-2.0-2026"}, "inputs_from_other_runs", ""
    )
    alone = export_keycheck(results)
    assert lineages(alone, pair) == (frozenset({pair[0]}), frozenset({pair[1]}))


def test_a_shared_map_layer_puts_two_runs_in_one_lineage(tmp_path, table):
    pair = ["alpha-1.1-2025", "beta-2.0-2026"]  # different engines, no borrowing between them
    assert lineages(table, pair) == (frozenset(pair),)
    results = copy_results(tmp_path)
    set_cell(
        results,
        "runs.csv",
        RUNS_COLUMNS,
        {"run": "alpha-1.1-2025"},
        "input_map",
        "maps/map_alpha.py 2026-01-01.1 on maps/other_unit.py 2026-01-01.1",
    )
    apart = export_keycheck(results)
    assert lineages(apart, pair) == (frozenset({pair[0]}), frozenset({pair[1]}))


def test_lineage_report_names_runs_and_counts_shared_tokens(table):
    report = lineage_report(table)
    assert report["all_runs"] == [["alpha-1.0-2026", "alpha-1.1-2025", "beta-2.0-2026"]]
    world = report["by_policy_world"]["us.2026"]
    assert world["runs"] == ["alpha-1.0-2026", "beta-2.0-2026"]
    assert world["per_case"] == [{"partition": [["alpha-1.0-2026", "beta-2.0-2026"]], "cases": 3}]
    assert report["links"] == [
        {
            "runs": ["alpha-1.0-2026", "beta-2.0-2026"],
            "shared_runs": ["alpha-1.0-2026"],
            "shared_tokens": {"run": 1},
        },
        {
            "runs": ["alpha-1.1-2025", "beta-2.0-2026"],
            "shared_runs": [],
            "shared_tokens": {"map": 1},
        },
    ]
    # No engine, convention or map text leaves the report.
    text = json.dumps(report)
    assert "maps/unit.py" not in text and "policyengine" not in text


# The bindings.csv path


def test_bindings_csv_is_read_instead_of_the_runs_input_map(tmp_path):
    results = copy_results(tmp_path, with_bindings=True)
    assert bindings_path(results) == BINDINGS_FROM_BINDINGS_CSV
    table = export_keycheck(results)
    binding = table.binding(CASE_SET, "case_a", WORLD_2026, "beta-2.0-2026")
    assert binding.input_maps == ("maps/map_beta.py@2026-01-01.1", "maps/unit.py@2026-01-01.1")
    assert binding.input_map_author == BETA_AUTHOR
    assert binding.input_map_author_kind is AuthorKind.ai_model
    (borrowed,) = binding.inputs_from_runs
    assert borrowed.run == "alpha-1.0-2026"
    assert borrowed.bears_on_answer is True
    assert borrowed.what.endswith("computed by run alpha-1.0-2026")
    # The notes still come from answers.csv.
    assert [n.text for n in binding.facts_not_taken][:3] == [
        "invented fact A",
        "invented fact B",
        "invented fact C",
    ]
    (lent,) = table.binding(CASE_SET, "case_b", WORLD_2026, "beta-2.0-2026").inputs_from_runs
    assert lent.run == "alpha-1.0-2026"
    assert lent.what.endswith("computed by alpha-1.0-2026")  # the form without "run"
    assert lent.bears_on_answer is False
    assert table.binding(CASE_SET, "case_c", WORLD_2026, "beta-2.0-2026").inputs_from_runs == ()
    key = table.binding(CASE_SET, "case_a", WORLD_2026, "alpha-1.0-2026")
    assert key.input_maps == ("Alpha's own builder@Invented c0ffee0",)
    assert (key.input_map_author, key.input_map_author_kind) == (ALPHA_AUTHOR, AuthorKind.unknown)


def test_bindings_csv_scopes_a_borrowed_input_to_the_cases_it_bears_on(tmp_path):
    table = export_keycheck(copy_results(tmp_path, with_bindings=True))
    pair = ["alpha-1.0-2026", "beta-2.0-2026"]

    def parts(case_id):
        return lineages(table, pair, case=(CASE_SET, case_id, WORLD_2026))

    assert parts("case_a") == (frozenset(pair),)  # the input bears on the answer
    apart = (frozenset({pair[0]}), frozenset({pair[1]}))
    assert parts("case_b") == apart  # the input does not bear on the answer
    assert parts("case_c") == apart  # no input from another run


def test_bindings_csv_differential_names_what_it_cannot_give_back(tmp_path):
    results = copy_results(tmp_path, with_bindings=True)
    result = differential(results, work_dir=tmp_path)
    assert result["bindings_path"] == BINDINGS_FROM_BINDINGS_CSV
    assert result["answers_identical"] is True
    assert result["models_identical"] is True
    assert result["store_identical"] is True
    assert result["runs_identical"] is False
    assert result["bindings_identical"] is False
    assert_differences_only_where_not_held(result)
    assert set(result["differences_by_column"]) == {
        "runs.csv:input_map",
        "runs.csv:inputs_from_other_runs",
        "runs.csv:shares_with_other_runs",
        "bindings.csv:records_sent",
        "bindings.csv:model_itemizes",
        "bindings.csv:unexpressed_facts",
    }
    # The run-level input_map text has no field once bindings.csv replaces it; the author
    # comes back from the bindings.
    assert result["differences_by_column"]["runs.csv:input_map"] == 3
    gaps = " ".join(result["schema_gaps"])
    assert "runs.csv input_map, when bindings.csv is read" in gaps
    assert "records_sent, model_itemizes, unexpressed_facts" in gaps
    assert result["registry"]["bindings_identical"] is False
    assert result["registry"]["answers_identical"] is True


def test_bindings_csv_held_columns_come_back_exactly(tmp_path):
    results = copy_results(tmp_path, with_bindings=True)
    blank(results, "bindings.csv", BINDINGS_COLUMNS, keycheck.BINDINGS_COLUMNS_NOT_HELD)
    blank(results, "runs.csv", RUNS_COLUMNS, RUNS_NOT_HELD)
    result = differential(results, work_dir=tmp_path)
    assert result["bindings_identical"] is True
    assert result["differences_by_column"] == {"runs.csv:input_map": 3}
    assert result["columns_not_held"] == ["runs.csv:input_map"]


def test_bindings_csv_lender_must_match_the_runs_csv_lender(tmp_path):
    results = copy_results(tmp_path, with_bindings=True)
    set_cell(
        results,
        "runs.csv",
        RUNS_COLUMNS,
        {"run": "beta-2.0-2026"},
        "inputs_from_other_runs",
        "an invented deduction paid, from alpha-1.1-2025",
    )
    # The input map still names the lender of the bindings, so the other lender is missing.
    with pytest.raises(KeycheckError, match="takes an input from 'alpha-1.1-2025', but no row"):
        export_keycheck(results)
    match = {"run": "beta-2.0-2026"}
    set_cell(results, "runs.csv", RUNS_COLUMNS, match, "input_map", "maps/map_beta.py 2026-01-01.1")
    with pytest.raises(KeycheckError, match="takes inputs from 'alpha-1.1-2025'"):
        export_keycheck(results)


def drop_beta_binding(results: Path, case_id: str) -> None:
    def change(rows):
        rows[:] = [r for r in rows if (r["case_id"], r["run"]) != (case_id, "beta-2.0-2026")]

    edit(results, "bindings.csv", BINDINGS_COLUMNS, change)


def test_bindings_csv_must_hold_a_row_for_each_case_and_run_of_answers_csv(tmp_path):
    """Without its case_a row, beta's input from alpha would vanish and beta would reproduce
    alpha's answer."""
    results = copy_results(tmp_path, with_bindings=True)
    cell = (CASE_SET, "case_a", WORLD_2026, "income_tax_line", "")
    whole = cell_status(export_keycheck(results), "alpha-1.0-2026", cell, WITHIN_ONE_DOLLAR)
    assert whole.status is CellStatus.resting_on_one_model
    drop_beta_binding(results, "case_a")
    with pytest.raises(KeycheckError, match="bindings.csv holds no row for case 'case_a'"):
        export_keycheck(results)


def test_bindings_csv_must_hold_a_row_for_a_run_that_did_not_answer_too(tmp_path):
    """A run with no answer can still lend an input, so its own links count."""
    results = copy_results(tmp_path, with_bindings=True)
    match = {"case_id": "case_c", "run": "beta-2.0-2026"}
    set_cell(results, "answers.csv", ANSWERS_COLUMNS, match, "value", "")
    set_cell(results, "answers.csv", ANSWERS_COLUMNS, match, "status", "not_covered")
    assert export_keycheck(results)
    drop_beta_binding(results, "case_c")
    with pytest.raises(KeycheckError, match="bindings.csv holds no row for case 'case_c'"):
        export_keycheck(results)


def test_a_lender_that_runs_csv_names_must_be_in_a_binding_of_the_run(tmp_path):
    results = copy_results(tmp_path, with_bindings=True)
    match = {"run": "beta-2.0-2026"}
    set_cell(results, "bindings.csv", BINDINGS_COLUMNS, match, "inputs_from_other_runs", "")
    set_cell(
        results,
        "bindings.csv",
        BINDINGS_COLUMNS,
        match,
        "input_from_other_run_bears_on_answer",
        "",
    )
    with pytest.raises(KeycheckError, match="no row of bindings.csv takes one"):
        export_keycheck(results)


def loan_chain(directory, *, with_bindings=True, middle_year="2026"):
    """A and C agree. C borrows from B, which borrows from A and has no answer rows."""
    models, runs, answers, bindings = [], [], [], []
    for run, model, lender in (
        ("a", "policyengine-us", ""),
        ("b", "taxcalc", "a"),
        ("c", "taxsim", "b"),
    ):
        models.append(dict(model=model, kind="rules model", maintainer="x", lineage=run))
        fields = dict(run=run, model=model, period=middle_year if run == "b" else "2026")
        runs.append(
            dict(
                **fields,
                input_map=run + (f"; x shared from {lender}" if lender else ""),
                inputs_from_other_runs=f"x from {lender}" if lender else "",
            )
        )
        fields.update(case_set="s", case_id="one")
        if run != "b":
            answers.append(dict(**fields, quantity="q", value="10", status="ok"))
        bindings.append(
            dict(
                **fields,
                input_map=run,
                inputs_from_other_runs=f"x computed by {lender}" if lender else "",
            )
        )
    write_rows(directory / "models.csv", MODELS_COLUMNS, models)
    write_rows(directory / "runs.csv", RUNS_COLUMNS, runs)
    write_rows(directory / "answers.csv", ANSWERS_COLUMNS, answers)
    if with_bindings:
        write_rows(directory / "bindings.csv", BINDINGS_COLUMNS, bindings)


@pytest.mark.parametrize("with_bindings", [True, False])
def test_loans_through_a_run_without_answers_block_support(tmp_path, with_bindings):
    loan_chain(tmp_path, with_bindings=with_bindings)
    table = export_keycheck(tmp_path)
    cell = ("s", "one", WORLD_2026, "q", "")
    report = cell_status(table, "a", cell, WITHIN_ONE_DOLLAR, runs=["c"])
    assert report.status is CellStatus.resting_on_one_model
    assert report.same_lineage == ("c",)
    assert table.binding(*cell[:3], "b").inputs_from_runs[0].run == "a"
    assert not table.values_for_run("b")


@pytest.mark.parametrize("other_case", [False, True])
def test_each_loan_needs_its_lenders_binding_in_the_same_case(tmp_path, other_case):
    loan_chain(tmp_path)
    a, b, c = read_rows(tmp_path / "bindings.csv")
    rows = [a, c]
    if other_case:
        rows.extend([dict(a, case_id="two"), dict(b, case_id="two")])
    write_rows(tmp_path / "bindings.csv", BINDINGS_COLUMNS, rows)
    with pytest.raises(KeycheckError, match="bindings.csv.*'b'"):
        export_keycheck(tmp_path)


def test_a_run_without_answers_or_bindings_cannot_lose_a_declared_lender(tmp_path):
    results = copy_results(tmp_path, with_bindings=True)
    drop_run_rows(results, "beta-2.0-2026")
    for case in ("case_a", "case_b", "case_c"):
        drop_beta_binding(results, case)
    with pytest.raises(KeycheckError, match="beta-2.0-2026.*alpha-1.0-2026.*bindings.csv"):
        export_keycheck(results)


@pytest.mark.parametrize("with_bindings", [True, False])
def test_a_loan_cannot_use_a_binding_from_another_year(tmp_path, with_bindings):
    loan_chain(tmp_path, with_bindings=with_bindings, middle_year="2025")
    with pytest.raises(KeycheckError, match="2025.*2026|2026.*2025"):
        export_keycheck(tmp_path)


def two_loans(directory, *, with_bindings, stated, cell):
    """A and C agree. C borrows from both A and B, and B borrows from nobody."""
    loan_chain(directory, with_bindings=with_bindings)
    a, b, c = read_rows(directory / "runs.csv")
    b.update(input_map="b", inputs_from_other_runs="")
    c.update(input_map="c; x shared from a; y shared from b", inputs_from_other_runs=stated)
    write_rows(directory / "runs.csv", RUNS_COLUMNS, [a, b, c])
    if with_bindings:
        a, b, c = read_rows(directory / "bindings.csv")
        b["inputs_from_other_runs"] = ""
        c["inputs_from_other_runs"] = cell
        write_rows(directory / "bindings.csv", BINDINGS_COLUMNS, [a, b, c])


@pytest.mark.parametrize("with_bindings", [True, False])
def test_a_cell_that_names_two_lenders_keeps_both(tmp_path, with_bindings):
    """If only the last lender counted, C would reproduce A's answer with A's own input."""
    cell = "x computed by a; y computed by run b"
    two_loans(tmp_path, with_bindings=with_bindings, stated="x from a; y from b", cell=cell)
    table = export_keycheck(tmp_path)
    key = ("s", "one", WORLD_2026, "q", "")
    assert [i.run for i in table.binding(*key[:3], "c").inputs_from_runs] == ["a", "b"]
    report = cell_status(table, "a", key, WITHIN_ONE_DOLLAR, runs=["c"])
    assert report.status is CellStatus.resting_on_one_model


@pytest.mark.parametrize("stated", ["x from a; y from b", "y from b", ""])
def test_a_binding_must_name_every_lender_of_the_run(tmp_path, stated):
    """runs.csv names A in one column or the other, and the bindings row names B alone."""
    two_loans(tmp_path, with_bindings=True, stated=stated, cell="y computed by b")
    with pytest.raises(KeycheckError, match="'c' takes an input from 'a'"):
        export_keycheck(tmp_path)


LOAN_WORDS = {
    "input_map": ("runs.csv", RUNS_COLUMNS, "c; ", "shared from"),
    "stated": ("runs.csv", RUNS_COLUMNS, "", "from"),
    "binding": ("bindings.csv", BINDINGS_COLUMNS, "", "computed by"),
}


def with_words(directory, column, words, *, with_bindings=True):
    """The two-lender tables, with one cell of C written as `words` (LEND: the column's phrase)."""
    cell = "x computed by a; y computed by b"
    two_loans(directory, with_bindings=with_bindings, stated="", cell=cell)
    name, columns, head, phrase = LOAN_WORDS[column]
    field = "input_map" if column == "input_map" else "inputs_from_other_runs"
    set_cell(directory, name, columns, {"run": "c"}, field, head + words.replace("LEND", phrase))
    return directory


@pytest.mark.parametrize("column", list(LOAN_WORDS))
@pytest.mark.parametrize("words", ["x LEND a;y LEND b", " x LEND a ;  y, the sum, LEND b "])
def test_each_part_of_a_cell_states_one_loan(tmp_path, column, words):
    table = export_keycheck(with_words(tmp_path, column, words))
    lenders = table.binding("s", "one", WORLD_2026, "c").inputs_from_runs
    assert [item.run for item in lenders] == ["a", "b"]


@pytest.mark.parametrize("column", list(LOAN_WORDS))
@pytest.mark.parametrize(
    "words",
    [
        "x LEND b and a\ny LEND b",
        "x LEND b, a, y LEND b",
        "x LEND b: a; y LEND b",
        "x LEND b AND a; y LEND b",
        "[x LEND a] and y LEND b",
        "(a) lends x; y LEND b",
        "x LEND b and a. Then y LEND b",
        "x LEND a and b",
        "x LEND +a.. Then y LEND b",
    ],
)
def test_a_part_that_names_another_run_is_refused(tmp_path, column, words):
    """Each of these may state a loan from A, which must not vanish."""
    with pytest.raises(KeycheckError, match="'a'.* outside its ending|must end|names neither"):
        export_keycheck(with_words(tmp_path, column, words))


@pytest.mark.parametrize("column", ["input_map", "binding"])
@pytest.mark.parametrize("words", ["x LEND ghost; y LEND b", "x LEND ghost, y LEND b"])
def test_a_loan_from_an_unknown_run_is_refused(tmp_path, column, words):
    with pytest.raises(KeycheckError, match="lends an input|does not list"):
        export_keycheck(with_words(tmp_path, column, words))


@pytest.mark.parametrize("lender", ["running", "a.", "a.-v", "a+1", "a@b", "a=1"])
def test_a_lender_is_read_by_its_whole_id(lender):
    text = f"x computed by run {lender}; y computed by b"
    runs = ["a", "b", lender]
    ending, words = keycheck._COMPUTED_BY, keycheck._COMPUTED_BY_WORDS
    parts = keycheck._loans(text, ending, words, "c", runs, "")
    assert [found for _, found in parts] == [lender, "b"]


def test_the_two_columns_of_runs_csv_may_name_different_lenders(tmp_path):
    """The input map names A and B, the other column B alone, and the binding holds both."""
    cell = "x computed by a; y computed by b"
    two_loans(tmp_path, with_bindings=True, stated="y from b", cell=cell)
    assert export_keycheck(tmp_path)


def test_prose_beside_a_loan_is_allowed_when_it_names_no_run(tmp_path):
    words = "wages from the survey, kept whole; y from b"
    assert export_keycheck(with_words(tmp_path, "stated", words))


@pytest.mark.parametrize("with_bindings", [True, False])
@pytest.mark.parametrize("head", ["x shared from a", "x borrowed from a", "maps/m.py 1.0 (a)"])
def test_a_loan_in_the_place_of_the_map_layers_is_refused(tmp_path, with_bindings, head):
    two_loans(tmp_path, with_bindings=with_bindings, stated="y from b", cell="y computed by b")
    words = head + "; y shared from b"
    set_cell(tmp_path, "runs.csv", RUNS_COLUMNS, {"run": "c"}, "input_map", words)
    with pytest.raises(KeycheckError, match="place of the map layers"):
        export_keycheck(tmp_path)


@pytest.mark.parametrize("end", ["", ".", "..", "-"])
def test_punctuation_hides_no_run(end):
    with pytest.raises(KeycheckError, match="names the run 'a[+]'"):
        text = f"x from a+{end} Then y from b"
        keycheck._loans(text, keycheck._FROM_RUN, None, "c", ["a+", "b", "c"], "")


@pytest.mark.parametrize("word", ["shared", "computed", "from"])
@pytest.mark.parametrize("mark", [".", "-", "+", "@", "="])
def test_the_words_of_a_loan_inside_a_run_id_start_no_loan(word, mark):
    """Cut out of the id, they would leave a lender's name unread."""
    ending, words = {
        "shared": (keycheck._SHARED_FROM, keycheck._SHARED_FROM_WORDS),
        "computed": (keycheck._COMPUTED_BY, keycheck._COMPUTED_BY_WORDS),
        "from": (keycheck._FROM_RUN, None),
    }[word]
    lender = f"a{mark}{word}"
    rest = {"shared": " from b", "computed": " by b", "from": " b"}[word]
    with pytest.raises(KeycheckError, match="outside its ending"):
        text = f"x borrowed from {lender}{rest}"
        keycheck._loans(text, ending, words, "c", [lender, "b", "c"], "")


@pytest.mark.parametrize("name", ["computed", "by", "run", "shared", "from", "Shared", "RUN"])
def test_no_run_may_be_called_a_word_of_the_format(tmp_path, name):
    """In "x computed by run shared from b" nobody can tell a run "shared" from the words."""
    loan_chain(tmp_path)
    for table, columns in (("runs.csv", RUNS_COLUMNS), ("answers.csv", ANSWERS_COLUMNS)):
        set_cell(tmp_path, table, columns, {"run": "a"}, "run", name)
    with pytest.raises(KeycheckError, match="no run may be called"):
        export_keycheck(tmp_path)


def test_a_run_whose_loan_no_binding_can_hold_is_refused(tmp_path):
    loan_chain(tmp_path, with_bindings=False)
    rows = [row for row in read_rows(tmp_path / "answers.csv") if row["run"] == "a"]
    write_rows(tmp_path / "answers.csv", ANSWERS_COLUMNS, rows)
    with pytest.raises(KeycheckError, match="no binding can hold the loan"):
        export_keycheck(tmp_path)


@pytest.mark.parametrize("words", ["unshared from a", "uncomputed by a"])
def test_a_longer_word_states_no_loan(words):
    patterns = {"uns": (keycheck._SHARED_FROM, keycheck._SHARED_FROM_WORDS)}
    computed = (keycheck._COMPUTED_BY, keycheck._COMPUTED_BY_WORDS)
    ending, lending = patterns.get(words[:3], computed)
    with pytest.raises(KeycheckError, match="outside its ending"):
        keycheck._loans(words, ending, lending, "c", ["a", "c"], "")


@pytest.mark.parametrize(
    ("layers", "version"),
    [
        ("m; x shared from a", "1"),
        ("m; x borrowed from a", "1"),
        ("x computed by ghost", "1"),
        ("m; n", "1"),
        ("m", "1 (a)"),
        ("m (a) on n", "1 on 2"),
        ("x borrowed from a", "1"),
        ("m", "a supplied x"),
        ("m on x from a", "1 on 2"),
    ],
)
def test_a_loan_among_the_layers_of_a_binding_is_refused(tmp_path, layers, version):
    loan_chain(tmp_path)
    match = {"run": "c"}
    set_cell(tmp_path, "bindings.csv", BINDINGS_COLUMNS, match, "input_map", layers)
    set_cell(tmp_path, "bindings.csv", BINDINGS_COLUMNS, match, "input_map_version", version)
    with pytest.raises(KeycheckError, match="place of the map layers.* inputs_from_other_runs"):
        export_keycheck(tmp_path)


ODD_IDS = ("a", "b", "a.", "a+", "a.-v", "m@1", "m", "on", "runs", "input", "a.from", "bye", "x=1")


def odd_tables(directory, seed):
    """Two lenders and a borrower with odd ids and odd words, sometimes with bindings.csv."""
    pick = random.Random(seed)
    names = pick.sample(ODD_IDS, 3)
    with_bindings = pick.random() < 0.5
    two_loans(directory, with_bindings=with_bindings, stated="", cell="")
    new = dict(zip("abc", names, strict=True))
    layers = [pick.choice(("m", "maps/x.py 1", "n")) for _ in range(pick.randint(1, 2))]
    what = [pick.choice(("wages", "a sum from wages", "z, input", "")) for _ in range(2)]
    ends = list(zip(what, names[:2], strict=True))
    parts = ["; ".join(f"{w} {phrase} {n}".strip() for w, n in ends) for phrase in LOANS]
    tables = [("runs.csv", RUNS_COLUMNS), ("answers.csv", ANSWERS_COLUMNS)]
    if with_bindings:
        tables.append(("bindings.csv", BINDINGS_COLUMNS))
    for name, columns in tables:
        rows = read_rows(directory / name)
        for row in rows:
            borrows = row["run"] == "c"
            row["run"] = new[row["run"]]
            if name == "runs.csv":
                row["input_map"] = " on ".join(layers) + (f"; {parts[0]}" if borrows else "")
            elif name == "bindings.csv":
                row["input_map"] = " on ".join(layers)
                row["input_map_version"] = " on ".join("1" for _ in layers)
                row["inputs_from_other_runs"] = parts[1] if borrows else ""
        write_rows(directory / name, columns, rows)
    return new, with_bindings


LOANS = ("shared from", "computed by")


@pytest.mark.parametrize("block", range(8))
def test_whatever_is_read_can_be_written_and_read_again(tmp_path, block):
    """Every accepted table keeps both loans, and its projected rows give the same loans back."""
    read = 0
    for seed in range(block * 25, block * 25 + 25):
        first, second = tmp_path / f"{seed}-first", tmp_path / f"{seed}-second"
        first.mkdir()
        second.mkdir()
        new, with_bindings = odd_tables(first, seed)
        try:
            table = export_keycheck(first)
        except KeycheckError:
            continue
        read += 1
        write_rows(second / "models.csv", MODELS_COLUMNS, project_models(table))
        write_rows(second / "runs.csv", RUNS_COLUMNS, project_runs(table))
        write_rows(second / "answers.csv", ANSWERS_COLUMNS, project_answers(table))
        if with_bindings:
            write_rows(second / "bindings.csv", BINDINGS_COLUMNS, project_bindings(table))
        key = ("s", "one", WORLD_2026)
        for again in (table, export_keycheck(second)):
            loans = again.binding(*key, new["c"]).inputs_from_runs
            assert [item.run for item in loans] == [new["a"], new["b"]], seed
            report = cell_status(
                again, new["a"], (*key, "q", ""), WITHIN_ONE_DOLLAR, runs=[new["c"]]
            )
            assert report.status is CellStatus.resting_on_one_model, seed
        assert project_runs(export_keycheck(second)) == project_runs(table), seed
    assert read >= 5


CELL_WORDS = (
    "x",
    "sum",
    "borrowed from",
    "from",
    "shared from",
    "computed by",
    "computed by run",
) + ("and", "on", ";", ";", ",", ".", "(", ")", "@", "+", "ghost", "1")


@pytest.mark.parametrize("block", range(6))
def test_no_run_named_in_a_cell_vanishes(tmp_path, block):
    """Random words in one cell of C: refused, or every run they name is a lender of C."""
    cells = {
        "runs.csv": (RUNS_COLUMNS, ("input_map", "inputs_from_other_runs")),
        "bindings.csv": (
            BINDINGS_COLUMNS,
            ("input_map", "input_map_version", "inputs_from_other_runs"),
        ),
    }
    pick, read = random.Random(block), 0
    two_loans(tmp_path, with_bindings=True, stated="", cell="y computed by b")
    set_cell(tmp_path, "runs.csv", RUNS_COLUMNS, {"run": "c"}, "input_map", "c; y shared from b")
    start = {name: read_rows(tmp_path / name) for name in ("answers.csv", *cells)}
    for _ in range(120):
        lender = pick.choice(("a", "a.", "a+", "a.from", "a.shared", "a-computed", "a@1"))
        name = pick.choice(list(cells))
        columns, fields = cells[name]
        field = pick.choice(fields)
        words = pick.choices((*CELL_WORDS, lender, lender, lender, "b"), k=pick.randint(1, 6))
        text = "".join(word + pick.choice((" ", " ", "")) for word in words)
        for table, rows in start.items():
            rows = [dict(row, run=lender) if row["run"] == "a" else dict(row) for row in rows]
            if table == name:
                next(row for row in rows if row["run"] == "c")[field] = text
            header = ANSWERS_COLUMNS if table == "answers.csv" else cells[table][0]
            write_rows(tmp_path / table, header, rows)
        try:
            loans = export_keycheck(tmp_path).binding("s", "one", WORLD_2026, "c").inputs_from_runs
        except KeycheckError:
            continue
        read += 1
        tokens = re.findall(r"[A-Za-z0-9._+@=-]+", text)
        assert lender not in tokens or lender in [item.run for item in loans], (name, field, text)
    assert read >= 10


def test_two_loans_of_a_bindings_cell_project_to_one_part_each(tmp_path):
    cell = "x computed by a; y computed by b"
    two_loans(tmp_path, with_bindings=True, stated="x from a; y from b", cell=cell)
    table = export_keycheck(tmp_path)
    loans = keycheck._run_input_map(table, "c").split("; ")[1:]
    assert loans == ["shared from a", "shared from b"]
    # The text the exporter writes is text it reads, whatever the runs are called.
    runs = ["a", "b", "c", "input"]
    _, again = keycheck._map_loans("; " + "; ".join(loans), "c", runs, "")
    assert [lender for _, lender in again] == ["a", "b"]


def test_the_input_map_comes_back_part_by_part(tmp_path):
    words = "x LEND a; y LEND b"
    table = export_keycheck(with_words(tmp_path, "input_map", words, with_bindings=False))
    lenders = table.binding("s", "one", WORLD_2026, "c").inputs_from_runs
    assert [item.what for item in lenders] == ["x shared from a", "y shared from b"]


# Refusals: the exporter never guesses


def _break(name, columns, match, column, value):
    return lambda results: set_cell(results, name, columns, match, column, value)


BETA_RUN = {"run": "beta-2.0-2026"}
A_ROW = {"case_id": "case_a", "quantity": "income_tax_line", "run": "beta-2.0-2026"}

REFUSALS = [
    (
        "kind",
        _break("models.csv", MODELS_COLUMNS, {"model": "taxcalc"}, "kind", "AI model"),
        "kind 'AI model'",
    ),
    (
        "status",
        _break("answers.csv", ANSWERS_COLUMNS, A_ROW, "status", "approximate"),
        "status 'approximate'",
    ),
    (
        "model",
        _break("answers.csv", ANSWERS_COLUMNS, A_ROW, "model", "policyengine-us"),
        "model is 'policyengine-us'",
    ),
    ("period", _break("answers.csv", ANSWERS_COLUMNS, A_ROW, "period", "2025"), "period is '2025'"),
    (
        "run",
        _break("answers.csv", ANSWERS_COLUMNS, A_ROW, "run", "gamma-1-2026"),
        "not in runs.csv",
    ),
    (
        "number",
        _break("answers.csv", ANSWERS_COLUMNS, A_ROW, "value", "1_200"),
        "not a decimal number",
    ),
    ("infinite", _break("answers.csv", ANSWERS_COLUMNS, A_ROW, "value", "1e400"), "finite"),
    ("empty ok", _break("answers.csv", ANSWERS_COLUMNS, A_ROW, "value", ""), "value cell is empty"),
    (
        "repeated note",
        _break(
            "answers.csv",
            ANSWERS_COLUMNS,
            A_ROW,
            "unexpressed_facts",
            "invented fact B || invented fact B",
        ),
        "repeats the note",
    ),
    (
        "empty note",
        _break(
            "answers.csv",
            ANSWERS_COLUMNS,
            A_ROW,
            "unexpressed_facts",
            "invented fact B ||  || invented fact C",
        ),
        "empty note",
    ),
    (
        "note order",
        _break(
            "answers.csv",
            ANSWERS_COLUMNS,
            A_ROW,
            "unexpressed_facts",
            "invented fact C || invented fact B",
        ),
        "opposite orders",
    ),
    (
        "map part",
        _break(
            "runs.csv", RUNS_COLUMNS, BETA_RUN, "input_map", "maps/map_beta.py 1; taken from a draw"
        ),
        "neither map layers",
    ),
    (
        "lender",
        _break(
            "runs.csv",
            RUNS_COLUMNS,
            BETA_RUN,
            "input_map",
            "maps/map_beta.py 1; a deduction shared from gamma-1-2026",
        ),
        "runs.csv does not list",
    ),
    (
        "own lender",
        _break(
            "runs.csv",
            RUNS_COLUMNS,
            BETA_RUN,
            "input_map",
            "maps/map_beta.py 1; a deduction shared from beta-2.0-2026",
        ),
        "from itself",
    ),
    (
        "bad layer",
        _break("runs.csv", RUNS_COLUMNS, {"run": "alpha-1.1-2025"}, "input_map", "maps/a.py on "),
        "Binding.input_maps",
    ),
    (
        "run model",
        _break("runs.csv", RUNS_COLUMNS, BETA_RUN, "model", "gamma-model"),
        "not in models.csv",
    ),
    (
        "stated lender wording",
        _break(
            "runs.csv", RUNS_COLUMNS, BETA_RUN, "inputs_from_other_runs", "an invented deduction"
        ),
        "must end 'from <run id>'",
    ),
    (
        "stated lender unknown",
        _break(
            "runs.csv", RUNS_COLUMNS, BETA_RUN, "inputs_from_other_runs", "a sum, from gamma-1-2026"
        ),
        "must end 'from <run id>'",
    ),
    (
        "stated lender itself",
        _break(
            "runs.csv",
            RUNS_COLUMNS,
            BETA_RUN,
            "inputs_from_other_runs",
            "a sum, from beta-2.0-2026",
        ),
        "takes an input from itself",
    ),
    (
        "stated lender elsewhere",
        _break(
            "runs.csv",
            RUNS_COLUMNS,
            BETA_RUN,
            "inputs_from_other_runs",
            "a sum, from alpha-1.1-2025",
        ),
        "input_map shares from 'alpha-1.0-2026'",
    ),
    (
        "stated lender without a shared input",
        _break(
            "runs.csv",
            RUNS_COLUMNS,
            {"run": "alpha-1.1-2025"},
            "inputs_from_other_runs",
            "a sum, from alpha-1.0-2026",
        ),
        "input_map shares from no run",
    ),
]


@pytest.mark.parametrize(("label", "damage", "message"), REFUSALS, ids=[r[0] for r in REFUSALS])
def test_export_refuses_what_it_cannot_place(tmp_path, label, damage, message):
    results = copy_results(tmp_path)
    damage(results)
    for models in ("registry", "as_written"):
        with pytest.raises(KeycheckError, match=message):
            export_keycheck(results, models=models)


def test_export_refuses_a_repeated_key(tmp_path):
    results = copy_results(tmp_path)
    edit(results, "answers.csv", ANSWERS_COLUMNS, lambda rows: rows.append(dict(rows[0])))
    with pytest.raises(KeycheckError, match="repeats the key"):
        export_keycheck(results)


def test_export_refuses_a_repeated_run_or_model(tmp_path):
    results = copy_results(tmp_path)
    edit(results, "runs.csv", RUNS_COLUMNS, lambda rows: rows.append(dict(rows[0])))
    with pytest.raises(KeycheckError, match="appears twice"):
        export_keycheck(results)
    results = copy_results(tmp_path / "again")
    edit(results, "models.csv", MODELS_COLUMNS, lambda rows: rows.append(dict(rows[0])))
    with pytest.raises(KeycheckError, match="appears twice"):
        export_keycheck(results)


def test_export_refuses_a_header_it_does_not_know(tmp_path):
    results = copy_results(tmp_path)
    rows = read_rows(results / "runs.csv")
    for row in rows:
        row["input_map_reviewer"] = ""
    write_rows(results / "runs.csv", (*RUNS_COLUMNS, "input_map_reviewer"), rows)
    with pytest.raises(KeycheckError, match="header"):
        export_keycheck(results)


def test_export_refuses_a_ragged_row_and_a_missing_file(tmp_path):
    results = copy_results(tmp_path)
    with open(results / "models.csv", "a", encoding="utf-8") as handle:
        handle.write("gamma-model,rules model\n")
    with pytest.raises(KeycheckError, match="row 3 has 2 cells"):
        export_keycheck(results)
    (results / "models.csv").unlink()
    with pytest.raises(KeycheckError, match="does not exist"):
        export_keycheck(results)


BINDING_REFUSALS = [
    (
        "lender",
        {"case_id": "case_a", "run": "beta-2.0-2026"},
        "inputs_from_other_runs",
        "an invented deduction = 10.00, computed by run gamma-1-2026",
        "computed by <run id>",
    ),
    (
        "bears word",
        {"case_id": "case_a", "run": "beta-2.0-2026"},
        "input_from_other_run_bears_on_answer",
        "yes",
        "'true', 'false'",
    ),
    (
        "bears alone",
        {"case_id": "case_c", "run": "beta-2.0-2026"},
        "input_from_other_run_bears_on_answer",
        "true",
        "names no such input",
    ),
    (
        "versions",
        {"case_id": "case_a", "run": "beta-2.0-2026"},
        "input_map_version",
        "2026-01-01.1",
        "pairs them one to one",
    ),
    (
        "at sign",
        {"case_id": "case_a", "run": "alpha-1.0-2026"},
        "input_map_version",
        "Invented@c0ffee0",
        "contains '@'",
    ),
    (
        "release",
        {"case_id": "case_a", "run": "alpha-1.0-2026"},
        "release",
        "9.9",
        "release is '9.9'",
    ),
    (
        "own lender",
        {"case_id": "case_a", "run": "beta-2.0-2026"},
        "inputs_from_other_runs",
        "an invented deduction = 10.00, computed by run beta-2.0-2026",
        "takes an input from itself",
    ),
]


@pytest.mark.parametrize(
    ("label", "match", "column", "value", "message"),
    BINDING_REFUSALS,
    ids=[r[0] for r in BINDING_REFUSALS],
)
def test_bindings_csv_refusals(tmp_path, label, match, column, value, message):
    results = copy_results(tmp_path, with_bindings=True)
    set_cell(results, "bindings.csv", BINDINGS_COLUMNS, match, column, value)
    with pytest.raises(KeycheckError, match=message):
        export_keycheck(results)


# Command line and evidence script


def test_cli_export_writes_a_store(tmp_path, capsys):
    out = tmp_path / "store"
    uri = "Example/invented@0000000:results"
    code = main(["export", "keycheck", str(RESULTS), "--out", str(out), "--source-uri", uri])
    assert code == 0
    assert read_store(out) == export_keycheck(RESULTS, source_uri=uri)
    printed = capsys.readouterr().out
    assert "Wrote 27 values, 9 bindings, 6 cases, 3 runs and 2 models" in printed
    assert BINDINGS_FROM_RUNS_CSV in printed and "models registry" in printed


def test_cli_export_says_that_it_drops_what_runs_say_they_share(tmp_path, capsys):
    results = copy_results(tmp_path)
    note = "Not exported: runs.csv shares_with_other_runs, which 2 run(s) fill in."
    assert main(["export", "keycheck", str(results), "--out", str(tmp_path / "a")]) == 0
    assert note in capsys.readouterr().out
    blank(results, "runs.csv", RUNS_COLUMNS, ("shares_with_other_runs",))
    assert main(["export", "keycheck", str(results), "--out", str(tmp_path / "b")]) == 0
    assert "shares_with_other_runs" not in capsys.readouterr().out


def test_cli_export_keeps_models_csv_words_on_request(tmp_path, capsys):
    out = tmp_path / "store"
    code = main(["export", "keycheck", str(RESULTS), "--out", str(out), "--models", "as_written"])
    assert code == 0
    assert read_store(out) == export_keycheck(RESULTS, models="as_written")
    assert "models as_written" in capsys.readouterr().out


def test_cli_export_reports_a_failure(tmp_path, capsys):
    code = main(["export", "keycheck", str(tmp_path / "absent"), "--out", str(tmp_path / "s")])
    assert code == 1
    assert "does not exist" in capsys.readouterr().err


def test_cli_lists_the_exporter(capsys):
    with pytest.raises(SystemExit) as stopped:
        build_parser().parse_args(["export", "keycheck", "--help"])
    assert stopped.value.code == 0
    printed = capsys.readouterr().out
    assert "RESULTS_DIR" in printed and "--models" in printed


def _load_script():
    path = ROOT / "scripts" / "keycheck_differential.py"
    spec = importlib.util.spec_from_file_location("keycheck_differential_script", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run_script(tmp_path, *extra):
    script = _load_script()
    out = tmp_path / "evidence.json"
    code = script.main(
        [
            str(RESULTS),
            "--out",
            str(out),
            "--work-dir",
            str(tmp_path / "work"),
            "--source-commit",
            "0" * 40,
            *extra,
        ]
    )
    return code, out


def test_evidence_script_writes_counts_and_hashes_only(tmp_path):
    code, out = _run_script(tmp_path, "--interim")
    assert code == 0
    evidence = json.loads(out.read_text(encoding="ascii"))
    assert evidence["schema"] == "crosscheck.evidence.keycheck_differential.v3"
    assert evidence["source"]["commit"] == "0" * 40
    assert evidence["source"]["interim"] is True
    assert "interim" in evidence["source"]["interim_note"]
    assert set(evidence["source"]["files"]) == {
        "answers.csv",
        "runs.csv",
        "models.csv",
        "causes.csv",
        "cause_cells.csv",
        "cell_status.csv",
        "agreement/board100_2026_key.csv",
    }
    assert evidence["source"]["files"]["causes.csv"]["rows"] == 5
    assert evidence["ledger_held"] is True
    assert evidence["ledger"]["every_exact_column_back"] is True
    assert evidence["cell_status_comparison"]["different_status"] == 6
    assert evidence["answers_identical"] and evidence["models_identical"]
    assert evidence["store_identical"] and evidence["differences_only_in_columns_not_held"]
    assert evidence["runs_identical"] is False
    assert "differences" not in evidence
    assert set(evidence["registry"]) == set(_load_script().REGISTRY_KEYS) | {
        "models_with_another_id"
    }
    assert evidence["registry"]["models_with_another_id"] == 1
    assert evidence["registry"]["model_fields_worded_differently"]["maintainer"] == 2
    assert evidence["table_counts"]["values"] == 27
    assert evidence["cell_status"]["by_run"]["alpha-1.0-2026"] == {
        "contested": 2,
        "resting_on_one_model": 6,
    }
    assert evidence["lineage"]["table"] == "registry"
    assert evidence["lineage"]["same_partitions_in_both_model_modes"] is True
    text = out.read_text(encoding="ascii")
    cells = [
        (name, column, row[column])
        for name, columns in (
            ("answers.csv", ("value", "unexpressed_facts", "map_computed")),
            (
                "runs.csv",
                (
                    "conventions",
                    "input_map",
                    "input_map_author",
                    "inputs_from_other_runs",
                    "shares_with_other_runs",
                    "source",
                    "note",
                ),
            ),
            ("models.csv", ("maintainer", "note")),
            (
                "causes.csv",
                (
                    "cause_id",
                    "answerer",
                    "release_or_build",
                    "fixed_in",
                    "quantities",
                    "summary",
                    "law",
                    "law_figure",
                    "who_is_right",
                    "existing_report",
                    "evidence",
                    "households",
                    "households_shared",
                    "opened_by",
                ),
            ),
            ("cause_cells.csv", ("case_id", "quantity", "answerer", "amount", "basis")),
            ("cell_status.csv", ("case_id", "quantity", "key_value")),
        )
        for row in read_rows(RESULTS / name)
        for column in columns
    ]
    # The answerer word "policybench-key" sits inside the repository's own name, which the
    # evidence records on purpose.
    repository = evidence["source"]["repository"]
    for name, column, cell in cells:
        for part in cell.split(" || "):
            if part and part != "0.00" and part not in repository:
                assert json.dumps(part)[1:-1] not in text, f"the evidence quotes {name} {column}"
    for case_id in ("case_a", "case_b", "case_c"):
        assert case_id not in text


def test_evidence_script_without_interim_records_no_note(tmp_path):
    code, out = _run_script(tmp_path)
    assert code == 0
    source = json.loads(out.read_text(encoding="ascii"))["source"]
    assert source["interim"] is False and "interim_note" not in source


def test_evidence_script_fails_when_a_held_column_does_not_come_back(tmp_path, monkeypatch):
    real = keycheck.project_answers

    def wrong(table):
        rows = real(table)
        rows[0] = {**rows[0], "value": rows[0]["value"] + "1"}
        return rows

    monkeypatch.setattr(keycheck, "project_answers", wrong)
    code, out = _run_script(tmp_path)
    assert code == 1
    evidence = json.loads(out.read_text(encoding="ascii"))
    assert evidence["differences_only_in_columns_not_held"] is False


# Property: every key-check-shaped table the exporter accepts comes back exactly


_IDS = st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789", min_size=1, max_size=6)
_NOTES = st.sampled_from(
    [
        "a fact",
        "another fact; with a semicolon",
        "a reading, with a comma",
        'a "quoted" note',
        "a note with é and 中",
        "a note||without spaces",
        " a note with a leading space",
        "a note over\ntwo lines",
    ]
)
_LAYERS = st.sampled_from(["maps/m1.py v1", "maps/unit.py v2", "Builder, every input", "x é"])
_AUTHORS = st.sampled_from(
    [
        "",
        "Invented maintainers",
        "an invented session (Claude Opus 5.5) wrote it",
        "a person, then GPT-6.1 reviewed it",
        "a builder; reviewed",
    ]
)
_TEXT = st.text(
    alphabet=st.characters(blacklist_categories=("Cs",), blacklist_characters="\x00"), max_size=12
)
_MODEL_NAMES = ["policyengine-us", "taxcalc", "taxsim", "model-x"]


def _number_text(x: float) -> str:
    return f"{x:.2f}"


@st.composite
def keycheck_tables(draw):
    names = draw(st.lists(st.sampled_from(_MODEL_NAMES), min_size=1, max_size=3, unique=True))
    models = [
        {
            "model": name,
            "kind": "rules model",
            "maintainer": draw(_TEXT.filter(lambda t: t.strip() != "")),
            "lineage": f"engine-{draw(st.integers(0, 2))}",
            "note": draw(_TEXT),
        }
        for name in names
    ]
    n_runs = draw(st.integers(1, 4))
    run_ids = [f"run-{i}.{draw(_IDS)}" for i in range(n_runs)]
    periods = {r: draw(st.sampled_from(["2024", "2025", "2026"])) for r in run_ids}
    runs = []
    for run_id in run_ids:
        layers = draw(st.lists(_LAYERS, max_size=3))
        text = " on ".join(layers)
        lenders = [r for r in run_ids if r != run_id and periods[r] == periods[run_id]]
        stated = ""
        if lenders and draw(st.booleans()):
            lender = draw(st.sampled_from(lenders))
            text += f"; an amount shared from {lender}"
            if draw(st.booleans()):
                stated = f"an amount paid, from {lender}"
        runs.append(
            {
                "run": run_id,
                "model": draw(st.sampled_from(names)),
                "release": draw(st.sampled_from(["", "1.0", "2.3.4", "test build 7"])),
                "period": periods[run_id],
                "conventions": draw(st.sampled_from(["", "conventions (c.py)", "none: law"])),
                "input_map": text,
                "input_map_author": draw(_AUTHORS),
                "inputs_from_other_runs": stated,
                "shares_with_other_runs": draw(st.sampled_from(["", "the engine with run-0"])),
                "source": draw(_TEXT),
                "note": draw(_TEXT),
            }
        )
    cases = draw(st.lists(_IDS, min_size=1, max_size=3, unique=True))
    quantities = draw(
        st.lists(st.sampled_from(["q_tax", "q_credit", "q_payroll"]), min_size=1, unique=True)
    )
    answers = []
    for run in runs:
        for case in cases:
            master = draw(st.lists(_NOTES, unique=True, max_size=4))
            computed_master = draw(st.lists(_NOTES, unique=True, max_size=2))
            for quantity in quantities:
                status = draw(st.sampled_from(["ok", "not_covered", "not_published", "error"]))
                if status == "ok":
                    number = draw(
                        st.floats(-1e9, 1e9, allow_nan=False) | st.sampled_from([0.0, -0.0])
                    )
                    value = _number_text(number)
                else:
                    value = ""
                notes = [n for n in master if draw(st.booleans())]
                computed = [n for n in computed_master if draw(st.booleans())]
                answers.append(
                    {
                        "case_set": "set-1",
                        "case_id": case,
                        "period": run["period"],
                        "quantity": quantity,
                        "model": run["model"],
                        "run": run["run"],
                        "value": value,
                        "status": status,
                        "unexpressed_facts": " || ".join(notes),
                        "map_computed": " || ".join(computed),
                    }
                )
    order = draw(st.permutations(range(len(answers))))
    return models, runs, [answers[i] for i in order]


@settings(
    max_examples=40,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow],
)
@given(keycheck_tables())
def test_property_export_then_project_gives_every_held_column_back(tmp_path, tables):
    """For every key-check-shaped table the exporter accepts, every held column comes back."""
    models, runs, answers = tables
    results = Path(tempfile.mkdtemp(dir=tmp_path))
    write_rows(results / "models.csv", MODELS_COLUMNS, models)
    write_rows(results / "runs.csv", RUNS_COLUMNS, runs)
    write_rows(results / "answers.csv", ANSWERS_COLUMNS, answers)
    result = differential(results, work_dir=results)
    assert result["answers_identical"] and result["models_identical"]
    assert result["store_identical"]
    expected_not_held = {
        f"runs.csv:{column}" for column in RUNS_NOT_HELD if any(r[column] for r in runs)
    }
    assert set(result["columns_not_held"]) == expected_not_held
    assert set(result["differences_by_column"]) == expected_not_held
    assert result["runs_identical"] is (not expected_not_held)
    exported = export_keycheck(results, models="as_written")
    authors = {r["run"]: r["input_map_author"] for r in runs}
    for binding in exported.bindings:
        assert binding.input_map_author == authors[binding.run]
        assert binding.input_map_author_kind is author_kind(authors[binding.run])
    registry = result["registry"]
    assert registry["exported"] is ("model-x" not in {m["model"] for m in models})
    if registry["exported"]:
        assert registry["store_identical"]
        assert registry["answers_identical"]
        others = {
            k: v for k, v in registry["differences_by_column"].items() if k.startswith("runs.csv")
        }
        assert others == result["differences_by_column"]
