import json
import math
import re
from collections import defaultdict
from pathlib import Path

import pandas as pd

from ..answers import COLUMNS, answers, valid_period
from ..run import Run, source, without_paths

# The only fields of a report's provenance that enter a run record.
AXIOM = ("axiom_rules_engine", "axiom_rules_engine_version", "axiom_rules_engine_sha")
OTHERS = (
    "policyengine",
    "policyengine_us",
    "policyengine_uk",
    "policyengine_core",
    "policyengine_package",
    "euromod_release",
)
RELEASE = ("policyengine_us", "policyengine_uk", "euromod_release")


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
            verdict = case.get(f"axiom_vs_{name}") or (case if len(names) == 2 else {})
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


def _text(errors):
    """An engine's own words, without a path on somebody's machine."""
    parts = errors if isinstance(errors, list) else [errors]
    return without_paths("; ".join(str(part) for part in parts))


def _undetermined(entry, side):
    """Why one side of an entry has no value, where the report says so."""
    record = entry.get("undetermined")
    while isinstance(record, dict):
        if record.get("side") == side:
            return _text(list((record.get("outputs") or {}).values())) or None
        record = record.get("other_side")
    return None


def _value(value, error, why):
    if value is not None and not isinstance(value, (int, float)):
        raise ValueError("Supply a number, boolean or null for each engine value")
    if value is not None and not math.isfinite(value):
        raise ValueError("Supply only finite engine values")
    if error:
        return "error", None, _text(error)
    if value is None:
        return "no_answer", None, why or "the report holds no value"
    return "answered", float(value), None


def _stated(fields, names):
    """The named fields that hold a plain version, commit or package pin."""
    found = {name: str(fields[name]) for name in names if fields.get(name) is not None}
    return {name: text for name, text in found.items() if re.fullmatch(r"[\w.+=-]+", text)}


def _dict(value):
    return value if isinstance(value, dict) else {}


def _metadata(report, engine):
    """What the report says about one engine."""
    provenance = _dict(report.get("provenance"))
    versions = _dict(_dict(report.get("engines")).get("versions"))
    if engine == "axiom":
        packages = _stated(versions, AXIOM) | _stated(_dict(provenance.get("engine")), AXIOM)
        for item in provenance.get("rulespecs") or []:
            name = str(item.get("repo")).split("/")[-1]
            commit = _stated(item, ["sha"]).get("sha")
            if commit and re.fullmatch(r"rulespec-[a-z-]+", name):
                packages[name] = commit
        release = packages.get("axiom_rules_engine_version", packages.get("axiom_rules_engine"))
    else:
        oracle = _dict(provenance.get("oracle"))
        stated = _stated(versions, OTHERS) | _stated(provenance, OTHERS)
        if oracle.get("name") == engine:
            stated |= _stated(oracle, OTHERS)
        packages = {name: text for name, text in stated.items() if name.startswith(engine)}
        releases = [packages[name] for name in RELEASE if name in packages]
        release = releases[0] if len(releases) == 1 else None
    made = str(provenance.get("generated_at") or provenance.get("generated"))
    made = made if re.fullmatch(r"\d{4}-\d\d-\d\d([T ][\d:.]+(Z|[+-][\d:]+)?)?", made) else None
    return {"release": release, "packages": packages, "made_on": made}


def _tolerance(report, question, entry):
    """The absolute and relative tolerance: stated by the entry, its concept or the whole report."""
    whole = report.get("tolerance")
    if not isinstance(whole, dict):
        whole = {"absolute": whole}
    whole = {
        "tolerance": whole.get("absolute"),
        "relative_tolerance": whole.get("relative", report.get("relative_tolerance")),
    }
    concepts = [c for c in map(_dict, report.get("concepts") or []) if c.get("id") == question]
    for place in (entry, *concepts, whole):
        if place.get("tolerance") is not None:
            return place["tolerance"], place.get("relative_tolerance") or 0
    return None, 0


