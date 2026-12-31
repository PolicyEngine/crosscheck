import json
from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from .answers import COLUMNS, KEY
from .answers import answers as validate
from .run import Run, check_id, source

SCHEMA = pa.schema(
    [
        pa.field(
            c, pa.float64() if c == "value" else pa.string(), nullable=c not in KEY + ["status"]
        )
        for c in COLUMNS
    ]
)


def _json(data):
    return json.dumps(data, sort_keys=True, indent=2, allow_nan=False).encode()


def _manifest(root):
    path = root / "manifest.json"
    return json.loads(path.read_bytes()) if path.exists() else {}


def _entry(path):
    info = source(path)
    entry = {"sha256": info["sha256"], "bytes": info["bytes"]}
    if path.suffix == ".parquet":
        entry["rows"] = pq.read_metadata(path).num_rows
    return entry


def _verify(root, name, manifest):
    try:
        if name in manifest and _entry(root / name) == manifest[name]:
            return
    except (OSError, ValueError):
        pass
    raise ValueError(f"Restore {name}: missing or changed against manifest")


def write_run(store, run, answers):
    root = Path(store)
    target = root / "runs" / run.id
    target.parent.mkdir(parents=True, exist_ok=True)
    frame = validate(answers).sort_values(KEY)
    manifest = _manifest(root)
    with TemporaryDirectory(dir=root) as temp:
        folder = Path(temp) / run.id
        folder.mkdir()
        (folder / "run.json").write_bytes(_json(asdict(run)))
        table = pa.Table.from_pandas(frame, schema=SCHEMA, preserve_index=False)
        pq.write_table(table.replace_schema_metadata(), folder / "answers.parquet")
        entries = {f"runs/{run.id}/{p.name}": _entry(p) for p in folder.iterdir()}
        if target.exists():
            for name, entry in entries.items():
                if manifest.get(name) != entry:
                    raise ValueError("Choose a new run id for different content")
                _verify(root, name, manifest)
            return
        if manifest.keys() & entries.keys():
            raise ValueError("Restore missing run directory before writing")
        pending = Path(temp) / "manifest.json"
        pending.write_bytes(_json(manifest | entries))
        folder.rename(target)
        pending.replace(root / "manifest.json")


def list_runs(store):
    return sorted(p.split("/")[1] for p in _manifest(Path(store)) if p.endswith("/run.json"))


def read_run(store, run_id):
    check_id(run_id)
    root = Path(store)
    manifest = _manifest(root)
    folder = f"runs/{run_id}"
    for file in ("run.json", "answers.parquet"):
        _verify(root, f"{folder}/{file}", manifest)
    run = Run(**json.loads((root / folder / "run.json").read_bytes()))
    frame = pd.read_parquet(root / folder / "answers.parquet")
    return run, validate(frame)


def check_store(store):
    root = Path(store)
    manifest = _manifest(root)
    files = {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}
    if changed := files ^ (set(manifest) | {"manifest.json"}):
        raise ValueError(f"Restore missing or remove unknown files: {sorted(changed)}")
    for name in manifest:
        _verify(root, name, manifest)
