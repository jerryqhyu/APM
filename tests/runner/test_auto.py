"""The auto-run queue: automatic runs start debounced, within `max_concurrent`. Task reviews are
not among them: they run only when asked for."""

import pytest

from apm.core.model import NodeId, Status
from apm.core.ops import NewNode, create_nodes, set_status, update_node
from apm.core.project import Project, load_graph
from apm.core.settings import set_defaults, set_override
from apm.runner import auto
from apm.runner.auto import IMPLEMENTER, TASK_REVIEWER, AutoQueue
from apm.runner.queue import Queued
from apm.runner.runner import FEATURE_REVIEWER, RunnerBusy
from tests.conftest import configure
from tests.runner.fake import FakeClaude
from tests.runner.test_runner import Harness, option


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def tasks(project: Project, *titles: str) -> tuple[NodeId, ...]:
    """To do tasks inside a new feature."""
    (feature,) = create_nodes(project, [NewNode(title="Feature")]).created
    return create_nodes(project, [NewNode(title=t, parent=feature) for t in titles]).created


def test_creating_or_editing_a_task_queues_no_review(project: Project) -> None:
    create_nodes(project, [NewNode(title="Cost view")])
    (task,) = tasks(project, "Parse")
    queue = AutoQueue(Harness(project).runner, debounce_s=0)
    queue.scan()
    update_node(project, task, title="Parse the input")
    queue.scan()
    assert queue.queued == {}


