# Task graph · canvas and execution

The Graph tab keeps its canvas design. **0.4.0-preview.42** adds graph cards: a node can contain another complete graph, with its own layout, dependencies, setup and task definitions. Whole, selected and inner-graph runs use the independent `engine.py` through Run stream source tasks.

## Canvas and task cards

Open **Graph** (Alt, G). The canvas fills the window beside the left navigation. Floating controls leave the workspace visible; a details drawer opens only when you edit a task or graph settings. The layout follows the canvas-first approach of Control Tree while retaining PySAS's blue accent and existing app shell.

- **＋ Task** creates a node and opens its definition. Give it a name, then add one or more source cards. A task is an ordered mini-stream, not a separate node for every source selection.
- A source card can link a **SAS file**, **Write code** directly, or select ordered **EGP programs** by process flow. On Windows, Browse links the file you select. You can also enter a local SAS path. Whole files, inclusive line ranges and multiple named sections use the same choices and marker syntax as Run stream.
- File/EGP reads and inline section analysis show local loading indicators. Other task definitions stay editable while work completes, including after you select a different node. Defined/incomplete indicators identify missing inputs. Incomplete drafts can still be saved.
- Drag a node to position it. Click another task while the drawer is open to switch its definition. **Edit task** or Enter opens the drawer; Close returns to the canvas. Duplicate retains source choices with fresh IDs; Delete also removes that task's arrows. Undo can restore deleted cards.
- Use **＋ Shared setup** for special cards in the strip above the task area. Their sources are prepended before **every task**, in strip order, inside that task's submission. They are definitions, not independent jobs, and never have dependency arrows. Drag them to reorder or use Move earlier/later in their drawer. The strip can collapse when you need more room.

Within a task or shared setup card, **Add file or code** stays below the last source. Use the grips or up/down buttons to order files and selected EGP programs. Link the original SAS file for an externally linked EGP program.

A **SAS file** source can link to any absolute `.sas` path that Workbench can read. The original path appears on the canvas card and in its editor. **Edit task**, **Open JSON**, **File → Refresh sources**, and Run reread the saved file and check named sections against its current contents. Use **Change…** or **Link original file** to connect an older uploaded copy to its original. A missing file reports its path, and a removed section reports its name.

## Graphs inside graph cards

Choose **＋ Graph**, give the card a name, then **Open inner graph**. Double-click a graph card or select it and press Enter to open it directly. The inner canvas has the same task, graph, setup, link, alignment and menu controls. **Back**, **Alt + Backspace**, or the breadcrumb buttons return to a parent level. Each level keeps its own card positions and viewport. The canvas shows a loading indicator while opening an inner graph, opening a saved graph, restoring JSON or loading a graph copy. Undo/Redo covers the whole document, including edits made inside nested graphs.

A graph card’s Edit drawer offers **Replace from graph JSON…**. Edits stay within that copy, and Undo restores the previous contents. Use **File → Save this level as JSON…** to save an independent graph with the effective connection and that level’s setup. **Save full graph JSON…** includes all levels.

An arrow **A → Graph card → Z** means: A must succeed, then the inner graph may start, and Z waits until **every inner card succeeds**. Inner failures/cancellations block their dependents, fail the containing graph and block its outer dependents; independent branches may finish. Graph cards orchestrate tasks and do not submit their own SAS source or hold a SAS worker slot.

