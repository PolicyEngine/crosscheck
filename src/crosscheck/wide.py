import pandas as pd

from .answers import answers


def from_wide(frame, *, case_id, entity_type, entity_id, period, questions, missing):
    """Pass column names for both ids and constants for entity_type and period."""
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
        for i in block.index[empty]:
            rule = missing(col, frame.iloc[i]) if callable(missing) else (missing or {}).get(col)
            if rule is None:
                raise ValueError(f"Set missing for {col} ({empty.sum()} empty cells)")
            block.loc[i, ["status", "reason"]] = rule
        blocks.append(block)
    return answers(pd.concat(blocks, ignore_index=True))
