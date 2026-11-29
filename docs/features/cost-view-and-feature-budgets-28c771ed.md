# Cost view and feature budgets

## What it is and why it exists

APM runs Claude agents on every node of the plan: task reviewers, implementers, critics, feature reviewers, report writers and eager builders. Each run reports what it cost. Before this feature, APM recorded that figure (`runs.cost_usd`) but nothing read it. According to the feature's notes, the costs "were added up by hand for every PDF guide of this project."

This feature gives every task and every feature a running cost, split by agent. The cost is frozen when the work merges. Costs show up in four places: a node's details (MCP, CLI and UI), the `apm costs` command, `GET /api/costs` and a Costs tab in the UI. A project can also set an optional budget per feature. Once a feature's spend reaches its budget, automation stops starting runs inside it, while runs you start yourself still work.

The feature description sets four acceptance criteria:

1. The whole plan's total equals the sum of all runs' costs.
2. A feature's total includes its own runs and its tasks' runs.
3. Task and feature costs are frozen at merge and don't change afterwards.
4. With a budget set, automation starts nothing more for a feature once it reaches the budget, and manual runs still work.

The final feature review (turn 8, at `8025859`) found all four met.

## Decisions

**What a task's cost covers: every run on it, split by agent.**
The user asked: "What counts toward a task's cost? All cost involved, and if we can breakdown by agent type that would be even better."
That is why `Store.node_cost` sums every run on a node, grouped by agent, whatever kind of run it was.

**Costs are tracked by summing runs, not through one session per task.**
At first the user wrote: "I want each task to come with a singular session that tracks the session cost." A task review proposed a six-part split built on that idea. Its first part was "One session per task, with its running cost", where the implement run and every follow-up message would continue a single Claude session. The user rejected that split.

The description written afterwards says instead: "Each task has a live cost: all runs on it, by any agent." No reason for the rejection was recorded. The parts that survived (freeze on PR merge, freeze the feature, a CLI, a UI, budgets) match the plan that was built.

**Freeze ("crystalize") costs at merge.**
The user asked for this directly: "When the PR is merged we should crystalize the cost. We should also be tracking ongoing cost of a feature, and when the feature is merged we should crystalize the cost on the feature level."
In the code:
- A task freezes when reconcile finds its PR merged.
- A feature freezes when its branch lands on the default branch.

**Frozen costs go in `.apm/costs.ndjson`, next to the plan.**
The user said the costs should "live in the apm database similar to where we store features and tasks (the .apm folder)". They then asked: "Should it be in .apm/costs.ndjson or a feature/task level file?"
The description settled on a single `.apm/costs.ndjson`. The reason for choosing one file over per-node files was not recorded. Live costs stay in the local store (`runs.cost_usd`).

**Budgets are optional and cap nothing by default.**
The description says "Optional feature budgets pause automation." Later task notes call this "Decision from the parent feature 28c771ed: budgets are optional, and nothing is capped by default." No further reason was recorded.

**Keep tasks small.**
The user said: "Be mindful of my task size when you split." That is why every task was sized against the 50-line limit, and why two nodes were split further:
- "Feature budgets" (about 110 lines) became four tasks.
- "Costs panel and `apm costs`" (about 145 lines) became four tasks.

The user accepted both splits as proposed. The rationale was that each part "can be tested on its own".

**Deleting the first merge-main follow-up.**
The user deleted follow-up 47d2b2c8 ("Merge main into the cost feature branch and resolve conflicts"). A later review proposed the same task again as 6b0fbb9f, which was built. No reason was recorded for the deletion.

