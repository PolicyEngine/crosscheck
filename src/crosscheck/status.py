"""Cell status: whether runs of another lineage reproduce one run's answer in one cell.

A status is computed on read and never stored. It says only what other runs did, and what a
person has ruled in the ledger:

- `contested`: a run that may contest the subject disagrees, or a closed ledger entry names
  the subject run as erring in the cell;
- `reproduced`: a run that may support the subject agrees, and the cell is not contested;
- `resting_on_one_model`: neither.

Lineage decides which runs may count, and it is stricter with support than with dissent:

- A run may support the subject only when no chain of links joins the two. A chain may pass
  through any run of the table.
- A run may contest the subject unless one engine computed both answers. Nothing else that
  two runs share hides a disagreement: a shared file, map, input or gate can explain why two
  engines agree, but not by itself why they differ. A third run that is tied to both hides
  one only when both derive their answers from it.

AI answers only flag disagreements. Only a person can close a ledger entry. Open entries
never change status.

A closed entry names a run as erring in a cell when the run is in the entry's `who_errs` and
one of the entry's cells has the cell's key and names that run, or names no run. A run named
that way is set aside whether it agrees with the subject or not: the answer of a run a
person ruled wrong in the cell neither supports nor contests it.
"""

from __future__ import annotations

import bisect
from collections.abc import Iterable
from dataclasses import dataclass

from crosscheck.lineage import lineage_tokens
from crosscheck.records import (
    AI_MODEL_KINDS,
    CellStatus,
    EngineRole,
    EntryStatus,
    ToleranceProfile,
    Value,
    ValueStatus,
    key_of,
)
from crosscheck.table import Table
from crosscheck.tolerance import agree

__all__ = ["CellReport", "cell_status"]


@dataclass(frozen=True)
class CellReport:
    """What other runs, and the ledger, say about one run's answer in one cell.

    - `status`: the cell's status, or None when the subject run has no answered value there
      (then every list is empty: there is no answer to agree or disagree with);
    - `subject`: the subject run;
    - `agreeing`: runs that support the subject: they agree, lineage lets them count, and they
      are not AI models or in `set_aside`;
    - `disagreeing`: runs that contest the subject: they disagree, lineage lets them count,
      and they are not AI models or in `set_aside`;
    - `same_lineage`: runs that answered and that lineage keeps from counting, and AI-model
      runs that are linked to the subject;
    - `flagged_by`: AI-model runs that answered and disagree (a flag for review, never
      support or contest);
    - `set_aside`: runs that lineage lets count, not AI models, that a closed ledger entry
      names as erring in the cell, whether they agree with the subject or not;
    - `open_entries`: ids of the open ledger entries that cover the cell;
    - `closed_entries`: ids of the closed ledger entries that cover the cell;
    - `same_lineage_disagreeing`: the runs in `same_lineage`, not AI models, that disagree:
      each is a disagreement that lineage left out of the status.

    Each list is sorted.
    """

    status: CellStatus | None
    subject: str
    agreeing: tuple[str, ...]
    disagreeing: tuple[str, ...]
    same_lineage: tuple[str, ...]
    flagged_by: tuple[str, ...]
    set_aside: tuple[str, ...]
    open_entries: tuple[str, ...]
    closed_entries: tuple[str, ...]
    same_lineage_disagreeing: tuple[str, ...] = ()


def _value_at(table: Table, run_id: str, cell: tuple[str, str, str, str, str]) -> Value | None:
    """Return the run's value for the cell, or None; the run's values are sorted by key."""
    values = table.values_for_run(run_id)
    target = (*cell, run_id)
    i = bisect.bisect_left(values, target, key=key_of)
    if i < len(values) and key_of(values[i]) == target:
        return values[i]
    return None


def _answered(value: Value | None) -> bool:
    return value is not None and value.status is ValueStatus.answered


