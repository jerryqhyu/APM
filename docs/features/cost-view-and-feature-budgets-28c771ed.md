# Cost view and feature budgets

## What it is and why it exists

APM runs Claude agents to review, build and report on the plan, and every run costs money. Before this feature, the cost of each run was saved to the local store (`runs.cost_usd`), but nothing read it back. The feature's notes give the reason it was built: "costs were added up by hand for every PDF guide of this project."

The feature does four things:

- **Live costs.** Each task and feature has a running cost, as a total and per agent. A task's cost is every run on it. A feature's cost is its own runs plus the costs of everything inside it.
- **Frozen costs.** A task's cost is frozen when its pull request merges. A feature's cost is frozen when its branch merges into the default branch. Frozen costs are stored in `.apm/costs.ndjson`, next to the plan.
- **Where costs show.** In a node's details (CLI, MCP and the web UI), in a new `apm costs` command, in a new `GET /api/costs` route and in a Costs tab in the UI.
- **Budgets.** A project can set an optional spend cap for each feature (`features.budget_usd`). Once a feature reaches it, automation starts no more runs for that feature. Runs a person starts by hand still work.

## Decisions

**Every run on a task counts toward its cost, split by agent.** The user's first request was: "I want each task to come with a singular session that tracks the session cost." A task review then proposed a split whose first part was "One session per task, with its running cost", meaning one Claude session that every run on the task would continue. **The user rejected that split.** In the next conversation they restated the goal and answered the open question: "What counts toward a task's cost? All cost involved, and if we can breakdown by agent type that would be even better." So the feature counts all runs on a node, by any agent, rather than forcing one session per task. The record does not say why the one-session approach was rejected.

**Freeze ("crystalize") a cost when the work merges.** In the user's words: "When the PR is merged we should crystalize the cost. We should also be tracking ongoing cost of a feature, and when the feature is merged we should crystalize the cost on the feature level." This became the two freezing tasks (e118395d, 7037cbd2).

**Store frozen costs inside `.apm`, in a single `costs.ndjson` file.** The user said costs should "live in the apm database similar to where we store features and tasks (the .apm folder)". They then asked, "Should it be in .apm/costs.ndjson or a feature/task level file?" The rewritten description settled on a single `.apm/costs.ndjson`. The record does not show what the user replied or why one file was chosen over a file per feature or task. No reason was recorded.

**Keep tasks within the size limit.** The user wrote: "Be mindful of my task size when you split." Every task was sized against the 50-line limit, and two grouped nodes were split further (see below).

**Budgets are optional and cap nothing by default.** This is stated in the feature's plan ("Optional feature budgets pause automation") and was passed down to task 0cbaf88f as "Decision from the parent feature 28c771ed: budgets are optional, and nothing is capped by default." No further reason was recorded.

**Splitting "Feature budgets" and "Costs panel and `apm costs`".** The user accepted both task-review splits as proposed. The reason given was size: about 110 and 145 real lines, against a limit of 50. The budget work became four parts: the setting, the automation gate, the Settings fields and the paused notice. The reporting work became four parts: a core summary, the CLI, the HTTP route and the UI panel.

**The follow-up fix was accepted by APM, not by a person.** The feature review proposed task 02393c75, and APM accepted it automatically under `automation.accept_follow_ups`.

Choices made by Claude while building, not decided by a person:
- The plan-wide total is the sum of all runs. Each feature's row is its `live_cost`, so it matches the figure in that feature's details.
- A budget set at project level applies to the node's top-level feature.
- Only top-level features get frozen (task 7037cbd2 was scoped to "into main").

## How it is put together

**Recording what each run cost.** The runner reports Claude's `total_cost_usd` to `Store.finish_run` (`src/apm/core/store.py`). On a resumed session, Claude's figure is the running total for the whole session. So `finish_run` subtracts what earlier runs on the same session already stored, and keeps only what this run added. If the reported figure is lower than that sum, `finish_run` assumes Claude restarted its count and keeps the figure whole. If `finish_run` is called without a cost, it leaves the stored cost untouched.

**Live costs.**
- `Store.node_cost(node_id)` adds up one node's own runs by agent. A run with no cost yet counts as 0.
- `live_cost(graph, store, frozen, node_id)` in `src/apm/core/costs.py` gives a node's cost including everything inside it:
  - If the node has a frozen record, it returns that record and stops.
  - Otherwise it adds the node's own runs to each direct child's `live_cost`.
  - Because it only walks direct children, every node is counted once.

**Frozen costs.** `src/apm/core/costs.py` reads and writes `.apm/costs.ndjson`. The file has one `CostRecord` per node: `node_id`, `total`, `by_agent`, `frozen_at`, and `merged` (the PR URL or branch that froze it). `freeze_cost` takes the `.apm` write lock, writes the file atomically, and raises `CostFrozenError` if the node already has a record.

