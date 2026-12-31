# crosscheck

A shared row format for comparing tax-benefit models case by case.

Each comparison tool keeps running its own models and exports its answers as rows in one format. This package holds that format. It runs no model and depends on no engine.

Store each engine's answers once. Choose any two runs and a tolerance when you want to compare them. Adding another engine takes one more run.

**A run holds one answer per household, under the household's id. A run over licensed survey data never goes into a public store, not even with changed ids.** Each run says whether it's publishable, each store says whether it's public, and a public store refuses a run that isn't publishable. Neither has a default. A run record refuses text that holds a path on somebody's machine, but no pattern finds every path, so read a record before you publish it.

## The format

| Part | Contents |
| --- | --- |
| `manifest.json` | Whether the store is public, then relative paths, SHA256 digests, byte sizes and table row counts |
| `runs/<id>/run.json` | One engine, its version and settings, the case set, law and sources |
| `runs/<id>/answers.parquet` | One row per case, entity type, entity id, question, period and attempt. Each row records status, value, reason, source status and raw text. |
| Caller’s `questions.yaml` | Definitions, units and the scope of each engine's outputs |
| In memory | Comparisons, counts and agreement rates |

## Compare two engines

Use Python 3.11 or later. From the checkout, run `uv sync --locked` and paste this example into `uv run python`.

The invented table has a row for each tax unit. Two tax units in the first household share one SPM unit. Both rows carry the same benefit. Keep one row per case and SPM unit so the benefit counts once.

```python
from tempfile import TemporaryDirectory
import pandas as pd
from crosscheck import Run, compare, create_store, from_wide, read_run, share, tally, write_run

tax = pd.DataFrame(
    {
        "case": ["oak", "oak", "elm", "ash"],
        "tax": ["a", "b", "c", "d"],
        "spm": ["u", "u", "v", "w"],
        "alpha": [8, 8, 6, 9],
        "beta": [8, 8, 7, None],
    }
)
units = tax.drop_duplicates(["case", "spm"])

with TemporaryDirectory() as store:
    create_store(store, public=True)
    for engine in ("alpha", "beta"):
        run = Run(engine, engine, "rules_engine", "trees", publishable=True)
        answers = from_wide(
            units,
            case_id="case",
            entity_type="spm_unit",
            entity_id="spm",
            period="2041",
            questions={engine: "garden_benefit"},
            missing={engine: ("no_answer", "household too large")},
        )
        write_run(store, run, answers)
    result = compare(read_run(store, "alpha"), read_run(store, "beta"), tolerance=0)

print(result.rows[["case_id", "outcome", "reason_right"]])
counts = tally(result)
print(share(counts, unanswered="counts_against")["share"].item())
print(share(counts, unanswered="left_out")["share"].item())
```

Only oak is within tolerance. Elm is beyond it. For ash, beta gave no answer. Counting all three gives one third. Counting only cases with two answers gives one half.

## Write a reader

Read the tool's table into a pandas DataFrame. Choose columns for the case and unit ids. Check repeated values for consistency before keeping one row per unit. Passing the original tax table above to `from_wide` raises a duplicate-key error.

Call `from_wide` once per engine and unit type. Give it a constant period and map each output column to a question name. For each empty cell supply a status and reason through a column mapping or a function of the column name and original row. Leave out records the source never mentioned. Combine blocks for the same run with `pd.concat` and return the run and its answers together.

Give two runs the same `case_set` only when they hold the same households under the same ids. A new release that numbers its households from 1 again needs a new name, or `compare` would pair strangers.

Use `read_axiom_report` for axiom-oracles reports and `read_policybench` for PolicyBench folders. See [the format](docs/format.md) for arguments and checks.

## What version 1 leaves out

The store holds answers only. It has no household records, input facts, explanations of differences, lineage or cell status. It ships no question catalogue. It never saves comparisons or chooses an agreement denominator for you.
