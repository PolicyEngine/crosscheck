import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath

# Folders, drives and hosts that place a path on somebody's machine, wherever they stand.
LOCAL = re.compile(
    r"[\\/](?:Users|home|root|private|var|tmp|Volumes|mnt|opt)[\\/]|(?<![A-Za-z])[A-Za-z]:[\\/](?!/)"
    r"|\\\\\w|~(?:[A-Za-z][\w.-]*)?[\\/]|file:/",
    re.IGNORECASE,
)
ROLES = ("answers", "households", "engine", "input_map", "questions", "other")


def check_id(name):
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,119}", name):
        raise ValueError("Use a lowercase run id starting with a letter or digit, up to 120 chars")
    if name.endswith(".") or re.match(r"(con|prn|aux|nul|com\d|lpt\d)(\.|$)", name):
        raise ValueError("Choose a portable run id without a trailing dot or reserved device name")


def without_paths(text):
    """The text, cut off where a path on somebody's machine begins."""
    local = LOCAL.search(text)
    return text[: local.start()] + "[path removed]" if local else text


def _texts(value):
    if isinstance(value, dict):
        value = [*value.keys(), *value.values()]
    if isinstance(value, (list, tuple)):
        return [text for item in value for text in _texts(item)]
    return [value] if isinstance(value, str) else []


def source(path, role="answers"):
    path = Path(path)
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    return {"name": path.name, "role": role, "bytes": path.stat().st_size, "sha256": digest}


@dataclass(frozen=True)
class Run:
    id: str
    engine: str
    kind: str
    case_set: str
    publishable: bool
    release: str | None = None
    build_date: str | None = None
    packages: dict = field(default_factory=dict)
    law: str | None = None
    view: str | None = None
    settings: dict = field(default_factory=dict)
    input_map: str | None = None
    sources: list = field(default_factory=list)
    rows: str = "all"
    rows_note: str | None = None
    made_on: str | None = None
    note: str | None = None
    format: str = "crosscheck.run.v1"

    def __post_init__(self):
        check_id(self.id)
        if self.format != "crosscheck.run.v1":
            raise ValueError("Use format crosscheck.run.v1")
        if self.kind not in ("rules_engine", "published", "ai_model", "ruling"):
            raise ValueError("Set kind to rules_engine, published, ai_model or ruling")
        texts = (
            "release",
            "build_date",
            "law",
            "view",
            "input_map",
            "rows_note",
            "made_on",
            "note",
        )
        for name in texts:
            if getattr(self, name) is not None and not isinstance(getattr(self, name), str):
                raise TypeError(f"Give {name} as text, such as '2041', or as null")
        if not self.engine or not self.case_set or "" in vars(self).values():
            raise ValueError("Supply engine and case_set and use null for unknown fields")
        if not isinstance(self.publishable, bool):
            raise TypeError("Set publishable to True or False: may these households be public?")
        if not isinstance(self.packages, dict) or not all(
            isinstance(s, str) and s.strip() for pair in self.packages.items() for s in pair
        ):
            raise ValueError("Map package names to nonempty version strings")
        if not isinstance(self.settings, dict) or not all(
            isinstance(k, str) for k in self.settings
        ):
            raise ValueError("Map setting names to JSON values")
        if self.rows not in ("all", "partial") or (self.rows == "all") != (self.rows_note is None):
            raise ValueError("Use null rows_note for all or explain partial rows in rows_note")
        if self.rows == "partial" and not self.rows_note.strip():
            raise ValueError("Explain partial coverage in rows_note")
        # Keep what a stored copy would hold, so that a run equals itself after a round trip.
        settings = json.loads(json.dumps(self.settings, allow_nan=False))
        object.__setattr__(self, "settings", settings)
        for item in self.sources:
            if set(item) != {"name", "role", "sha256", "bytes"}:
                raise ValueError("Give each source exactly name, role, sha256 and bytes")
            name = PureWindowsPath(item["name"])
            unsafe = ":" in item["name"] or any(p[0] == "~" or p == ".." for p in name.parts)
            if name.anchor or not name.parts or unsafe:
                raise ValueError("Use a relative source name without a drive, ~ or ..")
            if item["role"] not in ROLES:
                raise ValueError("Choose a documented source role such as answers")
            size, digest = item["bytes"], item["sha256"]
            if not re.fullmatch("[a-f0-9]{64}", digest) or not isinstance(size, int) or size < 0:
                raise ValueError("Supply the source SHA256 and byte count")
        if local := [text for text in _texts(list(vars(self).values())) if LOCAL.search(text)]:
            raise ValueError(f"Take local paths out of the run record: {local}")
