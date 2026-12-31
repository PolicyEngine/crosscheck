import json
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import pandas as pd
import pytest
import yaml
from hypothesis import given, settings
from hypothesis import strategies as st

from crosscheck import (
    Run,
    check_questions,
    check_store,
    compare,
    create_store,
    from_wide,
    list_runs,
    read_run,
    scope_gaps,
    share,
    tally,
    write_run,
)
from crosscheck.answers import answers as valid
from crosscheck.compare import OUTCOMES
from crosscheck.store import _entry

A = Run("alpha", "alpha", "published", "garden", True)
SOURCE = {"name": "x.csv", "role": "other", "sha256": "0" * 64, "bytes": 1}
B = Run("beta", "beta", "rules_engine", "garden", True)


def wide(frame, col="x", **kwargs):
    return from_wide(
        frame,
        case_id="id",
        entity_type="spm_unit",
        entity_id="unit",
        period="2041",
        questions={col: "seed"},
        missing=kwargs.get("missing", {col: ("no_answer", "too large")}),
    )


def rows(values):
    return wide(pd.DataFrame({"id": range(len(values)), "unit": "u", "x": values}))


values = st.lists(st.one_of(st.none(), st.integers(-20, 20)), max_size=9)


@settings(max_examples=35, deadline=None)
@given(values)
def test_storage(values):
    """All rows round-trip and reversing their order leaves every byte unchanged."""
    frame = rows(values)
    with TemporaryDirectory() as temp:
        first, second = Path(temp) / "a", Path(temp) / "b"
        create_store(first, public=True)
        create_store(second, public=True)
        write_run(first, A, frame)
        write_run(second, A, frame.iloc[::-1])
        for p in first.rglob("*"):
            if p.is_file():
                assert p.read_bytes() == (second / p.relative_to(first)).read_bytes()
        run, result = read_run(first, A.id)
        assert run == A
        pd.testing.assert_frame_equal(frame, result)


@settings(max_examples=40, deadline=None)
@given(values, values)
def test_mirror(x, y):
    """Swapping runs mirrors outcomes and signs, counts every row and excludes missing values."""
    left, right = (A, rows(x)), (B, rows(y))
    ab = compare(left, right, tolerance=1)
    ba = compare(right, left, tolerance=1)
    mirror = {"left_only": "right_only", "right_only": "left_only"}
    assert list(ab.rows.outcome.replace(mirror)) == list(ba.rows.outcome)
    assert ab.rows.difference.equals(-ba.rows.difference)
    assert tally(ab)[OUTCOMES].sum().sum() == max(len(x), len(y))
    assert ab.rows.query("outcome == 'within'")[["value_left", "value_right"]].notna().all().all()


def test_three_counts():
    """One table supports both denominators and independent stored verdicts."""
    left, right = (A, rows([5, 8, None, None])), (B, rows([5, 9, 0, None]))
    result = compare(left, right, tolerance={"seed": 0})
    counts = tally(result, by="question", weights=dict(zip("0123", [2, 1, 1, 1])))
    assert share(counts, unanswered="counts_against").share.item() == 0.25
    assert share(counts, unanswered="left_out").share.item() == 0.5
    assert share(counts, unanswered="counts_against").weight_share.item() == 0.4
    verdicts = [True, True, False, False]
    report = compare(left, right, tolerance=0, relative=1 / 9)
    assert list(report.rows.outcome == "within") == verdicts
    assert share(tally(report), unanswered="counts_against").share.item() == 0.5
    empty = compare((A, rows([None])), (B, rows([])), tolerance=0)
    assert pd.isna(share(tally(empty), unanswered="left_out").share.item())


def test_units():
    """A shared benefit counts once and an oversized case keeps its refusal reason."""
    frame = pd.DataFrame(
        {
            "id": ["a", "a", "b"],
            "tax": ["i", "j", "k"],
            "unit": ["u", "u", "v"],
            "x": [3, 3, 4],
            "y": [3, 3, None],
        }
    )
    with pytest.raises(ValueError, match="Keep one row per unit"):
        wide(frame)
    units = frame.drop_duplicates(["id", "unit"])
    left, right = wide(units), wide(units, "y", missing=lambda col, row: ("no_answer", "too large"))
    result = compare((A, left), (B, right), tolerance=0)
    assert list(result.rows.outcome) == ["within", "left_only"]
    assert right.status.iloc[1] == "no_answer" and right.reason.iloc[1] == "too large"
    with pytest.raises(ValueError, match="Set missing for y .*1 empty"):
        wide(units, "y", missing={})


