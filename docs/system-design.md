# Workbook identity and revisions

Sheetline should let someone compare alternative workshop plans without formulas changing what they refer to. The core objects are cell identities and immutable workbook revisions. Visible addresses are a view of those objects.

This document describes the target architecture. The bounded workbook prototype implements the identity and structural-edit contract; compact ranges, workers, shared scenario storage and journal recovery remain future work.

## Identity contract

A cell is identified by a sheet ID, row ID and column ID. Sheet names and A1 addresses are resolved when a formula is entered. Moving an axis changes its display position, not its identity. Inserting an axis creates a new ID. IDs are never recycled after deletion or undo.

A reference to a blank but existing cell is still bound to that identity. Deleting its row or column produces `#REF!`, not zero and not a reference to whichever cell moves into the old address. Undo restores the original identity and its bindings.

Ranges capture their original members in row order. A moved member remains part of the range. An inserted row is excluded. A deleted member makes that range a reference error. The prototype may expand those members; the planned index must preserve this exact membership without a per-cell dependency edge for each range.

After moves, a range may no longer be a visible rectangle. Current formula rendering must show the actual bound members or an explicit error. Reinterpreting the original A1 text against new positions would silently change the calculation and is not permitted.

## Revision contract

Every accepted mutation, including undo and redo, advances a monotonic revision. An invalid command leaves the inputs, identities, results and revision unchanged. Undo restores previous content but does not reuse an old revision number or lower the ID allocation watermark.

The target scheduler calculates against a frozen revision. A result is publishable only if its workbook ID, scenario ID and revision match the requested state, and the job is still valid. Checking the revision alone is insufficient because two forks can have the same revision number.

Cancellation has two effects: stop unnecessary work when possible and always block obsolete publication. Results arriving after cancellation must be discarded even when their calculation completed successfully. Use bounded queues and a maximum worker count; canceling work must not grow an unbounded backlog.

## Shared state and comparison

A future scenario fork holds a root to immutable blocks. It does not copy the entire workbook. Edits replace only the required blocks and update affected dependency entries. A branch can share calculated values only when the formula binding and all of its input versions still match.

A diff compares stable identities, input values, formulas, axis positions and calculated results. It should distinguish a moved row from a replaced row. Deleted members must remain detectable through all branches that still reference them. Storage cleanup cannot free blocks reachable from a live scenario, checkpoint or retained undo state.

Merging independently edited scenarios is outside the first scenario milestone. Start with isolated forks and accurate comparisons before defining merge conflicts.

## Range and calculation checks

Use two independent references: an address-independent logical-ID model for structural edits, and a full serial calculation for the indexed/parallel engine. Generated histories should compare cell identities, formula targets, error values and results after every operation. Equal totals alone can hide a reference that moved to the wrong row.

Test the range index against explicit membership on small cases. Record interval fragmentation after repeated moves. Benchmark graph updates separately from formula evaluation so a fast cache cannot hide a full graph rebuild on each edit.

The scheduler harness controls event order and records a reproducible seed. Compare published states with serial execution, including cancellation, worker failure and edits between computation and publication. Reduce failing histories by removing events while retaining the failure.

## Workload boundaries

The scale fixture will contain one million occupied cells, 100,000 formulas and 20 sheets. Fix the arithmetic subset, number precision and maximum expression length before timing it. Include direct references, chains, cross-sheet references and overlapping ranges. Publish actual range lengths and fan-out rather than presenting the headline cell count alone.

The 2 GiB limit counts the controller and all worker processes. Report peak resident memory, not only Python allocation tracking. Report cold load, full calculation, small edits, structural changes, scenario forks and worst-case affected regions separately. The p95 250 ms target applies only to the declared workload affecting at most 1,000 formulas; it is not a promise for every possible formula or edit.

The browser and engine run locally. Generated workshop quantities provide examples and tests. The design requires no accounts, GPU, external service or private data.
