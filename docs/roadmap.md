# Sheetline's next stages

The goal is an offline workbook engine for trying different versions of a plan. A formula should keep referring to the same data when rows move. A scenario should reuse unchanged work without changing its base. Calculations started before an edit must never publish results for the wrong version.

Stable identities, indexed ranges, revisioned workers and shared scenario storage are parts of that one system. The browser editor will expose it, but the engine is the main work.

The current identity prototype is bounded and recalculates the whole workbook. It copies changed maps and retains prior states for undo. It has no scenario fork API or compact shared block store. These stages describe work still needed for the target system, not measured capabilities.

## 1. Index dependencies by identity

Keep stable sheet, row and column IDs as the source of truth. Replace expanded range members with compact identity segments and a range index. Update only the affected graph entries after an edit instead of copying every map and rebuilding the reverse graph.

Ranges retain the members they captured when entered. A moved member stays in the range; a new row is not silently added. Deleting a member produces a reference error until that identity is restored. After moves, members can be scattered across visible addresses. The index must preserve that meaning and track the cost of fragmented segments.

Compare indexed queries and values with a separate full calculation over generated edits. Include overlapping ranges, blank referenced cells, insertions, moves, deletion, cycles and undo. Keep reference targets in the comparison, not just displayed numbers.

## 2. Calculate against a fixed revision

Run calculations on immutable revisions in a bounded CPU worker pool. Jobs carry the workbook, scenario and revision identities. Each published result must match all three. A new edit cancels obsolete work; cancellation that arrives too late must still prevent publication.

Build a deterministic scheduler test harness that controls edit, dispatch, completion, cancellation and publication order. Check at least 10,000 seeded schedules against serial execution. Save the seed and reduce failures to the smallest edit/job sequence that still fails. Verify worker exits and queue limits as well as late results.

## 3. Fork and compare scenarios

Fork a scenario from an immutable workbook revision. Share unchanged cell blocks, formula bindings and calculated values. Copy changed blocks only. A change should recalculate its affected dependents; unrelated work should remain reusable.

Diff inputs, structure, reference targets and results by stable identity. Moving a row should be reported as a move, not a deletion and unrelated insertion. Forks must not mutate their base or each other. A deliberately slow full-copy implementation will provide the comparison for generated branch histories.

Measure ten branches with one percent of cells changed in each. Record shared and copied blocks, total memory and recalculation counts. Do not claim sharing just because outputs happen to agree.

## 4. Persist revisions and recover work

Add a journal and compact checkpoints for identities, edits and scenario roots. Keep the previous committed revision until its replacement is complete. Recovery must preserve one complete committed state and its reference bindings, without reviving IDs that were removed or reusing them for different cells.

Interrupt writes and compaction at recorded boundaries, restart, and compare the recovered workbook against the committed-state model. Cover truncated records and interrupted checkpoint publication. Define the supported filesystem assumptions before claiming power-loss durability.

## 5. Use the engine from a local editor

Build a browser grid that loads only the visible region. Include formula editing, reference inspection, undo and a scenario comparison view. Pending calculations must show their revision; stale numbers cannot appear as current results.

Exercise complete flows through the UI: edit a quantity, move a referenced row, fork a scenario, edit both branches, cancel calculation, compare results, save and reopen. All data stays fictional and local.

## Target workload

The large-workbook target is one million occupied cells including 100,000 formulas across 20 sheets, within 2 GiB of total resident process memory including workers. The workload must publish its seed, dimensions, formula lengths, range sizes and edit distribution. It will include long chains, independent regions and overlapping ranges rather than only isolated formulas.

For a fixed edit workload affecting at most 1,000 formulas, aim for p95 calculation publication below 250 ms on four CPU cores. Time structural edits, fragmented ranges and edits affecting the whole workbook separately. A late worker result must be rejected regardless of timing. The memory and latency targets are unmeasured.

Use [the system contract](system-design.md) to keep the stage boundaries and test expectations consistent. Complete and test each stage before extending it; this roadmap is larger than one implementation session.