- Inner Graph settings default to **Use parent connection** and **Use parent shared WORK**. Uncheck either to use that level's own connection or WORK checkbox choice. Shared WORK paths/librefs still refresh from current app settings when a run starts.
- Ancestor shared setup always runs first, from outermost to innermost, followed by this level's setup and the leaf task's source. Setup is source prepended to each submission, never a separate scheduled job.
- All inner SAS submissions in one launch share the outer maximum parallel runs (default 10). Each inner graph can impose a lower limit for its subtree. A waiting container does not consume a SAS session or multiply worker pools.
- **Run graph** inside an inner canvas runs that level with ancestor setup/settings. **Run selected** at any level runs the selected cards, including each selected graph's contents. Prerequisites outside that explicit scope are omitted and listed in the parent log. Preparing, queued and running source tasks reserve their own paths across graph levels. A finished branch can run again while an independent branch continues, including within the same inner graph.
- Each graph has an inspector listing its immediate children. Open those child inspectors to continue down the hierarchy. Source tasks keep their own logs/results; graph folders consolidate descendant logs once, retaining elapsed time and status. Finished inner logs are available while other outer branches are still running. **Stop graph** on a running graph card stops that subtree; outer Stop stops the whole launch.

Use nesting up to 8 levels deep, with 1,000 total cards and 1,000 source programs across the document. IDs are unique within a graph level; copied graphs may reuse local IDs. Runtime identities and folders distinguish those paths.

## Dependencies

An arrow **A → B** means B depends on A. Each task may have several prerequisites or dependents, so the plan supports a dependency graph rather than only a strict tree.

Create an arrow in any of these ways:

1. Drag A's right-hand connection port onto B.
2. Click A's right-hand port, then click B or its left-hand input.
3. Select A, choose **Link →**, then choose B.
4. Open B's drawer and add A under **Wait for task**.

Circular dependencies, duplicate links, self-links and links to shared setup are rejected. Click an arrow to remove it in the dependency drawer, or remove a prerequisite from a task's list. **Check graph** checks the structure and reports cards that still need source definitions. It never starts SAS.

## View and keyboard

- Drag empty canvas to pan; normal wheel movement also pans. Ctrl + wheel zooms around the pointer. **View** contains Zoom in, Zoom out and reset to 100%. **Home → Arrange → Fit all tasks** brings the graph into view.
- **Home → Arrange → Align → Auto** places prerequisites in earlier columns. Auto reserves room for spanning links and moves intermediate cards away from their curves, including A→B→C plus A→C. It makes a bounded best effort on dense graphs. Links keep the original Bézier curves; manually placing a card over a link is allowed and does not reroute it.
- Click a card to select it. Arrow keys move keyboard focus between cards, and Space adds or removes the focused card from the selection. Enter opens the focused graph or task editor. Shift/Ctrl-click also selects multiple cards, and Ctrl + A selects all cards on the canvas. Ctrl + arrows moves selected cards, or the focused card when the selection is empty. Alt + arrows pans the view. Add Shift for larger moves. Delete removes selected cards or the selected dependency.
- Escape or a click on empty canvas clears card and dependency selection, cancels linking, and closes the drawer and menus. Dragging the background pans without clearing the selection.
- Right-click a task or press Shift + F10 / the Context Menu key for selection actions. Right-clicking an already selected card retains the whole selection; right-clicking another selects that card alone. Arrow keys navigate menu items. Escape closes the selection menu and clears the selection.
- Select one or more cards and press **Ctrl+C** (or choose **Copy selected** in the right-click menu). Open the destination graph level or another PySAS window and press **Ctrl+V**. You can also right-click the destination canvas and choose **Paste cards** to place the cards there.
- A pasted group keeps its layout and the links between cards copied together. Graph cards include their inner graphs. Paste creates independent cards and can be undone in one step. Inline code travels with the card. File and EGP sources remain linked by path, so relink any source the destination workspace cannot access.
- To link with the keyboard: select the prerequisite, activate Link, return to the canvas, use arrows to choose the dependent task, then Enter.
- Press/release **Alt**, then **H → G → A** for Home → Arrange → Align. Follow with **A** for Auto, L/C/R for left/center/right, T/M/B for top/middle/bottom, H/V for horizontal/vertical distribution or S to select all. **Alt → H → G → F** fits; **Alt → W** opens View (I zooms in, O out, R resets). Escape goes back one menu level.
- **Home** also contains Undo/Redo: Alt → H → U/R. Ctrl + S saves; Ctrl + Z / Ctrl + Shift + Z undo/redo graph edits outside text fields. Native text editing keeps its own undo. Alt → F opens File and shows shortcuts for its actions. Alt page commands remain available through X: C Canvas, T Task, B shared setup, L Link and R Run. R runs the selected task while its drawer is open; close it to use Run graph.

