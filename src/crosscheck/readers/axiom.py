import json
import math
import re
from collections import defaultdict
from pathlib import Path

import pandas as pd

from ..answers import COLUMNS, answers
from ..run import Run, source


class IncompleteReport(ValueError):
    """The report cannot establish complete coverage."""


def _require(condition, detail):
    if not condition:
        raise IncompleteReport(f"Supply a complete report: {detail}")


def _columns(case):
    names = [k for k in case if re.fullmatch(r"axiom|policyengine|taxsim(?:_\d{4})?", k)]
    for key in case:
        if key.startswith("axiom_vs_"):
            _require(key[9:] in names, f"missing engine value for {key}")
    _require("axiom" in names and len(names) >= 2, "missing engine values")
    for name in names:
        if name != "axiom":
            verdict = case.get(f"axiom_vs_{name}", case if len(names) == 2 else {})
            yield "axiom", name, case["concept"], case, verdict.get("match"), verdict


def _pairs(case):
    if "left_engine" not in case:
        yield from _columns(case)
        return
    a, b = case["left_engine"], case["right_engine"]
    for key in ("matches", "mismatches"):
        _require(isinstance(case.get(key, []), list), f"supply a list for {key}")
        for item in case.get(key, []):
            _require(isinstance(item, dict), f"missing entry in {key}")
            _require("left" in item and "right" in item, "missing left or right value")
            _require(item.get("concept"), "missing concept")
            values = {a: item["left"], b: item["right"]}
            yield a, b, item["concept"], values, key == "matches", item


def _value(value, error):
    if value is not None and not isinstance(value, (int, float)):
        raise ValueError("Supply a number, boolean or null for each engine value")
    if value is not None and not math.isfinite(value):
        raise ValueError("Supply only finite engine values")
    if error:
        return "error", None, str(error)
    if value is None:
        return "no_answer", None, "the report holds no value"
    return "answered", float(value), None


def _metadata(provenance, engine):
    packages = {}
    for field in ("packages", "package_versions"):
        for name, version in (provenance.get(field) or {}).items():
            if version is None or not re.fullmatch(r"[\w.-]+", name):
                continue
            if re.fullmatch(r"[\w.+-]+", str(version)):
                packages[name] = str(version)
    if engine == "axiom":
        for field in ("rule_files", "axiom_rule_files", "rule_commits"):
            files = provenance.get(field) or []
            for i, item in enumerate(files.values() if isinstance(files, dict) else files):
                commit = item.get("commit") if isinstance(item, dict) else item
                if isinstance(commit, str) and re.fullmatch("[a-fA-F0-9]{7,64}", commit):
                    packages[f"axiom-rule-{i}"] = commit
    made = provenance.get("made_on") or provenance.get("generated_at")
    if made and not re.fullmatch(r"[\dTtZz:.+ -]+", str(made)):
        made = None
    return packages, made


def read_axiom_report(path, *, entity_type=None, period=None):
    """Return (runs, verdicts). Verdicts carry row-aligned tolerances in attrs."""
    report = json.loads(Path(path).read_bytes())
    _require(isinstance(report, dict), "missing report object")
    cases = report.get("cases")
    _require(isinstance(cases, list), "missing cases")
    _require(len(cases) == report.get("case_count"), "case_count differs or is absent")
    _require("dashboard_truncation" not in report, "dashboard_truncation present")
    year = report.get("validation_year")
    if year is None and period is None:
        raise ValueError("Supply period when validation_year is absent")
    if year is not None and period is not None and str(year) != str(period):
        raise ValueError("Use a period equal to validation_year")
    period = str(year if year is not None else period)
    records = defaultdict(list)
    verdicts, limits = [], []
    laws = {}
    count = 0
    for case in cases:
        _require(isinstance(case, dict), "missing case object")
        _require(case.get("case_id") is not None, "missing case_id")
        if "left_engine" in case:
            _require(case.get("right_engine"), "missing right_engine")
        else:
            _require(case.get("concept"), "missing concept")
        cid = str(case["case_id"])
        unit = entity_type or (case.get("metadata") or {}).get("axiom_entity")
        if not unit:
            raise ValueError("Supply entity_type when metadata.axiom_entity is absent")
        unit = re.sub(r"(?<=[a-z])(?=[A-Z])|[\s-]+", "_", unit).lower()
        seen = set()
        for a, b, q, values, match, info in _pairs(case):
            count += 1
            for side, engine in (("left", a), ("right", b)):
                if engine == "axiom" and "left_engine" not in case and engine in seen:
                    continue
                seen.add(engine)
                law = year
                if "left_engine" not in case and engine.startswith("taxsim_"):
                    law = int(engine.split("_")[1])
                laws[engine] = law
                answer = _value(values[engine], case.get(f"{side}_errors"))
                records[engine].append((cid, unit, cid, q, period, "1", *answer, None, None))
            if match is not None:
                verdicts.append((cid, q, a, b, match))
                absolute = info.get("tolerance", report.get("tolerance"))
                relative = info.get("relative_tolerance", report.get("relative_tolerance", 0))
                limits.append((absolute, relative))
        _require(seen, "case has no comparison values")
    summary = report.get("summary") or {}
    _require(count == summary.get("comparison_count", count), "comparison_count differs")
    origin = source(path)
    runs = []
    for i, (engine, rows) in enumerate(records.items()):
        packages, made = _metadata(report.get("provenance") or {}, engine)
        run = Run(
            f"axiom-{origin['sha256'][:16]}-{i}",
            engine,
            "rules_engine",
            report.get("suite") or origin["sha256"],
            law=laws[engine],
            packages=packages,
            made_on=made,
            sources=[origin],
        )
        runs.append((run, answers(pd.DataFrame(rows, columns=COLUMNS))))
    table = pd.DataFrame(verdicts, columns=["case_id", "question", "left", "right", "match"])
    table.attrs["tolerances"] = limits
    return runs, table
