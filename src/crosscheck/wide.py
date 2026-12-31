import pandas as pd

from .answers import answers


def from_wide(frame, *, case_id, entity_type, entity_id, period, questions, missing):
    """Pass column names for both ids and constants for entity_type and period."""
    for name in (case_id, entity_id):
        if pd.api.types.is_float_dtype(frame[name]):
            raise ValueError(f"Turn {name} into whole numbers or text: 7.0 and 7 are different ids")
    blocks = []
    for col, question in questions.items():
        block = pd.DataFrame(
            {
                "case_id": frame[case_id],
                "entity_type": entity_type,
                "entity_id": frame[entity_id],
                "question": question,
                "period": period,
                "attempt": "1",
                "status": "answered",
                "value": frame[col].replace("", None),
                "reason": None,
                "source_status": None,
                "raw": None,
            }
        ).reset_index(drop=True)
        empty = block.value.isna()
        if empty.any():
            if callable(missing):
                rules = [missing(col, row) for _, row in frame[empty.to_numpy()].iterrows()]
            else:
                rules = [(missing or {}).get(col)] * int(empty.sum())
            if unset := sum(rule is None for rule in rules):
                raise ValueError(f"Set missing for {col} ({unset} empty cells)")
            block.loc[empty, "status"] = [status for status, _ in rules]
            block.loc[empty, "reason"] = [reason for _, reason in rules]
        blocks.append(block)
    return answers(pd.concat(blocks, ignore_index=True))