**Rebase or merge.**
Several times the user asked for conflicts to be fixed "by rebase and push". For the final conflicts with main, task 6b0fbb9f merged `origin/main` into the branch instead (#86). The task's own reasoning, not the user's, was: "The branch has 19 merge commits. A rebase drops their resolutions … so merging main is safer."

**Choices made during the build, not by a person.**
- A cost that drops below the earlier sum is treated as a restart (#61).
- Tasks marked done without a PR are not frozen (#66).
- Nested features are not frozen on their own (#69).

Each is recorded in its task's notes as a choice made while scoping or building that task, not as a person's decision.

## How it is put together

**Recording each run's own cost** (`src/apm/core/store.py`)
- The runner passes Claude's reported `total_cost_usd` to `Store.finish_run`.
- On a resumed session, that figure is the running total for the whole session. So `finish_run` subtracts the costs already stored for earlier runs in the same session.
- If the reported figure is below that sum, Claude is taken to have restarted its count, and the figure is kept whole.
- If no cost is passed (the runner finishing a run a second time), the stored cost is left as it is.

**Store queries** (`src/apm/core/store.py`)
- `Store.node_cost(node_id)` returns `NodeCost(total, by_agent)` for one node's own runs. Runs that have no cost yet count as 0.
- `Store.cost_breakdown()` returns the cost of every run, grouped by agent and by local day.

**The ledger** (`src/apm/core/costs.py`)
- `CostRecord` is one frozen line: `node_id`, `total`, `by_agent`, `frozen_at`, and `merged` (the PR URL or the branch).
- `read_costs` reads the file and returns nothing if it is missing.
- `freeze_cost` takes the `.apm` write lock, refuses a second record for the same node (`CostFrozenError`) and writes the file atomically, sorted by node id.
- `live_cost(graph, store, frozen, node)` returns a node's frozen record if it has one. Otherwise it adds the node's own runs to the `live_cost` of each direct child. Because it walks only direct children, every node counts exactly once, and a frozen sub-feature counts at its frozen figure.
- `over_budget` resolves `budget_usd` through the feature settings. The node that set the budget is the "owner". If the budget came from the project default, the owner is the node's outermost ancestor. It returns `(owner, budget)` once the owner's live cost has reached the budget.
- `plan_costs` returns `PlanCosts`:
  - `total`: the sum of `cost_breakdown` by agent, so every run counts.
  - `by_feature`: `live_cost` for every feature, most costly first.
  - `by_agent` and `by_day`.
- `node_cost_view` and `cost_line` produce the figure shown in node details.

**Freezing** (`src/apm/core/reconcile.py`)
- `_Judge` records `merged_pr` when a merged PR is why a node is done.
- `reconcile` then calls `_freeze_task_cost` for non-review nodes.
- When a review step of a top-level feature is reconciled done (that is, `feature_of` is None, so its home is the default branch), it calls `freeze_feature_cost`. That records `live_cost` of the whole subtree, with the feature branch as `merged`.
- Both functions skip nodes that already have a record.

**Settings** (`src/apm/core/config.py`, `src/apm/core/settings.py`)
- `features.budget_usd` is a positive number or None, with per-feature overrides.
- It resolves like every other feature setting.
- `sources["budget_usd"]` names the feature that set it.
- This is separate from `runner.default_budget_usd`, which is a per-run cap.

**Gating automation** (`src/apm/runner/auto.py`)
- `AutoQueue.scan` builds its `due` set as before, then reads the frozen costs once.
- It drops every due key whose node is over budget, so already-queued runs are removed too.
- It records the owner in `AutoQueue.paused` (feature → budget), rebuilt on every scan.
- The manual queue is not touched.

**Surfaces**
- `src/apm/server/app.py` adds `cost` and `budget` to the node detail:
  - `budget_view` walks the node and its ancestors, looking each one up in `automation.paused`.
  - It also adds `GET /api/costs`.
- `src/apm/cli.py` adds `apm costs [--json]`.
- `src/apm/core/views.py` and `src/apm/mcp/server.py` add the cost line to `apm_get_node`.
- The UI changes:
  - `ui/src/Details.tsx` gets a Cost section.
  - `ui/src/Costs.tsx` adds a Costs tab, wired into `App.tsx`.
  - `ui/src/Settings.tsx` gets budget fields.
  - `ui/src/Actions.tsx` shows the "Automation paused" notice, with a link to Settings.
  - `types.ts` and `api.ts` get the matching types and client.

## The work

The first six tasks formed the nested sub-feature **7f58de16 "Task and feature cost ledger"**, merged in as #70.

**8cf5074e: Make each run's cost its own, not the session's (#61).**
The task first had to find out whether Claude's `total_cost_usd` is cumulative on a resumed session. The evidence said yes: a resumed run that failed after 384 ms, with no turns, reported exactly the previous run's total. `finish_run` now stores the difference.
The notes call this a heuristic: "a fresh restart that happens to land above the earlier sum would be undercounted." They also spotted that the runner's second `_finish` call wipes a run's cost, which 02393c75 later fixed.

**ddfbfb9b: Store frozen costs in .apm (#60).**
Added `src/apm/core/costs.py` with `CostRecord`, `read_costs` and `freeze_cost`, reusing the atomic-write helpers. `freeze_cost` takes the write lock itself, so it must not be called from inside `mutate`. It does not commit `costs.ndjson` to the plan repo.

**480bfe29: Live cost of a task, by agent (#64).**
Added `Store.node_cost`, a single `GROUP BY agent` query.

**0f5be613: Live cost of a feature, by agent (#65).**
Added the recursive `live_cost`, which uses the frozen figure for frozen nodes and walks only direct children.

**e118395d: Freeze a task's cost when its PR merges (#66).**
Added `merged_pr` to `_Judge` and `_freeze_task_cost` to `reconcile`. Nothing is frozen for nodes found done through commits or patch ids, or for review steps.

**7037cbd2: Freeze a feature's cost when its branch merges into main (#69).**
Added `freeze_feature_cost`, triggered when a top-level feature's review step lands. A nested feature that merges into an outer feature's branch is counted inside the outer record, not frozen on its own.

**74ebb25a: Show a node's cost in its details (#74).**
Added `node_cost_view` and `cost_line`, the `cost` key in `GET /api/nodes/{node}`, and the Cost section in Details. Every node shows a cost line, even with no runs (`cost: $0.00 live`).

**0cbaf88f: Feature budget setting (#75).**
Added `budget_usd` to `FeaturesConfig` and `FeatureOverride`, and to the settings tables, so a commit subject reads `budget $5`.
The task review noted one limit: a per-feature None means "inherited", so a feature cannot remove a budget the project sets.

**ca41fc04: Automation starts nothing more for a feature over its budget (#78).**
Added `over_budget` and the filter and `paused` field in `AutoQueue.scan`.

**943fbf9c: Budget fields in the Settings panel (#77).**
Added project-level and per-feature dollar inputs, copied from the `task_max_lines` pattern. An empty field means no budget. Zero, negative or non-numeric values are refused.

**fc8f29d7: Say when a feature's automation is paused by its budget (#82).**
Added `budget_view` in `app.py` and the warning notice in `Actions.tsx`. It also exposed `app.state.automation` so tests can set `paused`.

**7fd0fefd: Whole-plan cost summary in core (#76).**
Added `Store.cost_breakdown` and `plan_costs` / `PlanCosts`.

**8f27953a: `apm costs` command (#79).**
Text output is a Total line plus aligned By feature, By agent and By day sections, with "nothing yet" for an empty section. `--json` prints the `PlanCosts` dataclass. The command was also added to the user guide.

**68c83979: GET /api/costs and its UI client (#80).**
The route turns `by_feature` into rows with handle and title, and `by_day` into a list. A top-level node with no children is not a feature, so it gets no row, but its runs still count in the total.

**7099bfe2: Costs panel in the UI (#81).**
`CostsPanel` fetches only while its tab is open, and refetches on each `run.finished` event. Clicking a feature title opens its details. It adds no new CSS.

**02393c75: Keep a run's cost when it is finished a second time (#83).**
A follow-up from feature review turn 4, which flagged a **major** issue: the runner finishes a run a second time when it is refused after it ended (no structured answer, a rejected decomposition, feature review or report). That second call overwrote the real cost with NULL, so the spend vanished from every figure. The cost update in `finish_run` now runs only when a cost is passed.

**6b0fbb9f: Merge main into the cost feature branch and resolve conflicts (#86).**
Main had moved on with a details redesign (#63), Settings switches (#73) and #85, and seven files conflicted. Every conflict was resolved by keeping both sides:
- The tabs are now Details · Chat · Costs.
- The Cost section sits before main's new Timeline. The feature's old History list was dropped, because Timeline replaces it.
- The budget field became an `Option` row in main's new Settings layout.

## How it was tested

- **Store** (`tests/core/test_store.py`):
  - A fake resumed session of $1, then a cumulative $3, stores $1 and $2.
  - Fresh runs store their cost unchanged.
  - Costs are split by agent, and runs with no cost count as nothing.
  - Finishing a run again without a cost keeps its cost.
- **Ledger** (`tests/core/test_costs.py`):
  - Records round-trip, a second freeze is refused, and a missing file reads as empty.
  - A feature totals its own runs plus a frozen and a live task.
  - A sub-feature counts once in its parent.
  - The plan total equals the sum of every run, and its per-day and per-agent figures each add up to it.
  - The node cost view shows frozen and live figures.
- **Reconcile** (`tests/core/test_reconcile.py`):
  - A merged PR freezes a task once.
  - A node done without a merged PR freezes nothing.
  - A feature whose branch merged into main has its cost frozen.
- **Settings and budgets**:
  - `tests/core/test_settings.py` covers the default, the project value, a per-feature override and its recorded source, and the commit subject.
  - `tests/runner/test_auto.py` covers four cases:
    - A feature over budget queues no automatic runs.
    - A feature under budget queues runs as before.
    - A manual run still starts.
    - A sibling feature is unaffected.
- **Runner** (`tests/runner/test_runner.py`): a run refused after it ended keeps its cost, in both the no-answer and bad-proposal cases.
- **Surfaces**:
  - `tests/server/test_costs_api.py` and `tests/server/test_app.py` cover the costs route, the cost in node details and the budget in node details.
  - `tests/test_cli_costs.py` covers `apm costs`.
  - `tests/mcp/test_server.py` covers the cost line in `apm_get_node`.

**Final review result.** The last feature review ran 768 tests. All passed except `test_serve_prints_a_url_that_works`. Many task notes trace that failure to the local machine: macOS hides the venv's `apm.pth` in this iCloud-synced folder, so the test's subprocess cannot import `apm`. ruff was clean.

**The UI was never checked in the app.** The UI changes were type-checked by the task builders (`tsc --noEmit` or `pnpm build`) and by the merge task. No feature review could type-check them, because `ui/node_modules` was missing. The repo has no UI test suite, and the Costs panel's builder wrote: "I did not click through the panel in a browser."

## Left for later

These are minor issues the feature reviews flagged and left open. None became a task.

- **The automatic feature report ignores the budget.** The report that starts after a passing feature review (`_report_after_review` in `src/apm/runner/runner.py`) does not check the budget, so one more automatic run can start after a feature reaches it.
- **Tasks done without a merged PR are never frozen.** This covers tasks found done through commits or patch ids, and tasks set done by hand. Their cost keeps changing if more runs happen on them. A test (`test_a_node_done_without_a_merged_pr_freezes_nothing`) covers this behaviour on purpose.
- **Nested features are not frozen on their own.** A nested feature has no record of its own when its branch merges into its parent's branch. Its cost is frozen only inside the parent's record. The reviewer pointed out that the description says a cost is frozen "when its work merges".
- **One finish path skips the feature freeze.** A top-level feature finished by `feature_review.conclude` in its `landed` path (its review passed on a branch that is already its home) is marked done without a freeze. Reviews raised this in turns 1–4, not in the later ones. The final code still freezes feature costs only in `reconcile`.
- **By-feature lists overlap.** The by-feature lists in `plan_costs`, `apm costs` and the Costs panel include both a feature and the features nested inside it. Each figure is right, but adding the rows up counts nested features twice, and nothing in the output says so.
- **The pause notice can be missing.** `AutoQueue.paused` lists a feature only while one of its automatic runs is due. An over-budget feature with nothing due shows no notice.
- **Eager builds are charged to the feature.** Eager-build and splitter runs are recorded on the feature node, so the tasks' own costs leave the build out. The feature's total is still right.
- **Possible undercount after a restart.** The rule for splitting resumed-session costs can undercount a fresh restart whose figure happens to land above the earlier sum (#61).
- **Explicitly out of scope:**
  - Back-filling costs already lost in existing stores (02393c75).
  - Committing `costs.ndjson` to the plan repo: the freezing tasks write it but do not commit it.
  - A per-feature way to remove a budget the project sets.
- **A flaky test elsewhere.** `tests/mcp/test_server.py::test_check_also_checks_apm_yaml` fails when a random handle is all digits, because YAML reads it as a number. It "should be fixed elsewhere by quoting the handle" (#65 notes).

---

_Written by APM's feature reporter from the plan's record of feature `28c771ed`, at standard detail, on 2026-11-29._