def test_attempts():
    """Both sides must explicitly select an existing alternative for each repeated case."""
    both = pd.concat([rows([1]), rows([2]).assign(attempt="0")])
    for side in ("left", "right"):
        runs = [(A, both), (B, rows([2]))]
        if side == "right":
            runs.reverse()
        for pick in ({}, {"0": "x"}):
            with pytest.raises(ValueError, match=f"Supply pick_{side}"):
                compare(*runs, tolerance=0, **{f"pick_{side}": pick})
        result = compare(*runs, tolerance=0, **{f"pick_{side}": {"0": "0"}})
        assert result.rows.outcome.item() == "within"


def test_comparability():
    """Require compatible complete runs, explicit rates and full mappings. Surface metadata gaps."""
    a, b = (A, rows([1])), (B, rows([2]))
    partial = replace(B, rows="partial", rows_note="sample", law="2041", view="small")
    with pytest.raises(ValueError, match="Choose runs.*case_set"):
        compare(a, (replace(B, case_set="orchard"), b[1]), tolerance=1)
    with pytest.raises(ValueError, match="allow_partial=True"):
        compare(a, (partial, b[1]), tolerance=1)
    result = compare(a, (partial, b[1]), allow_partial=True, tolerance=1)
    assert result.differences == {"law": "not known", "view": (None, "small")}
    with pytest.raises(ValueError, match="same entity_type"):
        compare(a, (B, b[1].assign(entity_type="person")), tolerance=1)
    with pytest.raises(ValueError, match="shared period"):
        compare(a, (B, b[1].assign(period="2042")), tolerance=1)
    with pytest.raises(ValueError, match="Provide tolerance.*seed"):
        compare(a, b, tolerance={})
    with pytest.raises(ValueError, match="Provide weights"):
        tally(result, weights={})
    with pytest.raises(ValueError, match="Choose counts_against"):
        share(tally(result), unanswered="ignore")
    with pytest.raises(TypeError, match="unanswered"):
        share(tally(result))
    with pytest.raises(TypeError, match="tolerance"):
        compare(a, b)


@pytest.mark.parametrize(
    "name", ["/a", "~", "~/x", "C:abc", r"C:\a", r"..\a", "a/../b", r"\\a\b", "file:///a", ""]
)
def test_paths(name):
    """Published sources must stay relative on Unix and Windows."""
    with pytest.raises(ValueError, match="Use a relative"):
        replace(A, sources=[SOURCE | {"name": name}])


@pytest.mark.parametrize("name", ["", ".a", "A", "a/b", "a" * 121, "nul", "a."])
def test_ids(name):
    """Only portable run ids can become directories."""
    with pytest.raises(ValueError, match="run id"):
        replace(A, id=name)


@pytest.mark.parametrize(
    "changes, hint",
    [
        ({"value": float("inf")}, "finite"),
        ({"value": float("nan")}, "finite"),
        ({"status": "not_covered"}, "exactly"),
        ({"status": "error", "value": None}, "Give a reason"),
        ({"status": "other"}, "Choose a status"),
        ({"period": "2041-13"}, "Use a year"),
        ({"entity_type": "A"}, "Use lowercase"),
        ({"question": ""}, "Fill in"),
    ],
)
def test_invalid_answers(tmp_path, changes, hint):
    """Reject malformed keys, statuses and amounts before publishing."""
    create_store(tmp_path, public=True)
    with pytest.raises(ValueError, match=hint):
        write_run(tmp_path, A, rows([1]).assign(**changes))


def test_immutable(tmp_path):
    """Rewrites are idempotent, changed runs need new ids and tampering is reported."""
    create_store(tmp_path, public=True)
    write_run(tmp_path, A, rows([1]))
    write_run(tmp_path, A, rows([1]))
    check_store(tmp_path)
    assert list_runs(tmp_path) == ["alpha"]
    with pytest.raises(ValueError, match="Choose a new run id"):
        write_run(tmp_path, A, rows([2]))
    (tmp_path / "extra").touch()
    with pytest.raises(ValueError, match="remove unknown.*extra"):
        check_store(tmp_path)
    (tmp_path / "runs/alpha/run.json").write_text("{}")
    with pytest.raises(ValueError, match="Restore.*manifest"):
        read_run(tmp_path, A.id)