**When costs freeze.** `reconcile` (`src/apm/core/reconcile.py`) does the freezing:
- **Tasks.** `_Judge` now remembers `merged_pr` when a merged pull request is why a node is done. `reconcile` then calls `_freeze_task_cost` for anything that is not a review step.
- **Features.** When a feature's review step lands and that step's home is the default branch (`graph.feature_of(review) is None`), `reconcile` calls `freeze_feature_cost`. That function freezes the feature's whole `live_cost`, with `merged` set to the feature branch.
- **Repeats.** Both functions skip nodes that are already frozen.

**Plan-wide summary.**
- `Store.cost_breakdown()` runs two grouped SQL queries over all runs: one by agent, one by local day.
- `plan_costs` (`costs.py`) builds a `PlanCosts(total, by_feature, by_agent, by_day)`. The total is the sum of the per-agent figures. Each feature's figure is its `live_cost`. Features are sorted most costly first and days oldest first.
- Two places use it: the `apm costs` command in `src/apm/cli.py` (text, or `--json`) and `GET /api/costs` in `src/apm/server/app.py`. The UI panel `ui/src/Costs.tsx` reads that route through `getCosts()` in `ui/src/api.ts`.

**Cost in node details.** `node_cost_view` in `costs.py` returns a `CostView`: the frozen record if there is one, otherwise the live cost. It is shown in three places:
- `cost_line` formats it as text for `apm_get_node` and the CLI (`src/apm/core/views.py`, `src/apm/mcp/server.py`).
- `GET /api/nodes/{node}` returns it under a `cost` key.
- `ui/src/Details.tsx` shows it in a Cost section.

**Budgets.**
- **The setting.** `features.budget_usd` is declared in `src/apm/core/config.py` (on `FeaturesConfig` and `FeatureOverride`) and in `src/apm/core/settings.py`. It resolves like any other feature setting, innermost first.
- **The check.** `over_budget` (`costs.py`) resolves the budget and the feature that set it. If the budget came from the project default, it uses the node's top-level feature instead. It reports that feature when the feature's `live_cost` total has reached the budget.
- **The gate.** `AutoQueue.scan` (`src/apm/runner/auto.py`) reads the frozen costs once per scan. It removes every due automatic run whose node is over budget, and rebuilds `AutoQueue.paused` (feature → budget) on every scan. The manual queue is not filtered.
- **The notice.** The server's `budget_view` checks the node and its ancestors against `automation.paused` and adds a `budget: {feature, budget_usd, spent_usd}` key to node details. `ui/src/Actions.tsx` shows a paused notice from it.
- **Settings in the UI.** `ui/src/Settings.tsx` edits the budget at project level and per feature.

## The work

