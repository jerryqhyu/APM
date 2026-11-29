"""After a feature review: where the feature stands and the one thing to do next, for the review
card at the top of the feature's Details (and its review step's). Also what you do from the card:
answer the reviewer's questions, and add a task for an issue it found.
"""

import re
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Any, Literal

from apm.core.config import read_config
from apm.core.errors import ApmError
from apm.core.feature_review import AGENT, review_subject
from apm.core.files import read_body, render_body
from apm.core.graph import Graph
from apm.core.ids import handle
from apm.core.model import NodeId, Status
from apm.core.ops import NewNode, create_nodes, edit_body
from apm.core.project import Project
from apm.core.store import FeatureReviewRecord, Run, Store

type NextKey = Literal[
    "waiting",  # its tasks aren't all done: the review waits for them
    "start",  # every task is done: the review can run
    "reviewing",  # a review is running
    "failed",  # the last review failed before it said anything
    "answer",  # the reviewer asked you questions
    "accept",  # the reviewer proposed follow-up tasks
    "build",  # tasks the feature waits on aren't done yet
    "rerun",  # incomplete, and nothing is being done about it
    "merge",  # complete: its pull request waits for you
    "open_pr",  # complete, but no pull request was opened
    "done",  # complete and where it belongs
]

DECISIONS = "Decisions"
TITLE_LIMIT = 90


class CardError(ApmError, ValueError):
    """An answer or a task the card can't take: the review moved on, or the input is empty."""

    http_status = 409


@dataclass(frozen=True, slots=True)
class Next:
    key: NextKey
    text: str


def review_card(
    project: Project, store: Store, graph: Graph, node_id: NodeId
) -> dict[str, Any] | None:
    """The review card for a feature with a review step, or for the step itself: the latest review
    (if any), its follow-up tasks, and what to do next. None for any other node.
    """
    feature, step = review_subject(graph, node_id)
    if step is None or graph.is_leaf(feature):
        return None
    record = store.latest_feature_review(step)
    runs = [r for r in store.list_runs(node_id=step, limit=50) if r.agent == AGENT]
    running = next((r for r in runs if r.status == "running"), None)
    failed = _failed_since(runs, record)
    tasks = follow_up_tasks(store, graph, record) if record is not None else []
    proposal = None
    if record is not None and record.proposal_id:
        pending = store.get_proposal(record.proposal_id)
        proposal = asdict(pending) if pending.status == "pending" else None
    delivery = graph[step].delivery
    return {
        "feature": feature,
        "step": step,
        "review": _review_view(graph, record) if record is not None else None,
        "running": running.id if running is not None else None,
        "failed": {"run": failed.id, "error": failed.error} if failed is not None else None,
        "proposal": proposal,
        "tasks": tasks,
        "waiting_on": list(graph.states[step].waiting_on),
        "pr": delivery.pr if delivery is not None else None,
        "next": asdict(
            next_step(
                project, graph, step, record, running=running, failed=failed, pending=bool(proposal)
            )
        ),
    }


