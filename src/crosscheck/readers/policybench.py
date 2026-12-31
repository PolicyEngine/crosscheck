import csv
import gzip
import hashlib
import json
import math
import re
from collections import defaultdict
from pathlib import Path

import pandas as pd

from ..answers import COLUMNS, KEY, answers
from ..run import Run, source, without_paths

# "head_start" is a programme, not the head's answer to "start".
PERSON = re.compile(r"(head(?!_start)|spouse|child\d+|dependent\d+)_(.+)")


def _row(case, variable, period, attempt, raw, error=None):
    if match := PERSON.fullmatch(variable):
        entity, unit, question = "person", match[1], "person_" + match[2]
    else:
        entity, unit, question = "household", case, variable
    status, reason, value = "answered", None, None
    if raw is None or raw == "":
        empty = "the file holds no value" if error is None else "the model gave no answer"
        status, reason = "no_answer", without_paths(error or empty)
    else:
        try:
            value = float(raw)
            if not math.isfinite(value) or "_" in str(raw):
                raise ValueError
        except (TypeError, ValueError, OverflowError):
            status, reason, value = "unreadable", "expected a finite number", None
    text = (raw or None) if error is not None else None
    return case, entity, unit, question, period, attempt, status, value, reason, None, text


def _predictions(path, period):
    # A model's whole reply stands in one field and can pass the csv module's usual limit.
    usual = csv.field_size_limit(2**31 - 1)
    try:
        with gzip.open(path, "rt", encoding="utf-8-sig", newline="") as stream:
            for item in csv.DictReader(stream):
                raw, error = item["prediction"], item["error"]
                row = _row(item["scenario_id"], item["variable"], period, "1", raw, error)
                yield item["model"], row
    finally:
        csv.field_size_limit(usual)


def _reference(outputs, readings, period):
    listed = json.loads(readings.read_bytes())["households"]
    households = {str(h["scenario_id"]): h for h in listed}
    if len(households) != len(listed) or not all(h["rows"] for h in listed):
        raise ValueError("List each household once in reference_readings.json, with its rows")
    with outputs.open(encoding="utf-8-sig", newline="") as stream:
        for item in csv.DictReader(stream):
            cid, variable = item["scenario_id"], item["variable"]
            h = households.get(cid)
            if h is None:
                yield "ruling", _row(cid, variable, period, "1", item["value"])
            elif variable not in h["outputs"]:
                for row in h["rows"]:
                    attempt = "-".join(map(str, row["readings"]))
                    yield "ruling", _row(cid, variable, period, attempt, item["value"])
    for cid, h in households.items():
        for row in h["rows"]:
            attempt = "-".join(map(str, row["readings"]))
            for variable, value in zip(h["outputs"], row["values"], strict=True):
                yield "ruling", _row(cid, variable, period, attempt, value)


def _frames(records):
    # Bound the lifetime of Python strings even if the models are interleaved.
    parts = defaultdict(list)
    batch = []

    def flush():
        groups = defaultdict(list)
        for name, row in batch:
            groups[name].append(row)
        for name, rows in groups.items():
            parts[name].append(answers(pd.DataFrame(rows, columns=COLUMNS)))
        batch.clear()

    for record in records:
        batch.append(record)
        if len(batch) >= 50000:
            flush()
    if batch:
        flush()
    for model, blocks in parts.items():
        frame = pd.concat(blocks, ignore_index=True)
        if len(blocks) > 1 and frame.duplicated(KEY).any():
            raise ValueError("Keep one row per answer key across batches")
        yield model, frame


def read_policybench(folder, *, case_set, publishable, period):
    """Read model predictions and expand accepted readings into separate attempts.

    Name the households in case_set: two releases number theirs alike and hold different ones.
    """
    folder = Path(folder)
    predictions = folder / "predictions.csv.gz"
    outputs = folder / "reference_outputs.csv"
    readings = folder / "reference_readings.json"
    models = _predictions(predictions, period)
    reference = _reference(outputs, readings, period)
    runs = []
    for kind, records, sources in (
        ("ai_model", models, [source(predictions)]),
        ("ruling", reference, [source(outputs), source(readings)]),
    ):
        for engine, frame in _frames(records):
            key = json.dumps([case_set, period, kind, engine, sources]).encode()
            run_id = "policybench-" + hashlib.sha256(key).hexdigest()[:24]
            run = Run(run_id, engine, kind, case_set, publishable, sources=sources)
            runs.append((run, frame))
    return runs
