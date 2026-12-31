import re
from pathlib import Path

import yaml

from .answers import ENTITY

SCOPE = ("included", "folded_in", "excluded", "not_modeled", "no_input")


def _text(value):
    return isinstance(value, str) and value.strip()


def check_questions(path):
    data = yaml.safe_load(Path(path).read_text(encoding="utf8"))
    if not isinstance(data, dict) or not data:
        raise ValueError("Supply a YAML mapping from question names to definitions")
    errors = []
    for name, q in data.items():
        if not _text(name) or not isinstance(q, dict):
            errors.append(f"{name}: supply a named question mapping")
            continue
        for key in ("label", "what", "entity_type", "unit"):
            if not _text(q.get(key)):
                errors.append(f"{name}: supply {key}")
        if not re.fullmatch(ENTITY, str(q.get("entity_type", ""))):
            errors.append(f"{name}: use a lowercase entity_type")
        if not re.fullmatch("[A-Z]{3}|yes_no|count|rate", str(q.get("unit", ""))):
            errors.append(f"{name}: use a currency code, yes_no, count or rate for unit")
        if "law" not in q or (q["law"] is not None and not _text(q["law"])):
            errors.append(f"{name}: give a law citation or null")
        terms = set()
        for key in ("includes", "leaves_out"):
            items = q.get(key)
            if not isinstance(items, list) or not all(map(_text, items)):
                errors.append(f"{name}: supply a list of phrases for {key}")
            else:
                terms.update(items)
        if not isinstance(q.get("engines"), dict):
            errors.append(f"{name}: supply an engines mapping")
            continue
        for engine, info in q["engines"].items():
            prefix = f"{name}.{engine}"
            if not _text(engine) or not isinstance(info, dict):
                errors.append(f"{prefix}: supply a named engine mapping")
                continue
            outputs = info.get("source")
            names = outputs if isinstance(outputs, list) else [outputs]
            if not outputs or not all(map(_text, names)):
                errors.append(f"{prefix}: supply source output names")
            if not isinstance(info.get("scope"), dict):
                errors.append(f"{prefix}: supply a scope mapping")
                continue
            for term, choice in info["scope"].items():
                if term not in terms or choice not in SCOPE:
                    errors.append(f"{prefix}: use declared scope terms and {SCOPE} for {term}")
    if errors:
        raise ValueError("\n".join(errors))
    return data


def scope_gaps(questions, question, engine_a, engine_b):
    engines = questions[question]["engines"]
    a, b = (engines.get(e, {}).get("scope", {}) for e in (engine_a, engine_b))
    return {k: (a[k], b[k]) for k in a.keys() & b.keys() if a[k] != b[k]}