def next_step(
    project: Project,
    graph: Graph,
    step: NodeId,
    record: FeatureReviewRecord | None,
    *,
    running: Run | None = None,
    failed: Run | None = None,
    pending: bool = False,
) -> Next:
    """`pending`: the review's follow-ups wait for you to accept them."""
    automation = read_config(project.apm_dir).automation
    status = graph[step].status
    waiting = graph.states[step].waiting_on
    if running is not None:
        return Next("reviewing", "Claude is reviewing the feature against its description.")
    if record is not None and not record.answers and record.data.get("questions"):
        count = len(record.data["questions"])
        asks = "a question" if count == 1 else f"{count} questions"
        return Next(
            "answer",
            f"The reviewer has {asks} for you. Answer, and it reviews the feature again with"
            " your answers.",
        )
    if failed is not None:
        return Next("failed", "The last review failed before it reached a verdict.")
    if record is not None and pending:
        count = len(record.data.get("follow_ups", []))
        tasks_word = "a follow-up task" if count == 1 else f"{count} follow-up tasks"
        return Next(
            "accept",
            f"The review proposes {tasks_word} for the gaps it found. Add them to the feature,"
            " or leave out what you don't want.",
        )
    if record is None:
        if status is Status.DONE:
            return Next("done", "Done.")
        if waiting:
            count = len(waiting)
            left = "1 task is" if count == 1 else f"{count} tasks are"
            when = "runs on its own" if automation.feature_review else "can run"
            return Next("waiting", f"The review {when} once every task is done: {left} left.")
        if automation.feature_review:
            return Next("start", "Every task is done: the review starts on its own in a moment.")
        return Next("start", "Every task is done: review the feature.")
    if waiting:
        count = len(waiting)
        left = "1 task" if count == 1 else f"{count} tasks"
        then = (
            "the review runs again on its own"
            if automation.feature_review
            else "review the feature again"
        )
        how = (
            " Claude builds follow-ups once their task review passes; you merge their pull"
            " requests."
            if automation.implement_follow_ups
            else ""
        )
        return Next("build", f"Finish {left} in this feature, then {then}.{how}")
    if not record.data.get("complete"):
        return Next(
            "rerun",
            "The review found gaps and nothing is being done about them yet: add a task for an"
            " issue below, or tell the reviewer what it got wrong, then review the feature again.",
        )
    if status is Status.DONE:
        return Next("done", "Complete, and merged where it belongs.")
    if (delivery := graph[step].delivery) is not None and delivery.pr:
        return Next(
            "merge",
            "Complete. Review and merge the feature's pull request: APM marks the feature done"
            " once it merges.",
        )
    return Next("open_pr", f"Complete. Open the pull request from `{record.branch}`.")


def follow_up_tasks(store: Store, graph: Graph, record: FeatureReviewRecord) -> list[NodeId]:
    """The tasks a review added to the plan: its accepted follow-ups, and the tasks you added for
    its issues. In the order they were made; deleted ones are left out.
    """
    made: list[NodeId] = []
    if record.proposal_id and (acceptance := store.acceptance(record.proposal_id)) is not None:
        made += acceptance.created
    made += (record.added or {}).values()
    return [n for n in dict.fromkeys(made) if n in graph.nodes]


@dataclass(frozen=True, slots=True)
class Answers:
    """Your answers to a review's questions, checked, and the message that sends them."""

    record: FeatureReviewRecord
    given: dict[int, str]
    """Question number (from 0) → answer, for the questions you answered."""
    message: str


def prepare_answers(store: Store, graph: Graph, review_id: str, answers: dict[int, str]) -> Answers:
    """Checks your answers to a review's questions and writes the message for the reviewer.
    Records nothing: `record_answers` does, once the message is on its way.
    """
    record = store.get_feature_review(review_id)
    questions = record.data.get("questions") or []
    latest = store.latest_feature_review(record.node_id)
    if latest is None or latest.id != record.id:
        raise CardError("a newer review has replaced this one: answer its questions instead")
    if record.answers:
        raise CardError("these questions are already answered")
    given = {
        i: text.strip() for i, text in answers.items() if 0 <= i < len(questions) and text.strip()
    }
    if not given:
        raise CardError("answer at least one question")
    numbered = []
    for i, question in enumerate(questions):
        answer = given.get(i) or "No answer: use your judgement."
        numbered += [f"{i + 1}. {question['question'].strip()}", f"   {answer}"]
    message = [
        "I answered your questions:",
        "",
        *numbered,
        "",
        "APM keeps the answers in the feature's description, under Decisions. Review the feature"
        " again with them, and return your whole review.",
    ]
    if made := follow_up_tasks(store, graph, record):
        listed = [f'- {handle(n)} "{graph[n].title}"' for n in made]
        message += [
            "",
            "These follow-up tasks are already in the plan: propose only what they don't cover.",
            *listed,
        ]
    return Answers(record, given, "\n".join(message))


def record_answers(project: Project, store: Store, answers: Answers) -> None:
    """Stores your answers on the review, and adds them to the feature's `## Decisions`."""
    record = answers.record
    store.set_feature_review_answers(record.id, {str(i): a for i, a in answers.given.items()})
    questions = record.data.get("questions") or []
    day = datetime.now(UTC).date().isoformat()
    lines = [
        f"- {questions[i]['question'].strip()} **{a}** (feature review, {day})"
        for i, a in sorted(answers.given.items())
    ]
    body = read_body(project.apm_dir, record.feature)
    edit_body(project, record.feature, add_to_section(body, DECISIONS, lines))


