import gzip
import json

import pandas as pd
import pytest

from crosscheck import compare
from crosscheck.readers.policybench import _row, read_policybench


def test_policybench(tmp_path):
    """Preserve prediction text and distinguish people and alternate rulings from ordinary cases."""
    with gzip.open(tmp_path / "predictions.csv.gz", "wt") as stream:
        stream.write(
            "model,scenario_id,variable,prediction,error,raw_response\n"
            f"alpha,a,head_seed,03.00,,{'long reply ' * 20_000}\n"
            "beta,b,spouse_seed,,offline\n"
            "alpha,a,child2_seed,NaN,\n"
            "beta,a,dependent3_seed,inf,\n"
            "alpha,b,soil,,\n"
            "alpha,c,soil,mud,\n"
        )
    (tmp_path / "reference_outputs.csv").write_text(
        "scenario_id,variable,value\na,head_seed,7\na,soil,5\nb,soil,6\n"
    )
    data = {
        "households": [
            {
                "scenario_id": "a",
                "outputs": ["head_seed"],
                "rows": [
                    {"readings": [0], "values": [3]},
                    {"readings": [1], "values": [4]},
                ],
            },
            {
                "scenario_id": "c",
                "outputs": ["soil"],
                "rows": [{"readings": [0, 1, 0], "values": [2]}],
            },
        ]
    }
    (tmp_path / "reference_readings.json").write_text(json.dumps(data))
    a, b, ruling = read_policybench(tmp_path, case_set="hedges", publishable=True, period="2041")
    assert [run.kind for run, _ in (a, b, ruling)] == ["ai_model", "ai_model", "ruling"]
    assert a[1].raw.fillna("none").tolist() == ["03.00", "NaN", "none", "mud"]
    assert list(a[1].status) == ["answered", "unreadable", "no_answer", "unreadable"]
    assert a[1].reason.iloc[2] == "the model gave no answer"
    assert list(b[1].entity_id) == ["spouse", "dependent3"]
    assert b[1].reason.iloc[0] == "offline" and b[1].status.iloc[1] == "unreadable"
    assert a[1].entity_id.iloc[1] == "child2"
    frame = ruling[1].set_index(["case_id", "question", "attempt"])
    assert frame.loc[("a", "person_seed", "0"), "value"] == 3.0000
    assert frame.loc[("a", "person_seed", "1"), "value"] == 4.0000
    for attempt in ("0", "1"):
        assert frame.loc[("a", "soil", attempt), "value"] == 5.0000
    assert frame.loc[("b", "soil", "1"), "value"] == 6.0000
    assert frame.loc[("c", "soil", "0-1-0"), "value"] == 2.0000
    assert pd.isna(a[1].value.iloc[1])
    result = compare(a, ruling, tolerance=0, pick_right={"a": "0", "c": "0-1-0"})
    assert (result.rows.outcome == "within").sum() == 1


@pytest.mark.parametrize(
    "households",
    [
        [{"scenario_id": "a", "outputs": ["soil"], "rows": []}],
        [{"scenario_id": "a", "outputs": ["soil"], "rows": [{"readings": [0], "values": [1]}]}] * 2,
    ],
)
def test_lost_rulings(tmp_path, households):
    """A household without accepted answers, or listed twice, would lose some of them."""
    with gzip.open(tmp_path / "predictions.csv.gz", "wt") as stream:
        stream.write("model,scenario_id,variable,prediction,error\n")
    (tmp_path / "reference_outputs.csv").write_text("scenario_id,variable,value\na,soil,7\n")
    (tmp_path / "reference_readings.json").write_text(json.dumps({"households": households}))
    with pytest.raises(ValueError, match="List each household once"):
        read_policybench(tmp_path, case_set="hedges", publishable=True, period="2041")


def test_words_and_numbers():
    """head_start is a programme, and 1_000 is no more a number than 1,000."""
    assert _row("a", "head_start", "2041", "1", "1", "")[1:4] == ("household", "a", "head_start")
    assert _row("a", "head_head_start", "2041", "1", "1", "")[1:4] == (
        "person",
        "head",
        "person_head_start",
    )
    assert _row("a", "soil", "2041", "1", "1_000", "")[6] == "unreadable"
    assert _row("a", "soil", "2041", "1", "")[8] == "the file holds no value"
