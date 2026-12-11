# Where this is going

Sheetline is meant to become an offline workbook editor for connected tables and calculations. The engine needs to stay correct when a user changes data, moves a row or undoes a change while a large calculation is still running.

The first version covers one sheet, formula dependencies and file persistence. It does not yet have a browser editor or a workbook model.

## Workbook references

Add named sheets and a reference representation that distinguishes a cell's identity from its displayed address. Define what insert, delete, move and undo do to formulas before adding those operations. Deleted references should produce a visible error rather than silently point at different data.

Check edit histories against an independent full calculation. Include formulas that cross sheets, overlapping moves, deleted references and undo after several later edits. Saved and reopened workbooks must give the same values and reference targets.

## Large ranges

The first range implementation expands every cell into the dependency graph. Replace that with an index that can find formulas affected by an edited cell without storing every range member. Keep the simple implementation as a reference for smaller cases.

The target is one million occupied cells, including 100,000 formulas, within 2 GiB of process memory. Use fixed generated workloads with disclosed formula lengths and range sizes. Measure load time, full calculation, local edits and edits that affect most of the workbook separately. These are targets, not measured capabilities of the starter.

## Work across revisions

Add revisioned calculation jobs and undo history. A result from an old revision must never appear as the value for a newer edit. File publication should preserve a complete prior revision until the new revision is ready. Interrupt and restart saves at each publication stage and compare reopened contents with a separate expected revision.

## Browser editor

Build a local browser view with a grid, formula input, errors and a way to inspect which cells feed a result. Large ranges should be viewed without building a browser element for every cell. Make pending calculations visible and keep edits usable while they run.

Use generated workshop data for examples. The project should not need accounts, external services, a GPU or existing spreadsheet software to calculate results.
