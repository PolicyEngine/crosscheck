import re
from datetime import date

import pandas as pd

KEY = ["case_id", "entity_type", "entity_id", "question", "period", "attempt"]
COLUMNS = KEY + ["status", "value", "reason", "source_status", "raw"]
STATUSES = ["answered", "no_answer", "not_covered", "unreadable", "error"]
ENTITY = r"[a-z][a-z0-9_]*"


def valid_period(value):
    if re.fullmatch(r"\d{4}(-(?:0[1-9]|1[0-2]))?", value):
        return True
    if re.fullmatch(r"\d{4}-\d\d-\d\d/\d{4}-\d\d-\d\d", value):
        try:
            start, end = map(date.fromisoformat, value.split("/"))
            return start <= end
        except ValueError:
            return False
    return False


def _has_decimals(ids):
    if ids.dtype == object:
        return ids.dropna().map(lambda v: isinstance(v, float)).any()
    return pd.api.types.is_float_dtype(ids)


def answers(frame):
    """Validate keys and normalize nullable columns for comparison and storage."""
    if set(frame) != set(COLUMNS) or len(frame.columns) != len(COLUMNS):
        raise ValueError(f"Supply exactly these answer columns: {COLUMNS}")
    out = frame[COLUMNS].reset_index(drop=True)
    for col in ("case_id", "entity_id"):
        if _has_decimals(out[col]):
            raise ValueError(f"Turn {col} into whole numbers or text: 7.0 and 7 are different ids")
    for col in COLUMNS:
        if col != "value":
            out[col] = out[col].astype("string[pyarrow]")
    if any(out[c].fillna("").eq("").any() for c in KEY):
        raise ValueError("Fill in every answer key field")
    if not out.entity_type.str.fullmatch(ENTITY).all():
        raise ValueError("Use lowercase entity_type names")
    if not all(map(valid_period, out.period.unique())):
        raise ValueError("Use a year, month or ISO date interval for period")
    if out.duplicated(KEY).any():
        raise ValueError("Keep one row per unit, question, period and attempt in each case")
    if not out.status.isin(STATUSES).all():
        raise ValueError(f"Choose a status from {STATUSES}")
    out["value"] = out.value.astype("Float64")
    if out.value.isin([float("inf"), -float("inf")]).any():
        raise ValueError("Supply only finite values")
    if (out.value.notna() != out.status.eq("answered")).any():
        raise ValueError("Supply a finite value exactly for answered rows")
    needs = ~out.status.isin(["answered", "not_covered"])
    if (needs & out.reason.fillna("").str.strip().eq("")).any():
        raise ValueError("Give a reason for no_answer, unreadable or error")
    return out