def _case_period(case, period):
    """The period of a case's answers. One label can't cover answers for several years."""
    for field in ("validation_year", "tax_year", "fiscal_year"):
        if case.get(field) is not None and str(case[field])[:4] != period[:4]:
            raise ValueError(f"Split the report by year: a case states another {field}")
    if case.get("period") is None:
        return period
    own = str(case["period"])
    exact = {text for text in (own, period) if len(text) > 4}
    if not valid_period(own) or own[:4] != period[:4] or len(exact) > 1:
        raise ValueError(f"Split the report by period: a case states another period, {own}")
    return exact.pop() if exact else period


def _check_whole(report, cases, count):
    """Refuse a report that can't show it holds every answer."""
    summary = _dict(report.get("summary"))
    stated = summary.get("comparison_count")
    parts = summary.get("match_count"), summary.get("mismatch_count")
    if stated is None and None not in parts:
        stated = sum(parts)
    shortened = any("left_engine" in case and "matches" not in case for case in cases)
    _require(stated is not None or not shortened, "no matches and no comparison_count to check")
    _require(stated is None or stated == count, "comparison_count differs")


def read_axiom_report(path, *, case_set, publishable, entity_type=None, period=None):
    """Return the runs, and a table of the verdicts and tolerances that the report states.

    Name the households in case_set: a suite keeps its name when its households change.
    """
    report = json.loads(Path(path).read_bytes())
    _require(isinstance(report, dict), "missing report object")
    cases = report.get("cases")
    _require(isinstance(cases, list) and cases, "missing cases")
    _require(len(cases) == report.get("case_count"), "case_count differs or is absent")
    _require(not report.get("dashboard_truncation"), "dashboard_truncation says it was shortened")
    year = report.get("validation_year")
    if year is None and period is None:
        raise ValueError("Supply period when validation_year is absent")
    if year is not None and period is not None and str(year) != str(period):
        raise ValueError("Use a period equal to validation_year")
    period = str(year if year is not None else period)
    records = defaultdict(list)
    verdicts = []
    laws = {}
    count = 0
    for case in cases:
        _require(isinstance(case, dict), "missing case object")
        _require(case.get("case_id") is not None, "missing case_id")
        if "left_engine" in case:
            _require(case.get("right_engine"), "missing right_engine")
        else:
            _require(case.get("concept"), "missing concept")
        when = _case_period(case, period)
        cid = str(case["case_id"])
        unit = entity_type or (case.get("metadata") or {}).get("axiom_entity")
        if not unit:
            raise ValueError("Supply entity_type when metadata.axiom_entity is absent")
        unit = re.sub(r"(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])|[\s-]+", "_", unit).lower()
        seen = set()
        for a, b, q, values, match, info in _pairs(case):
            count += 1
            for side, engine in (("left", a), ("right", b)):
                if engine == "axiom" and "left_engine" not in case and engine in seen:
                    continue
                seen.add(engine)
                law = None if year is None else str(year)
                if "left_engine" not in case and engine.startswith("taxsim_"):
                    law = engine.split("_")[1]
                laws[engine] = law
                why = _undetermined(info, side)
                answer = _value(values[engine], case.get(f"{side}_errors"), why)
                records[engine].append((cid, unit, cid, q, when, "1", *answer, None, None))
            if match is not None:
                verdicts.append((cid, q, when, a, b, match, *_tolerance(report, q, info)))
        _require(seen, "case has no comparison values")
    _check_whole(report, cases, count)
    engines = report.get("engines")
    if isinstance(engines, list):
        engines = dict.fromkeys(map(str, engines))
    if isinstance(engines, dict) and "left" not in engines:
        read = {re.sub(r"_\d{4}$", "", engine) for engine in records}
        extra = {re.sub(r"_\d{4}$", "", engine) for engine in engines} - read - {"versions"}
        _require(not extra, f"no readable answers of {sorted(extra)}")
    origin = source(path)
    runs = []
    for i, (engine, rows) in enumerate(records.items()):
        run = Run(
            f"axiom-{origin['sha256'][:16]}-{i}",
            engine,
            "rules_engine",
            case_set,
            publishable,
            law=laws[engine],
            sources=[origin],
            **_metadata(report, engine),
        )
        runs.append((run, answers(pd.DataFrame(rows, columns=COLUMNS))))
    columns = ["case_id", "question", "period", "left", "right", "match", "tolerance", "relative"]
    return runs, pd.DataFrame(verdicts, columns=columns)