def test_questions(tmp_path):
    """Report problems together, and read silence in a scope as following the definition."""
    path = tmp_path / "questions.yaml"
    path.write_text("seed: {unit: bad, engines: {alpha: {scope: {x: bad}}}}")
    with pytest.raises(ValueError) as exc:
        check_questions(path)
    fields = ["label", "what", "unit", "entity_type", "includes", "leaves_out", "source", "scope"]
    for term in [*fields, "law"]:
        assert term in str(exc.value)
    q = {
        "label": "Seeds",
        "what": "Count seeds in the garden.",
        "entity_type": "household",
        "unit": "count",
        "includes": ["peas", "beans"],
        "leaves_out": ["pips", "husks"],
        "law": None,
        "engines": {
            "alpha": {"source": "x", "scope": {"beans": "excluded", "pips": "folded_in"}},
            "beta": {"source": ["y"], "scope": {"peas": "folded_in", "husks": "not_modeled"}},
        },
    }
    path.write_text(yaml.safe_dump({"seed": q}))
    checked = check_questions(path)
    gaps = scope_gaps(checked, "seed", "alpha", "beta")
    assert gaps == {"beans": ("excluded", "included"), "pips": ("folded_in", "excluded")}
    with pytest.raises(ValueError, match="Describe .*gamma"):
        scope_gaps(checked, "seed", "alpha", "gamma")
    q["leaves_out"].append("peas")
    path.write_text(yaml.safe_dump({"seed": q}))
    with pytest.raises(ValueError, match="not both"):
        check_questions(path)


@pytest.mark.parametrize(
    "fields, hint",
    [
        ({"rows": "partial"}, "explain partial"),
        ({"rows_note": "sample"}, "Use null"),
        ({"format": "other"}, "Use format"),
        ({"kind": "other"}, "Set kind"),
        ({"release": ""}, "use null"),
        ({"sources": [SOURCE | {"role": "bad"}]}, "Choose a documented"),
        ({"sources": [SOURCE | {"path": "/x"}]}, "exactly name, role"),
        ({"sources": [SOURCE | {"sha256": "x"}]}, "Supply the source"),
        ({"note": "see /Users/robin/x"}, "Take local paths out"),
        ({"settings": {"map": ["C:/robin"]}}, "Take local paths out"),
    ],
)
def test_run_fields(fields, hint):
    """Run metadata must describe a v1 run and explain partial coverage."""
    with pytest.raises(ValueError, match=hint):
        replace(A, **fields)


def test_bad_tolerance_and_columns(tmp_path):
    """Tolerances must be usable and no answer columns may be silently lost."""
    with pytest.raises(ValueError, match="Supply finite nonnegative"):
        compare((A, rows([1])), (B, rows([1])), tolerance=-1)
    create_store(tmp_path, public=True)
    with pytest.raises(ValueError, match="Supply exactly"):
        write_run(tmp_path, A, rows([1]).assign(extra=0))


def test_metadata_types():
    """Require mappings for settings and package versions, and meaningful partial notes."""
    with pytest.raises(ValueError, match="Map setting names"):
        replace(A, settings=[])
    with pytest.raises(ValueError, match="Map package names"):
        replace(A, packages={"alpha": ""})
    with pytest.raises(ValueError, match="Explain partial"):
        replace(A, rows="partial", rows_note=" ")
    result = compare((A, rows([1])), (B, rows([1])), tolerance=0)
    with pytest.raises(ValueError, match="Provide finite nonnegative"):
        tally(result, weights={"0": float("nan")})


def test_missing_manifest_entry(tmp_path):
    """Both files of every published run must remain present and intact."""
    create_store(tmp_path, public=True)
    write_run(tmp_path, A, rows([1]))
    (tmp_path / "runs/alpha/answers.parquet").write_bytes(b"broken")
    with pytest.raises(ValueError, match="Restore.*manifest"):
        check_store(tmp_path)
    with pytest.raises(ValueError, match="Restore.*manifest"):
        read_run(tmp_path, A.id)