def _covering_entries(
    table: Table, cell: tuple[str, str, str, str, str]
) -> tuple[tuple[str, ...], tuple[str, ...], frozenset[str]]:
    """Return the ids of the open and of the closed entries that cover the cell, and the runs
    the closed ones name as erring in it.

    An entry covers the cell when one of its cells has the cell's (case set, case id, policy
    world, quantity, entity), whatever run that ledger cell names. A closed entry names a run
    as erring in the cell when the run is in `who_errs` and one of those covering ledger
    cells names that run, or names no run.
    """
    opened: list[str] = []
    closed: list[str] = []
    erring: set[str] = set()
    for entry in table.ledger:
        covering = [c for c in entry.cells if key_of(c)[:5] == cell]
        if not covering:
            continue
        if entry.status is EntryStatus.closed:
            closed.append(entry.id)
            if any(c.run is None for c in covering):
                erring.update(entry.who_errs)
            else:
                erring.update(c.run for c in covering if c.run in entry.who_errs)
        else:
            opened.append(entry.id)
    return tuple(opened), tuple(closed), frozenset(erring)


def _computed_by(table: Table, run_id: str) -> frozenset[str]:
    """Return the engines that computed a run's answers: its model's engine, the engines that
    host it, and those of each run it derives from. A tool or a gate is not one of them."""
    engines: set[str] = set()
    current: str | None = run_id
    while current is not None:
        run = table.run(current)
        engines.add(table.model(run.model).engine)
        engines.update(link.engine for link in run.engines if link.role is EngineRole.host)
        current = run.derives_from
    return frozenset(engines)


def _depends_on(
    table: Table, run_id: str, case: tuple[str, str, str], quantity: str
) -> frozenset[str]:
    """Return the lineage tokens of a run and of every run it rests on, however far back.

    A run rests on the run it derives from and on each run it borrowed an input from for
    this case and quantity. A lender's own loans count whatever quantities they name: the
    table does not say which of them lie behind the input it lent.
    """
    tokens: set[str] = set()
    seen: set[tuple[str, str | None]] = set()
    pending: list[tuple[str, str | None]] = [(run_id, quantity)]
    while pending:
        step = pending.pop()
        if step in seen:
            continue
        seen.add(step)
        current, scope = step
        tokens |= lineage_tokens(table, current, case=case, quantity=scope)
        parent = table.run(current).derives_from
        if parent is not None:
            pending.append((parent, scope))
        binding = table.binding(*case, current)
        for loan in () if binding is None else binding.inputs_from_runs:
            if loan.bears_on_answer is False:
                continue
            if scope is None or not loan.quantities or scope in loan.quantities:
                pending.append((loan.run, None))
    return frozenset(tokens)


def _linked_runs(
    table: Table, subject_run: str, case: tuple[str, str, str], quantity: str
) -> frozenset[str]:
    """Return every run of the table that a chain of shared dependencies links to the subject.

    The chain may pass through any run, whether it answered the cell or not.
    """
    waiting = {r.id: _depends_on(table, r.id, case, quantity) for r in table.runs}
    reached = set(waiting[subject_run])
    linked: set[str] = set()
    while found := [r for r, tokens in waiting.items() if not reached.isdisjoint(tokens)]:
        linked.update(found)
        for run_id in found:
            reached |= waiting.pop(run_id)
    return frozenset(linked)