**Task and feature cost ledger (sub-feature 7f58de16, merged as #70).** This sub-feature has six tasks:
- **#61 (8cf5074e)** checked whether Claude's cost figure on a resumed session is cumulative. It is: a resumed run that failed at once reported the previous run's exact total. So `finish_run` now stores only what each run added. The task notes call this "a heuristic": a fresh restart whose figure happens to land above the earlier sum would be undercounted.
- **#64 (480bfe29)** added `NodeCost` and `Store.node_cost`.
- **#60 (ddfbfb9b)** added `costs.py` with `CostRecord`, `read_costs` and `freeze_cost`.
- **#65 (0f5be613)** added the recursive `live_cost`.
- **#66 (e118395d)** freezes a task's cost in `reconcile` when its PR merged, with the PR URL as `merged`.
- **#69 (7037cbd2)** freezes a top-level feature's cost when its review step lands on the default branch, with the feature branch as `merged`.

**Show a node's cost in its details (74ebb25a, #74).** Added `node_cost_view` and `cost_line`. Every node now shows a cost line in `apm_get_node`, a `cost` object in the node API, and a Cost section after Delivery in `Details.tsx`. A node with no runs reads `cost: $0.00 live`.

**Feature budget setting (0cbaf88f, #75).** Added `budget_usd` as a feature setting, at project level and per feature. A value of 0 or less is refused. Its commit subject reads `budget $5`. The task review noted that a feature cannot remove a cap the project sets, because a per-feature empty value means "inherited". The user guide and `plans.md` document the setting and point out that it is separate from the per-run cap `runner.default_budget_usd`.

**Automation starts nothing more for a feature over its budget (ca41fc04, #78).** Added `over_budget` and the filter in `AutoQueue.scan`, plus the `paused` field.

**Budget fields in the Settings panel (943fbf9c, #77).** Added project-level and per-feature budget inputs in `Settings.tsx`, following the existing `task_max_lines` pattern. Clearing the field removes the setting, a zero, negative or non-numeric value is refused, and the summary reads like `Feature budget $5`.

**Say when a feature's automation is paused (fc8f29d7, #82).** Added `budget_view` in `app.py` and the paused notice in `Actions.tsx`. The notice says that runs you start still work and that the budget is changed in Settings. `app.state.automation` is now exposed so tests can set `paused`.

**Whole-plan cost summary in core (7fd0fefd, #76).** Added `Store.cost_breakdown` and `plan_costs`.

**`apm costs` command (8f27953a, #79).** Prints a `Total` line, then By feature (handle and title), By agent and By day, with aligned columns. An empty section prints "nothing yet". With `--json` it prints the whole `PlanCosts`. It is also listed in `docs/user-guide.md`.

**GET /api/costs and its UI client (68c83979, #80).** Added the route, the `PlanCosts` type in `types.ts` and `getCosts()` in `api.ts`. A top-level node with no children is not a feature, so it has no row in `by_feature`, but its runs still count in the total.

**Costs panel in the UI (7099bfe2, #81).** Added `ui/src/Costs.tsx` and a Costs tab in `App.tsx`:
- The panel fetches when the tab opens, and again on every `run.finished` event while it is open.
- Clicking a feature opens its details.
- It adds no CSS and reuses the existing table styles. As a side effect, whole rows get a pointer cursor even though only the title is clickable.

**Keep a run's cost when it is finished a second time (02393c75, #83).** This was a follow-up from the feature review. The runner calls `_finish` a second time, without a cost, when a run is refused after it ended:
- the run gave no structured answer;
- a decomposition was refused;
- a feature review was refused;
- a report was refused.

That second call set the run's cost to NULL, so the spend disappeared from every figure. Task 8cf5074e had already noted the problem. The fix moves the cost update in `finish_run` under `if cost_usd is not None`.

## How it was tested

Each task added tests next to its code:
- **`tests/core/test_store.py`:**
  - resumed-session cost splitting ($1, then a cumulative $3, stores $1 and $2);
  - per-agent node costs;
  - runs with no cost yet;
  - a second finish that keeps the cost.
- **`tests/core/test_costs.py`:**
  - writing and reading a record, refusing a second freeze, and a missing file;
  - a feature with one frozen and one live task;
  - a nested sub-feature counted once;
  - the plan total matching the sum of all runs;
  - cost views.
- **`tests/core/test_reconcile.py`:**
  - a merged PR freezes the task once;
  - a task done without a merged PR freezes nothing;
  - a feature whose branch merged into main is frozen.
- **`tests/core/test_settings.py` and `tests/core/test_config.py`:** the budget setting.
- **`tests/runner/test_auto.py`:**
  - over budget, no automatic runs are queued;
  - under budget, runs are queued as before;
  - a manual run still starts;
  - a sibling feature is not affected;
  - the project default applies to the top-level feature.
- **`tests/runner/test_runner.py`:** a refused run keeps the cost Claude reported.
- **`tests/server/test_costs_api.py`, `tests/server/test_app.py`, `tests/test_cli_costs.py` and `tests/mcp/test_server.py`:** the HTTP route, node details and the paused budget, the CLI and the MCP output.

The final feature review (turn 5, at `ca86eec`) ran 149 related tests, all passing, and found all four acceptance criteria met. The previous turn reported 737 passing Python tests.

Two local failures appear throughout the task notes, and both are caused by the environment, not the code:
- `test_serve_prints_a_url_that_works` fails because macOS hides the venv's `apm.pth` in this iCloud-synced folder.
- `test_check_also_checks_apm_yaml` is flaky: an all-digit random handle is read by YAML as a number.

**The UI was never seen running.** `tsc` and `pnpm build` passed in some task worktrees, but no task opened the Costs tab, the Cost section, the budget fields or the paused notice in a browser. Both feature reviews said `ui/node_modules` was missing, so they could not type-check the UI either. The repo has no UI test suite.

## Left for later

These were noted in feature reviews or task notes and are not fixed on this branch:

- **Nested features are never frozen on their own.** `reconcile` only freezes features whose review step's home is the default branch. A nested feature's cost stays live after it merges into its parent's branch, and is only frozen inside its parent's record. This was a deliberate scoping choice in 7037cbd2, but the feature's intent says costs freeze "when its work merges".
- **Tasks done without a merged PR are not frozen.** Examples are a squash found by patch id or a direct push. A test pins this down on purpose.
- **Features finished by `feature_review.conclude` are not frozen.** When the review passes on a branch that is already the feature's home, `conclude` marks the feature done in its `landed` path (`src/apm/core/feature_review.py`) without freezing the cost. The review suggested calling `freeze_feature_cost` there. Turn 5 of the review no longer listed it, but the code on this branch does not call it.
- **The automatic feature report ignores the budget.** It starts after a passing review (`Runner._report_after_review`) without checking the budget, so one more automatic run can start after the budget is reached.
- **Feature rows overlap in the cost lists.** The by-feature list (`plan_costs`, `apm costs`, the Costs panel) lists a feature and also the features nested inside it. Adding up the rows counts nested features twice, and nothing on screen says so.
- **Eager-build and splitter runs are recorded on the feature node.** In an eager build, the tasks' own costs leave out the build. The feature's total is still correct.
- **A feature cannot remove an inherited budget.** It can only set its own value.
- **Lost costs are not back-filled.** Costs that the old second-finish bug already wiped are not recovered (out of scope in 02393c75).
- **`costs.ndjson` is not committed by this feature.** The ledger tasks (#60, #66) say the file is written but not committed to the plan repo by this code. I found no code on the branch that commits it.
- **A flaky test remains.** The MCP test that writes an unquoted random handle into `apm.yaml` should quote it.

---

_Written by APM's feature reporter from the plan's record of feature `28c771ed`, at standard detail, on 2026-11-29._