def add_issue_task(
    project: Project, store: Store, graph: Graph, review_id: str, issue: int
) -> NodeId:
    """Adds a task to the feature for one of the review's issues, and remembers it on the review
    as one of its follow-ups (so automation builds it, as it does the others).
    """
    record = store.get_feature_review(review_id)
    issues = record.data.get("issues") or []
    if not 0 <= issue < len(issues):
        raise CardError(f"the review has no issue {issue + 1}")
    if (record.added or {}).get(str(issue)) in graph.nodes:
        raise CardError("a task for this issue is already in the plan")
    found = issues[issue]
    problem = " ".join(str(found.get("problem", "")).split())
    where = str(found.get("where", "")).strip()
    context = (
        f"The feature review of `{record.branch}` at `{record.sha[:7]}` found this"
        f" ({found.get('severity', 'minor')})" + (f" in {where}." if where else ".")
    )
    body = render_body(
        intent=problem, context=context, approach=str(found.get("suggestion", "")).strip()
    )
    created = create_nodes(
        project, [NewNode(title=_title(problem), parent=record.feature, body=body)]
    ).created[0]
    store.add_feature_review_task(review_id, issue, created)
    store.add_follow_ups([created], f"review:{review_id}")
    return created


def add_to_section(body: str, title: str, lines: list[str]) -> str:
    """`body` with `lines` added at the end of its `## <title>` section. If it has none, the
    section goes before `## Notes`, or at the end.
    """
    text = body.rstrip("\n").split("\n") if body.strip() else []
    heading = f"## {title}"
    start = next((i for i, t in enumerate(text) if t.strip() == heading), None)
    if start is None:
        notes = next((i for i, t in enumerate(text) if t.strip() == "## Notes"), len(text))
        before, after = text[:notes], text[notes:]
        while before and not before[-1].strip():
            before.pop()
        new = [*before, *([""] if before else []), heading, "", *lines]
        return "\n".join([*new, *(["", *after] if after else [])]) + "\n"
    end = next((i for i in range(start + 1, len(text)) if text[i].startswith("## ")), len(text))
    section = text[start:end]
    while section and not section[-1].strip():
        section.pop()
    filler = [""] if len(section) == 1 else []
    rest = ["", *text[end:]] if end < len(text) else []
    return "\n".join([*text[:start], *section, *filler, *lines, *rest]) + "\n"


def _title(problem: str) -> str:
    first = re.split(r"(?<=[.!?])\s", problem, maxsplit=1)[0].rstrip(".")
    return first if len(first) <= TITLE_LIMIT else first[: TITLE_LIMIT - 1].rstrip() + "…"


def _review_view(graph: Graph, record: FeatureReviewRecord) -> dict[str, Any]:
    data = record.data
    answers = record.answers or {}
    added = record.added or {}
    return {
        "id": record.id,
        "run_id": record.run_id,
        "branch": record.branch,
        "sha": record.sha,
        "created": record.created,
        "complete": bool(data.get("complete")),
        "verdict": data.get("verdict"),
        "summary": data.get("summary", ""),
        "criteria": data.get("criteria", []),
        "issues": [
            {**issue, "task": added[str(i)] if added.get(str(i)) in graph.nodes else None}
            for i, issue in enumerate(data.get("issues", []))
        ],
        "questions": [
            {**q, "answer": answers.get(str(i))} for i, q in enumerate(data.get("questions", []))
        ],
        "answered": bool(answers),
        "follow_ups": len(data.get("follow_ups", [])),
    }


def _failed_since(runs: list[Run], record: FeatureReviewRecord | None) -> Run | None:
    """The latest review run, if it failed after the latest review was recorded."""
    latest = max(runs, key=lambda r: r.started, default=None)
    if latest is None or latest.status != "failed":
        return None
    if record is not None and record.created >= latest.started:
        return None
    return latest
