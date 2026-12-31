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
    if not path.exists():
        raise ValueError("Make the store first with create_store")
    data = json.loads(path.read_bytes())
    return data["public"], data["files"]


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


def create_store(path, *, public):
    """Make an empty store. A public one refuses every run that isn't publishable."""
    if not isinstance(public, bool):
        raise TypeError("Set public to True or False")
    root = Path(path)
    if root.exists() and any(root.iterdir()):
        raise ValueError(f"Choose a new or empty folder: {root.name} holds files")
    root.mkdir(parents=True, exist_ok=True)
    (root / "manifest.json").write_bytes(_json({"public": public, "files": {}}))


def write_run(store, run, answers):
    root = Path(store)
    public, manifest = _manifest(root)
    if public and not run.publishable:
        raise ValueError(f"Keep {run.id} in a private store: its run isn't publishable")
    target = root / "runs" / run.id
    target.parent.mkdir(parents=True, exist_ok=True)
    frame = validate(answers).sort_values(KEY)
    with TemporaryDirectory(dir=root) as temp:
        folder = Path(temp) / run.id
        folder.mkdir()
        (folder / "run.json").write_bytes(_json(asdict(run)))
        table = pa.Table.from_pandas(frame, schema=SCHEMA, preserve_index=False)
        pq.write_table(table.replace_schema_metadata(), folder / "answers.parquet")
        entries = {f"runs/{run.id}/{p.name}": _entry(p) for p in folder.iterdir()}
        if target.exists():
            if not manifest.keys() & entries.keys():
                raise ValueError(f"Remove the unfinished folder runs/{run.id} and write it again")
            # Compare what the files say: another library version can write other bytes.
            old, rows = read_run(root, run.id)
            if _json(asdict(old)) != _json(asdict(run)) or not rows.equals(
                frame.reset_index(drop=True)
            ):
                raise ValueError("Choose a new run id for different content")
            return
        if manifest.keys() & entries.keys():
            raise ValueError("Restore missing run directory before writing")
        pending = Path(temp) / "manifest.json"
        pending.write_bytes(_json({"public": public, "files": manifest | entries}))
        folder.rename(target)
        pending.replace(root / "manifest.json")


def list_runs(store):
    return sorted(p.split("/")[1] for p in _manifest(Path(store))[1] if p.endswith("/run.json"))


def read_run(store, run_id):
    check_id(run_id)
    root = Path(store)
    _, manifest = _manifest(root)
    folder = f"runs/{run_id}"
    for file in ("run.json", "answers.parquet"):
        _verify(root, f"{folder}/{file}", manifest)
    run = Run(**json.loads((root / folder / "run.json").read_bytes()))
    if run.id != run_id:
        raise ValueError(f"Rename the folder runs/{run_id}: its record says {run.id}")
    frame = pd.read_parquet(root / folder / "answers.parquet")
    return run, validate(frame)


def check_store(store):
    root = Path(store)
    public, manifest = _manifest(root)
    files = {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}
    if changed := files ^ (set(manifest) | {"manifest.json"}):
        raise ValueError(f"Restore missing or remove unknown files: {sorted(changed)}")
    runs = {name.split("/")[1] for name in manifest if name.startswith("runs/")}
    known = {f"runs/{run_id}/{file}" for run_id in runs for file in ("run.json", "answers.parquet")}
    if extra := manifest.keys() - known:
        raise ValueError(f"Remove files that belong to no run: {sorted(extra)}")
    for run_id in sorted(runs):
        run, _ = read_run(root, run_id)
        if public and not run.publishable:
            raise ValueError(f"Take runs/{run_id} out of this public store: it isn't publishable")