def test_publishing(tmp_path):
    """Rows that may not be published never stand in a public store, however they got there."""
    with pytest.raises(TypeError, match="publishable"):
        Run("alpha", "alpha", "published", "garden")
    with pytest.raises(TypeError, match="Set publishable"):
        replace(A, publishable=None)
    with pytest.raises(TypeError, match="public"):
        create_store(tmp_path / "x")
    closed = replace(A, publishable=False)
    public, private = tmp_path / "public", tmp_path / "private"
    create_store(public, public=True)
    create_store(private, public=False)
    with pytest.raises(ValueError, match="private store"):
        write_run(public, closed, rows([1]))
    assert list_runs(public) == []
    write_run(private, closed, rows([1]))
    write_run(private, B, rows([1]))
    check_store(private)
    path = private / "manifest.json"
    path.write_text(path.read_text().replace('"public": false', '"public": true'))
    with pytest.raises(ValueError, match="Take runs/alpha out"):
        check_store(private)
    with pytest.raises(ValueError, match="new or empty folder"):
        create_store(private, public=False)
    with pytest.raises(ValueError, match="create_store"):
        write_run(tmp_path / "none", A, rows([1]))


def test_unfinished_folder(tmp_path):
    """A crash between the two renames leaves a folder that says how to go on."""
    create_store(tmp_path, public=True)
    manifest = (tmp_path / "manifest.json").read_bytes()
    write_run(tmp_path, A, rows([1]))
    (tmp_path / "manifest.json").write_bytes(manifest)
    with pytest.raises(ValueError, match="Remove the unfinished folder runs/alpha"):
        write_run(tmp_path, A, rows([1]))


def test_attempt_names_do_not_split_a_pair():
    """Two single answers to one question meet, whatever their attempts are called."""
    other = rows([2]).assign(attempt="0-1")
    result = compare((A, rows([2])), (B, other), tolerance=0)
    assert result.rows.outcome.item() == "within"
    assert result.rows.attempt_right.item() == "0-1"


def test_float_ids():
    """An id that pandas turned into 7.0 would never meet the same id written 7."""
    with pytest.raises(ValueError, match="Turn case_id into whole numbers"):
        wide(pd.DataFrame({"id": [7.0], "unit": "u", "x": [1]}))
    mixed = rows([1, 2]).assign(case_id=pd.Series([7.0, "b"], dtype=object))
    with pytest.raises(ValueError, match="Turn case_id into whole numbers"):
        compare((A, mixed), (B, mixed), tolerance=0)


@pytest.mark.parametrize(
    "ids",
    [
        pd.Series([7.0, 8.0]).astype("category"),
        pd.Series([np.float32(7), "b"], dtype=object),
        pd.Series([Decimal("7.0"), "b"], dtype=object),
    ],
)
def test_decimal_ids_in_other_types(ids):
    """The values count, whatever type the column has. A table without rows holds none."""
    with pytest.raises(ValueError, match="Turn case_id into whole numbers"):
        valid(rows([1, 2]).assign(case_id=ids))
    empty = rows([1]).iloc[:0]
    assert valid(empty.assign(case_id=empty.case_id.astype(float))).empty


def test_ordinary_text_is_no_path():
    """Fractions, units, web addresses and parameter names stay."""
    for text in ("about ~3/4 of rows", "USD /month", "https://x.org/a", "/gov/irs/credits", "n/a"):
        assert replace(A, note=text).note == text
    for text in (
        "path:/Users/robin/x",
        "</home/robin>",
        "~robin/x",
        r"\\host\x",
        r"\Users\robin\x",
        "sqlite:////tmp/a",
    ):
        with pytest.raises(ValueError, match="Take local paths out"):
            replace(A, note=text)


def test_law_is_text():
    """2041 and "2041" are one law, so only the text is accepted."""
    for field in ("law", "release", "build_date"):
        with pytest.raises(TypeError, match=f"Give {field} as text"):
            replace(A, **{field: 2041})


def test_picks_touch_only_repeated_answers():
    """A pick settles the answers with several attempts and leaves every other answer alone."""

    def left(attempts):
        parts = [rows([v]).assign(question=q, attempt=t) for q, t, v in attempts]
        return A, pd.concat(parts)

    right = B, pd.concat([rows([6]).assign(question="q1"), rows([7]).assign(question="q2")])
    several = left([("q1", "1", 5), ("q1", "2", 6), ("q2", "1", 7), ("q3", "1", 9)])
    result = compare(several, right, tolerance=0, pick_left={"0": "2"}).rows
    assert dict(zip(result.question, result.outcome)) == {
        "q1": "within",
        "q2": "within",
        "q3": "left_only",
    }
    several = left([("q1", "1", 5), ("q1", "2", 6), ("q2", "1", 7), ("q2", "3", 8)])
    with pytest.raises(ValueError, match="every repeated answer"):
        compare(several, right, tolerance=0, pick_left={"0": "2"})