Launch the Windows app with **START_PYSAS.bat**. Open **View → Auto-click card** (Alt → W → C) and leave the pointer inside its dashed area. The card sends a Windows mouse click every five seconds and counts the clicks Windows accepts. Each click also refreshes the sleep and display idle timers. Moving away, switching tabs or losing window focus stops the timer. Move the pointer back into the area to restart it. Use **×** to close the card.

## Connection and execution

Click the graph name for settings. Automatic EGP selection uses the existing background project reader. If no usable project exists, keep designing and browse one later. Reading metadata does not start SAS. Graph settings choose the connection, optional uniquely named server code node, maximum parallel tasks (default 10) and shared WORK. Each task has HTML/table/combined-workbook output choices.

**Run graph** keeps the current canvas open. Submitted cards show **Preparing run** immediately, followed by pending, running and result states. **Run selected** and **Run this task only** show the same feedback on their scope. **Inspect latest run** opens the run details. PySAS refreshes known source paths and the current shared WORK path/libref, validates every task, and freezes all task submissions before starting SAS. The code order for each task is current shared WORK (if checked) → shared setup cards/rows in their strip order → that task's own rows. Setup never appears as separate jobs.

Tasks run up to the worker limit after all prerequisites succeed. Failure or cancellation blocks all dependent descendants; independent branches can finish. **Stop graph** prevents new launches and requests cancellation of active owned automation. **Stop file** affects that task; its descendants are blocked. As with Run stream, remote SAS work may outlive local automation cancellation, and returned SAS logs become available when Enterprise Guide returns them.

**Run selected** in the right-click menu submits exactly the selected task cards and their shared setup. Dependencies between those tasks are retained. Prerequisites outside the selection are assumed available; their IDs/arrows are listed in the consolidated log, not marked as executed. The menu warns when prerequisites are omitted. Other unselected cards may remain incomplete.

- **Select prerequisites** adds the immediate upstream prerequisites of the current selection.
- **Select all dependencies** adds every upstream prerequisite, through all levels. Use it before Run selected when you want to build the selected task's inputs too.
- **Select all dependents** adds every downstream task, through all levels. This is useful when rebuilding from a changed task.
- These actions add to the selection and retain its starting cards. Use Shift/Ctrl-click to adjust it before running.

In a task's drawer, **Run this task only** still submits that task with setup and omits dependency execution. Use **Run selected** to retry a failed branch as soon as its selected cards finish. Include any blocked downstream cards you also want to retry. The retry is a separate run and has its own result and logs. A selection that includes preparing, queued, running or stopping tasks is blocked to prevent duplicate submissions. Stop selection stops its own run. **Run again** remembers whether the original run was full, manual or selected, including the exact selected IDs.

Each task has a separate SAS session. Arrows order execution; they do not transfer WORK tables or macro variables automatically. Use shared WORK or permanent libraries for tables, and shared setup for macros needed by every task. Rows within one task share one submission/session.

The parent folder is `Tasks/schedules/<timestamp>__graph_<id>/`, with a frozen `task-graph.json`, the execution plan, and a consolidated `run.log`. Nested graph folders contain their child folders and a branch log. A partial run also saves the full linked definition in `graph-definition.json`. Each source task folder contains its submitted SAS source, input snapshots, portable `stream.json`, logs, results and timings. Click **Inspect** on a card to open its folder, copy a log file or browse its outputs. A graph card’s inspector lists its immediate children, each with an Inspect action.

Cards show live status for their graph ID and card path. **Last success** uses the saved task folders, including results outside the recent runs list. It shows elapsed time and a relative date. Hover over the date for the exact timestamp. History prefers the same card and can fall back to a successful task with the same name. The tooltip identifies a name match. A new run can show Running or Failed alongside the prior success.