def test_a_burst_of_changes_gives_one_run_on_the_final_version(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    (task,) = tasks(project, "Parse")
    harness, clock = Harness(project), Clock()
    started = recording(harness, monkeypatch)
    queue = AutoQueue(harness.runner, debounce_s=3, clock=clock)
    for n in range(1, 6):
        clock.now += 1  # each change lands inside the window of the one before
        queue.push(IMPLEMENTER, task, f"v{n}")
        queue.pump()
        assert started == []
    clock.now += 3
    queue.pump()
    assert started == [(IMPLEMENTER, task)]
    assert queue.started == {(IMPLEMENTER, task): "v5"}
    queue.push(IMPLEMENTER, task, "v5")  # the same version again starts nothing new
    clock.now += 10
    queue.pump()
    assert len(started) == 1


async def test_queued_runs_wait_for_room_under_max_concurrent(
    project: Project, fake_claude: FakeClaude
) -> None:
    configure(project, "runner:\n  max_concurrent: 1\n")
    harness = Harness(project)
    queue = AutoQueue(harness.runner, debounce_s=0)
    for task in tasks(project, "One", "Two", "Three"):
        queue.push(TASK_REVIEWER, task, "v1")
    for _ in range(3):
        queue.pump()
        assert harness.runner.active() == 1
        assert len(queue.queued) == 3 - len(harness.store.list_runs())
        await harness.settle()
    runs = harness.store.list_runs()
    assert len(runs) == 3
    assert {r.status for r in runs} == {"succeeded"}
    assert queue.queued == {}


async def test_a_busy_node_stays_queued(project: Project, fake_claude: FakeClaude) -> None:
    (task,) = tasks(project, "Parse")
    harness = Harness(project)
    fake_claude.mode("hang")
    by_hand = harness.runner.start(TASK_REVIEWER, task)
    queue = AutoQueue(harness.runner, debounce_s=0)
    queue.push(TASK_REVIEWER, task, "v1")
    queue.pump()
    assert (TASK_REVIEWER, task) in queue.queued
    await harness.runner.cancel(by_hand.id)
    assert [r.id for r in harness.store.list_runs()] == [by_hand.id]


async def test_runs_use_the_agents_budget(project: Project, fake_claude: FakeClaude) -> None:
    configure(project, "runner:\n  agents:\n    apm-task-reviewer: { budget_usd: 0.75 }\n")
    (task,) = tasks(project, "Parse")
    harness = Harness(project)
    queue = AutoQueue(harness.runner, debounce_s=0)
    queue.push(TASK_REVIEWER, task, "v1")
    queue.pump()
    await harness.settle()
    (call,) = fake_claude.calls
    assert option(call, "--max-budget-usd") == "0.75"


def test_reconcile_runs_every_interval_and_not_when_off(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    configure(project, "automation:\n  reconcile_interval_s: 60\n")
    calls: list[bool] = []
    monkeypatch.setattr(auto, "reconcile", lambda _, *, actor, retarget: calls.append(retarget))
    clock = Clock()
    queue = AutoQueue(Harness(project).runner, clock=clock)
    ran = []
    for now in (0, 10, 59, 60, 100, 120):
        clock.now = now
        ran.append(queue.reconcile())
    assert ran == [True, False, False, True, False, True]
    assert calls == [True, True, True]
    configure(project, "  reconcile: false\n")
    clock.now += 1000
    assert not queue.reconcile()
    assert len(calls) == 3


def feature(project: Project, *titles: str) -> tuple[NodeId, NodeId, tuple[NodeId, ...]]:
    """A feature with done tasks: its review step is ready."""
    (top,) = tasks(project, "Feature")
    kids = create_nodes(project, [NewNode(title=t, parent=top) for t in titles]).created
    for kid in kids:
        set_status(project, kid, Status.DONE)
    step = load_graph(project).review_step(top)
    assert step is not None
    return top, step, kids


def recording(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, NodeId]]:
    started: list[tuple[str, NodeId]] = []
    monkeypatch.setattr(harness.runner, "start", lambda a, n, **_: started.append((a, n)))
    return started


def test_a_ready_review_step_queues_one_feature_review(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    configure(project, "")
    _, step, _ = feature(project, "Parse", "Print")
    harness = Harness(project)
    started = recording(harness, monkeypatch)
    queue = AutoQueue(harness.runner, debounce_s=0)
    for _ in range(3):
        queue.scan()
        queue.pump()
    assert started == [(FEATURE_REVIEWER, step)]


def test_feature_review_off_queues_none(project: Project) -> None:
    configure(project, "automation:\n  feature_review: false\n")
    feature(project, "Parse")
    queue = AutoQueue(Harness(project).runner, debounce_s=0)
    queue.scan()
    assert queue.queued == {}


def test_a_busy_review_step_stays_queued(project: Project, monkeypatch: pytest.MonkeyPatch) -> None:
    configure(project, "")
    _, step, _ = feature(project, "Parse")
    harness = Harness(project)

    def busy(*_: object, **__: object) -> None:
        raise RunnerBusy("busy")

    monkeypatch.setattr(harness.runner, "start", busy)
    queue = AutoQueue(harness.runner, debounce_s=0)
    queue.scan()
    queue.pump()
    assert (FEATURE_REVIEWER, step) in queue.queued


def test_the_review_is_queued_again_once_reconcile_finishes_the_follow_ups(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    configure(project, "")
    top, step, _ = feature(project, "Parse")
    harness = Harness(project)
    started = recording(harness, monkeypatch)
    queue = AutoQueue(harness.runner, debounce_s=0)
    queue.scan()
    queue.pump()
    # The review found a gap: a follow-up task, and the step goes back to do.
    set_status(project, step, Status.IN_PROGRESS)
    (follow_up,) = create_nodes(project, [NewNode(title="Fix", parent=top)]).created
    set_status(project, step, Status.TODO)
    queue.scan()
    queue.pump()
    assert started == [(FEATURE_REVIEWER, step)]
    monkeypatch.setattr(auto, "reconcile", lambda p, **_: set_status(p, follow_up, Status.DONE))
    assert queue.reconcile()
    queue.scan()
    queue.pump()
    assert started == [(FEATURE_REVIEWER, step), (FEATURE_REVIEWER, step)]


# --- feature budgets ---


def spend(harness: Harness, node_id: NodeId, cost: float) -> None:
    run = harness.store.create_run(node_id=node_id, agent="apm-implementer")
    harness.store.finish_run(run.id, "succeeded", cost_usd=cost)


def test_a_feature_over_its_budget_queues_no_automatic_run(project: Project) -> None:
    (task,) = tasks(project, "Parse")
    top = load_graph(project)[task].parent
    assert top is not None
    (fix,) = create_nodes(project, [NewNode(title="Fix", parent=top)]).created
    harness = Harness(project)
    harness.store.add_follow_ups([fix], "proposal")
    harness.review(fix)
    spend(harness, task, 1.5)
    set_override(project, top, {"budget_usd": 1})
    queue = AutoQueue(harness.runner)
    queue.scan()
    assert queue.queued == {}
    assert queue.paused == {top: 1}
    set_override(project, top, {"budget_usd": 2})  # raised above what it cost: runs again
    queue.scan()
    assert set(queue.queued) == {(IMPLEMENTER, fix)}
    assert queue.paused == {}


def test_the_default_budget_drops_a_queued_feature_review(project: Project) -> None:
    configure(project, "")
    _, step, (kid,) = feature(project, "Parse")
    outer = load_graph(project).ancestors(step)[-1]
    harness = Harness(project)
    queue = AutoQueue(harness.runner)
    set_defaults(project, features={"budget_usd": 1})
    queue.scan()
    assert (FEATURE_REVIEWER, step) in queue.queued  # under budget: as before
    spend(harness, kid, 1)  # reaches it
    queue.scan()
    assert queue.queued == {}
    assert queue.paused == {outer: 1}
    set_defaults(project, features={"budget_usd": None})
    queue.scan()
    assert (FEATURE_REVIEWER, step) in queue.queued
    assert queue.paused == {}


def test_a_manual_run_starts_over_budget(project: Project, monkeypatch: pytest.MonkeyPatch) -> None:
    (task,) = tasks(project, "Parse")
    harness = Harness(project)
    spend(harness, task, 5)
    set_defaults(project, features={"budget_usd": 1})
    started: list[tuple[str, NodeId]] = []
    monkeypatch.setattr(harness.runner, "start", lambda a, n, *_, **__: started.append((a, n)))
    queue = AutoQueue(harness.runner)
    queue.scan()
    queue.manual.add([Queued(TASK_REVIEWER, task)])
    queue.manual.pump()
    assert queue.queued == {}
    assert started == [(TASK_REVIEWER, task)]