def cell_status(
    table: Table,
    subject_run: str,
    cell: tuple[str, str, str, str, str],
    profile: ToleranceProfile | str,
    *,
    runs: Iterable[str] | None = None,
) -> CellReport:
    """Return the status of the subject run's answer in a cell, with the runs behind it.

    `cell` is (case set, case id, policy world, quantity, entity); only values in that
    policy world count. The candidate runs are `runs` when given; when `runs` is None they
    are the runs that hold an answered value in the cell. The subject is never its own
    candidate. `runs` selects evidence and changes no link.

    An agreement counts only when no chain of links joins the two runs. Links are engines,
    convention files, input maps, derivations and borrowed inputs, read for this case and
    quantity. A disagreement counts unless one engine computed both answers, as the model's
    own engine, as its host, or in a run that it derives from.

    Each candidate that answered lands in at most one of `agreeing`, `disagreeing`,
    `set_aside` and `same_lineage`, and an AI-model candidate that disagrees also lands in
    `flagged_by`:

    - an agreeing run that is linked to the subject goes to `same_lineage`, and so does a
      disagreeing one computed by the subject's own engine, which `same_lineage_disagreeing`
      names too;
    - an AI-model run that is linked to the subject goes to `same_lineage`, whatever it
      answered, and any other lands in none of the four;
    - any other run goes to `set_aside` when a closed ledger entry names it as erring in
      the cell, whether it agrees or not; otherwise to `agreeing` when it agrees and to
      `disagreeing` when it does not.

    The status is `contested` when a closed ledger entry names the subject run as erring in
    the cell, whatever the other runs say; otherwise `contested` when `disagreeing` is not
    empty, else `reproduced` when `agreeing` is not empty, else `resting_on_one_model`.

    An entry covers the cell when one of its cells has the cell's (case set, case id,
    policy world, quantity, entity). A closed entry names a run as erring in the cell when
    the run is in its `who_errs` and one of those covering ledger cells names that run, or
    names no run. Only a closed entry changes a status. A closed entry needs a person to
    close it (the records enforce it), so an entry an AI author opened changes no status
    until a person closes it. Open entries are only listed.

    `profile` is a profile or the id of one in the table. The function stores nothing.
    """
    if isinstance(profile, str):
        profile = table.tolerance_profile(profile)
    if isinstance(runs, str):
        raise TypeError("cell_status: runs must be an iterable of run ids, not one string")
    cell = tuple(cell)
    if len(cell) != 5:
        raise ValueError(
            "cell_status: cell must be (case_set, case_id, policy_world, quantity, entity)"
        )
    table.run(subject_run)
    subject_value = _value_at(table, subject_run, cell)
    if not _answered(subject_value):
        return CellReport(None, subject_run, (), (), (), (), (), (), ())

    if runs is None:
        pool = {r.id for r in table.runs if _answered(_value_at(table, r.id, cell))}
    else:
        pool = set(runs)
    candidates = sorted(pool - {subject_run})
    for run_id in candidates:
        table.run(run_id)  # an unknown run raises KeyError
    case, quantity_id = cell[:3], cell[3]
    quantity = table.quantity(quantity_id)

    linked = _linked_runs(table, subject_run, case, quantity_id)
    subject_engines = _computed_by(table, subject_run)
    open_entries, closed_entries, erring = _covering_entries(table, cell)

    agreeing, disagreeing, same, dropped, flagged, set_aside = [], [], [], [], [], []
    for run_id in candidates:
        value = _value_at(table, run_id, cell)
        if not _answered(value):
            continue
        agrees = agree(profile, quantity, subject_value, value)
        is_ai = table.model(table.run(run_id).model).kind in AI_MODEL_KINDS
        if is_ai and not agrees:
            flagged.append(run_id)
        if is_ai:
            if run_id in linked:
                same.append(run_id)
        elif agrees and run_id in linked:
            same.append(run_id)
        elif not agrees and not subject_engines.isdisjoint(_computed_by(table, run_id)):
            same.append(run_id)
            dropped.append(run_id)
        elif run_id in erring:
            set_aside.append(run_id)
        elif agrees:
            agreeing.append(run_id)
        else:
            disagreeing.append(run_id)

    if subject_run in erring or disagreeing:
        status = CellStatus.contested
    elif agreeing:
        status = CellStatus.reproduced
    else:
        status = CellStatus.resting_on_one_model
    return CellReport(
        status=status,
        subject=subject_run,
        agreeing=tuple(agreeing),
        disagreeing=tuple(disagreeing),
        same_lineage=tuple(same),
        flagged_by=tuple(flagged),
        set_aside=tuple(set_aside),
        open_entries=open_entries,
        closed_entries=closed_entries,
        same_lineage_disagreeing=tuple(dropped),
    )