A graph card shows **Critical path** once every task inside it has a recorded successful duration. PySAS adds the most recent successful task times along the longest dependency chain, including nested graphs and tasks completed in separate attempts. The card still shows the recorded elapsed time of its latest successful attempt separately.

**Continue graph** is available in the inspector of a failed or stopped graph and in a failed graph card’s right-click menu. It saves a new attempt for that scope, preserves successful child outputs and elapsed time, and retries unfinished children in dependency order. Independent branches can keep running in the original orchestration. The new attempt includes a consolidated log and a link to inspect the previous attempt. Work blocked in the original outer run can be selected and launched from the canvas after the branch recovers.

Continue uses the saved dependencies, inline code, EGP and shared WORK choices. It rereads linked SAS files for unfinished cards. Each card’s `stream.json` records its actual submission. **Run again** submits every task from the saved scope.

## Align and distribute

Select two or more task cards with Shift/Ctrl-click, or Ctrl + A to select all. Open **Home → Arrange → Align**. Align left/right/top/bottom, center horizontally/vertically, or distribute three or more tasks horizontally/vertically. Only selected positions change; source definitions and dependencies stay intact. Each operation and group drag can be undone once. Dependency curves follow their endpoints; they are not routed around other cards.

## Save and open graph files

Open **File** beside the graph name:

- **Save JSON…** writes a `.graph.json` file with the layout, dependencies, source paths, and line or section selections. **Write code** is the source type that saves SAS code in the graph JSON.
- **Open JSON…** rereads the referenced sources and preserves the graph ID. If you edit while a file opens, **Use opened graph** lets you apply it explicitly. Earlier linked and portable JSON files still open, including files in `settings/graphs`.

**JSON guide for AI** downloads the [authoring manual](graph-json-manual.md), also linked in Settings → Defaults. Use `pysas-task-graph-authoring-2` for a hand-written plan with local paths or inline code. Workbench saves `pysas-task-graph-3`. Earlier graph files open and upgrade when saved. Review converted cards and browse for missing sources before running.

When moving to another PC, take the graph JSON and the SAS and EGP files it references. Re-link paths that changed. Run folders retain the exact inputs used for each submission.

Full saved-data backups include run snapshots and uploaded source files. Keep separately saved graph JSON files with your project files when moving between PCs. Existing Tasks and Settings folders remain configurable across installations.

Limits per level: 200 task/graph nodes, 100 setup cards and 2,000 links. Across all levels: 1,000 cards, 5,000 links, 1,000 source programs and nesting up to 8 levels deep. Inline editors accept 1 MB each/16 MB total; distinct SAS assets up to 16 MB, each EGP up to 64 MB, combined assets up to 80 MB. Saved definitions are limited to 20 MB; portable JSON to 128 MB.

## Legacy CLI graphs

Existing terminal graph schedules still use `pysas-graph-1`:

```console
python pysas.py graph run legacy-plan.json --workers 10
python pysas.py graph continue path/to/saved-graph-run
```

Their source snapshots, shared setup, dependency scheduling, stop and continuation behavior remain in the legacy CLI engine; the new canvas uses Run stream tasks. Earlier saved runs remain inspectable through Overview.

## Verification

Automated tests cover actual task-editor DOM events, nested Alt menus, context selection, canvas deselection, mouse/keyboard linking, dragging/panning/zoom, cycle rejection, setup ordering, source editing, asynchronous result isolation, undo/redo, source encodings, portable/legacy import, revision protection, HTTP routes, backups and packaged assets. Tests reject execution side effects from editor operations, and separately verify explicit full/manual/selected runs, shared setup, freezing, parallel limits, failure propagation, cancellation, consolidated logs, history, source refresh and matching task timing estimates. Windows/macOS/Linux release checks also retain the existing execution regressions. Desktop visual acceptance remains pending in the target environment; the development Mac was locked during this work.
