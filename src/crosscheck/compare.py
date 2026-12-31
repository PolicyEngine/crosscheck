import json
from collections.abc import Mapping
from dataclasses import dataclass
from math import isfinite
from numbers import Real

import pandas as pd

from .answers import KEY, answers
from .run import Run

OUTCOMES = ["within", "beyond", "left_only", "right_only", "neither"]


@dataclass
class Comparison:
    left: Run
    right: Run
    rows: pd.DataFrame
    differences: dict


def _pick(frame, picks, side):
    frame = answers(frame)
    choices = {str(k): str(v) for k, v in (picks or {}).items()}
    attempts = set(zip(frame.case_id, frame.attempt)) if choices else set()
    # Only answers with several attempts need a choice. An answer with one attempt always stays.
    several = frame.duplicated(KEY[:-1], keep=False)
    chosen = frame.attempt.eq(frame.case_id.map(choices)).fillna(False).astype(bool)
    kept = frame[~several | chosen]
    if len(kept) != len(frame.drop_duplicates(KEY[:-1])) or not choices.items() <= attempts:
        raise ValueError(
            f"Supply pick_{side} with an attempt that exists for every repeated answer of a case"
        )
    return kept


def _coverage(frame):
    return {
        q: (set(group.entity_type), set(group.period)) for q, group in frame.groupby("question")
    }


def compare(
    left, right, *, tolerance, relative=0.0, pick_left=None, pick_right=None, allow_partial=False
):
    a, b = left[0], right[0]
    if a.case_set != b.case_set:
        raise ValueError("Choose runs with the same case_set")
    if "partial" in (a.rows, b.rows) and not allow_partial:
        raise ValueError("Use complete runs or set allow_partial=True")
    x = _pick(left[1], pick_left, "left")
    y = _pick(right[1], pick_right, "right")
    cx, cy = _coverage(x), _coverage(y)
    for q in cx.keys() & cy.keys():
        if cx[q][0] != cy[q][0]:
            raise ValueError(f"Use the same entity_type for {q}")
        if not cx[q][1] & cy[q][1]:
            raise ValueError(f"Choose a shared period for {q}")
    # _pick leaves one attempt per key on each side, so its name plays no part in the match.
    rows = x.merge(y, how="outer", on=KEY[:-1], suffixes=("_left", "_right"), validate="1:1")
    if isinstance(tolerance, Mapping):
        if missing := set(rows.question) - tolerance.keys():
            raise ValueError(f"Provide tolerance for every question including {sorted(missing)}")
        limit = rows.question.map(tolerance)
    else:
        limit = pd.Series(tolerance, index=rows.index)
    if not isfinite(relative) or relative < 0 or not all(isfinite(t) and t >= 0 for t in limit):
        raise ValueError("Supply finite nonnegative tolerances")
    rows["difference"] = rows.value_left - rows.value_right
    scale = rows[["value_left", "value_right"]].abs().max(axis=1)
    close = (rows.difference.abs() <= limit) | (rows.difference.abs() <= relative * scale)
    lval, rval = rows.value_left.notna(), rows.value_right.notna()
    rows["outcome"] = "neither"
    rows.loc[lval, "outcome"] = "left_only"
    rows.loc[rval, "outcome"] = "right_only"
    rows.loc[lval & rval, "outcome"] = "beyond"
    rows.loc[lval & rval & close, "outcome"] = "within"
    differences = {}
    for field in ("law", "view", "settings", "input_map"):
        pair = getattr(a, field), getattr(b, field)
        if json.dumps(pair[0], sort_keys=True) != json.dumps(pair[1], sort_keys=True):
            differences[field] = "not known" if field == "law" and None in pair else pair
    return Comparison(a, b, rows, differences)


def tally(comparison, by=(), weights=None):
    rows = comparison.rows.copy()
    keys = [by] if isinstance(by, str) else list(by)
    if not keys:
        rows["_all"] = 0
    groups = rows.groupby((keys or ["_all"]) + ["outcome"], dropna=False, observed=True)

    def counts(series):
        result = series.unstack(fill_value=0).reindex(columns=OUTCOMES, fill_value=0)
        return result.reset_index() if keys else result.reindex([0], fill_value=0)

    result = counts(groups.size())
    if weights is not None:
        weights = {str(case): weight for case, weight in dict(weights).items()}
        if set(rows.case_id) - weights.keys():
            raise ValueError("Provide weights for every case")
        used = [weights[case] for case in rows.case_id.unique()]
        if not all(isinstance(w, Real) and isfinite(w) and w >= 0 for w in used):
            raise ValueError("Provide finite nonnegative weights for every case")
        rows["_weight"] = rows.case_id.map(weights).astype(float)
        weighted = counts(groups["_weight"].sum())
        for name in OUTCOMES:
            result[f"weight_{name}"] = weighted[name]
    return result


def share(tally, *, unanswered):
    if unanswered not in ("counts_against", "left_out"):
        raise ValueError("Choose counts_against or left_out for unanswered")
    names = OUTCOMES if unanswered == "counts_against" else OUTCOMES[:2]
    result = tally.copy()
    for prefix in ("", "weight_"):
        if prefix + "within" in tally:
            total = tally[[prefix + n for n in names]].sum(axis=1)
            result[prefix + "share"] = tally[prefix + "within"] / total.where(total != 0)
    return result