def test_weights():
    """A pandas Series works as weights, and a negative weight can't bend a share."""
    result = compare((A, rows([1, 2])), (B, rows([1, 3])), tolerance=0)
    counts = tally(result, weights=pd.Series({0: 3.0, 1: 1.0}))
    assert share(counts, unanswered="left_out").weight_share.item() == 0.75
    with pytest.raises(ValueError, match="nonnegative weights"):
        tally(result, weights={"0": 2, "1": -1})


def test_settings_survive_storage(tmp_path):
    """A run equals its stored copy, and True and 1 are two settings."""
    create_store(tmp_path, public=True)
    run = replace(A, settings={"pair": (1, 2), "on": True})
    write_run(tmp_path, run, rows([1]))
    assert read_run(tmp_path, A.id)[0] == run
    with pytest.raises(ValueError, match="Choose a new run id"):
        write_run(tmp_path, replace(run, settings={"pair": [1, 2], "on": 1}), rows([1]))
    other = replace(B, settings={"pair": [1, 2], "on": 1})
    result = compare((run, rows([1])), (other, rows([1])), tolerance=0)
    assert "settings" in result.differences


def test_same_answers_in_other_bytes(tmp_path):
    """A run written by another library version is the same run."""
    create_store(tmp_path, public=True)
    write_run(tmp_path, A, rows([1]))
    path, manifest = tmp_path / "runs/alpha/answers.parquet", tmp_path / "manifest.json"
    pd.read_parquet(path).to_parquet(path, compression="gzip", index=False)
    data = json.loads(manifest.read_text())
    data["files"]["runs/alpha/answers.parquet"] = _entry(path)
    manifest.write_text(json.dumps(data))
    write_run(tmp_path, A, rows([1]))
    with pytest.raises(ValueError, match="Choose a new run id"):
        write_run(tmp_path, A, rows([2]))


def test_store_with_half_a_run(tmp_path):
    """A run without its answers, or in another run's folder, never passes the check."""
    create_store(tmp_path, public=True)
    write_run(tmp_path, A, rows([1]))
    manifest = tmp_path / "manifest.json"
    whole = json.loads(manifest.read_text())
    (tmp_path / "runs/alpha").rename(tmp_path / "runs/beta")
    moved = {name.replace("alpha", "beta"): entry for name, entry in whole["files"].items()}
    manifest.write_text(json.dumps(whole | {"files": moved}))
    with pytest.raises(ValueError, match="Rename the folder"):
        check_store(tmp_path)
    (tmp_path / "runs/beta/answers.parquet").unlink()
    del moved["runs/beta/answers.parquet"]
    manifest.write_text(json.dumps(whole | {"files": moved}))
    with pytest.raises(ValueError, match="Restore runs/beta/answers.parquet"):
        check_store(tmp_path)


def test_listed_file_of_no_run(tmp_path):
    """A file that belongs to no run doesn't pass, even when the manifest lists it."""
    create_store(tmp_path, public=True)
    write_run(tmp_path, A, rows([1]))
    manifest = tmp_path / "manifest.json"
    before = manifest.read_text()
    for name in ("runs/alpha/extra.json", "notes.json"):
        extra = tmp_path / name
        extra.write_text("{}")
        data = json.loads(before)
        data["files"][name] = _entry(extra)
        manifest.write_text(json.dumps(data))
        with pytest.raises(ValueError, match="belong to no run"):
            check_store(tmp_path)
        extra.unlink()


def test_repeated_question_key(tmp_path):
    """YAML would keep the last of two equal keys and lose the first one's scope."""
    path = tmp_path / "questions.yaml"
    path.write_text("a: &a {unit: count}\nb: &b {<<: *a, unit: rate}\nc: {<<: *b, unit: count}\n")
    with pytest.raises(ValueError, match="c: supply what"):
        check_questions(path)
    path.write_text("a: &a {unit: count}\nseed:\n  <<: *a\n  label: Seeds\n")
    with pytest.raises(ValueError, match="seed: supply what"):
        check_questions(path)
    path.write_text("seed:\n  unit: count\n  unit: rate\n")
    with pytest.raises(ValueError, match="Write .*unit.* once"):
        check_questions(path)
