"""Follow-ups and the feature review, with a fake `claude`, real git and a fake `gh`: a review
with gaps adds no tasks, and follow-ups already in the plan are built on their own.
"""

import pytest

from apm.core.model import NodeId, Status
from apm.core.ops import NewNode, create_nodes
from apm.core.project import Project, load_graph
from apm.runner.auto import IMPLEMENTER, TASK_REVIEWER, AutoQueue
from apm.runner.runner import FEATURE_REVIEWER
from tests.conftest import CodeRepo, configure
from tests.core.test_feature_review import built
from tests.fake_gh import FakeGh
from tests.runner.fake import FakeClaude
from tests.runner.test_auto import feature, recording
from tests.runner.test_runner import Harness

# --- each switch stops only its own step ---


def passing_follow_up(project: Project, harness: Harness) -> tuple[NodeId, NodeId]:
    """A follow-up and an ordinary task, both with a passing task review."""
    top, _, _ = feature(project, "Parse")
    other, fix = create_nodes(
        project, [NewNode(title="Other", parent=top), NewNode(title="Fix", parent=top)]
    ).created
    harness.store.add_follow_ups([fix], "proposal")
    harness.review(other)
    harness.review(fix)
    return other, fix


def test_only_a_passing_follow_up_is_queued_for_the_implementer(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = Harness(project)
    other, fix = passing_follow_up(project, harness)
    parent = load_graph(project)[fix].parent
    (unreviewed,) = create_nodes(project, [NewNode(title="Later", parent=parent)]).created
    harness.store.add_follow_ups([unreviewed], "proposal")
    started = recording(harness, monkeypatch)
    queue = AutoQueue(harness.runner, debounce_s=0)
    queue.scan()
    queue.pump()
    assert (IMPLEMENTER, fix) in started
    assert (IMPLEMENTER, other) not in started  # passing, but not a follow-up
    assert (IMPLEMENTER, unreviewed) not in started  # a follow-up with no passing review
    assert (TASK_REVIEWER, unreviewed) in started


def test_implement_follow_ups_off_stops_only_the_implementer(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    configure(project, "automation:\n  implement_follow_ups: false\n")
    harness = Harness(project)
    _, fix = passing_follow_up(project, harness)
    parent = load_graph(project)[fix].parent
    (fresh,) = create_nodes(project, [NewNode(title="Fresh", parent=parent)]).created
    started = recording(harness, monkeypatch)
    queue = AutoQueue(harness.runner, debounce_s=0)
    queue.scan()
    queue.pump()
    assert (IMPLEMENTER, fix) not in started
    assert (TASK_REVIEWER, fresh) in started  # task reviews go on


async def test_a_review_with_gaps_adds_no_tasks(
    code_repo: CodeRepo, fake_claude: FakeClaude, fake_gh: FakeGh
) -> None:
    project = code_repo.project
    _, step, _, _ = built(code_repo, project, "Write")
    harness = Harness(project)
    nodes = set(load_graph(project).nodes)
    fake_claude.mode("review-gaps")
    queue = AutoQueue(harness.runner, debounce_s=0)
    queue.scan()
    queue.pump()
    await harness.settle()
    assert [(r.agent, r.node_id) for r in harness.store.list_runs()] == [(FEATURE_REVIEWER, step)]
    assert harness.store.list_proposals() == []
    assert harness.store.follow_ups() == set()
    assert set(load_graph(project).nodes) == nodes
    assert load_graph(project)[step].status is Status.TODO  # the verdict still moved the step
