"""The review card: what to do after a feature review, and what you do from it (answer the
reviewer's questions, add a task for an issue).
"""

import time
from typing import Any

import pytest

from apm.core.feature_review import parse_review, record_review
from apm.core.files import read_body
from apm.core.model import Status
from apm.core.ops import attach_delivery, set_status
from apm.core.project import Project, load_graph
from apm.core.proposals import accept_proposal, reject_proposal
from apm.core.review_next import (
    CardError,
    add_issue_task,
    add_to_section,
    prepare_answers,
    record_answers,
    review_card,
)
from apm.core.store import Store
from tests.conftest import configure
from tests.core.test_feature_review import COMPLETE, GAPS, feature

QUESTIONS = [
    {
        "question": "Stop on a bad line, or skip it?",
        "why": "Decides a criterion.",
        "options": ["Stop", "Skip"],
    },
    {"question": "Checked on Windows?", "why": "Can't be read.", "options": []},
]


def review(project: Project, store: Store, step: str, node: str, data: dict[str, Any]) -> str:
    recorded = record_review(
        project, store, step, parse_review(data), branch="feature/x", sha="a" * 40, feature=node
    )
    assert recorded.record is not None
    return recorded.record.id


def card(project: Project, store: Store, node: str) -> dict[str, Any]:
    found = review_card(project, store, load_graph(project), node)
    assert found is not None
    return found


def test_before_a_review_it_waits_for_the_tasks_then_starts(project: Project) -> None:
    node, step, (first, second) = feature(project, "First", "Second")
    store = Store(project.apm_dir)
    assert review_card(project, store, load_graph(project), first) is None  # a task has none
    now = card(project, store, node)
    assert (now["step"], now["review"], now["next"]["key"]) == (step, None, "waiting")
    assert "runs on its own once every task is done: 2 tasks are left" in now["next"]["text"]
    assert card(project, store, step) == now  # the same card on the step

    set_status(project, first, Status.DONE)
    set_status(project, second, Status.DROPPED)
    assert card(project, store, node)["next"]["key"] == "start"
    configure(project, "automation:\n  feature_review: false\n")
    assert card(project, store, node)["next"]["text"] == "Every task is done: review the feature."


def test_questions_come_first_and_hold_back_the_follow_ups(project: Project) -> None:
    node, step, (write,) = feature(project, "Write")
    set_status(project, write, Status.DONE)
    store = Store(project.apm_dir)
    review(project, store, step, node, {**GAPS, "questions": QUESTIONS})

    now = card(project, store, node)
    assert now["next"]["key"] == "answer"
    assert "The reviewer has 2 questions for you" in now["next"]["text"]
    # Accept follow-ups is on, but the answers may change what is to be built: they wait.
    assert now["proposal"] is not None
    assert now["tasks"] == []
    shown = now["review"]
    assert (shown["complete"], shown["follow_ups"], shown["answered"]) == (False, 1, False)
    assert [q["answer"] for q in shown["questions"]] == [None, None]
    assert "**Questions for you**" in read_body(project.apm_dir, step)


def test_answers_go_to_the_reviewer_and_into_the_feature_s_decisions(project: Project) -> None:
    node, step, _ = feature(project, "Write")
    store = Store(project.apm_dir)
    review_id = review(project, store, step, node, {**GAPS, "questions": QUESTIONS})
    graph = load_graph(project)

    with pytest.raises(CardError, match="answer at least one question"):
        prepare_answers(store, graph, review_id, {0: "  ", 7: "out of range"})
    answers = prepare_answers(store, graph, review_id, {0: "Skip"})
    assert answers.given == {0: "Skip"}
    assert "1. Stop on a bad line, or skip it?\n   Skip" in answers.message
    assert "2. Checked on Windows?\n   No answer: use your judgement." in answers.message
    assert store.get_feature_review(review_id).answers is None  # nothing recorded yet

    record_answers(project, store, answers)
    assert store.get_feature_review(review_id).answers == {"0": "Skip"}
    body = read_body(project.apm_dir, node)
    decisions = body.split("## Decisions", 1)[1].split("## Notes", 1)[0]
    assert "- Stop on a bad line, or skip it? **Skip** (feature review," in decisions
    with pytest.raises(CardError, match="already answered"):
        prepare_answers(store, load_graph(project), review_id, {1: "Yes"})

    now = card(project, store, node)
    assert now["review"]["questions"][0]["answer"] == "Skip"
    assert now["next"]["key"] == "accept"  # then the follow-ups, which still wait


def test_a_newer_review_replaces_the_questions(project: Project) -> None:
    node, step, _ = feature(project, "Write")
    store = Store(project.apm_dir)
    old = review(project, store, step, node, {**GAPS, "questions": QUESTIONS})
    time.sleep(0.01)
    review(project, store, step, node, GAPS)
    with pytest.raises(CardError, match="newer review has replaced"):
        prepare_answers(store, load_graph(project), old, {0: "Skip"})


def test_follow_ups_to_accept_then_to_build(project: Project) -> None:
    configure(project, "automation:\n  accept_follow_ups: false\n")
    node, step, (write,) = feature(project, "Write")
    set_status(project, write, Status.DONE)
    store = Store(project.apm_dir)
    review(project, store, step, node, GAPS)
    now = card(project, store, node)
    assert now["next"]["key"] == "accept"
    assert "proposes a follow-up task" in now["next"]["text"]

    (created,) = accept_proposal(project, store, now["proposal"]["id"]).created
    now = card(project, store, node)
    assert (now["proposal"], now["tasks"]) == (None, [created])
    assert now["next"]["key"] == "build"
    assert now["next"]["text"].startswith("Finish 1 task in this feature, then the review runs")

    set_status(project, created, Status.DONE)  # done, and the review saw none of it yet
    assert card(project, store, node)["next"]["key"] == "rerun"


def test_dismissed_follow_ups_leave_a_rerun(project: Project) -> None:
    configure(project, "automation:\n  accept_follow_ups: false\n")
    node, step, (write,) = feature(project, "Write")
    set_status(project, write, Status.DONE)
    store = Store(project.apm_dir)
    review(project, store, step, node, GAPS)
    reject_proposal(store, card(project, store, node)["proposal"]["id"])
    assert card(project, store, node)["next"]["key"] == "rerun"


def test_an_issue_becomes_a_follow_up_task_once(project: Project) -> None:
    node, step, (write,) = feature(project, "Write")
    set_status(project, write, Status.DONE)
    store = Store(project.apm_dir)
    issue = {
        "severity": "minor",
        "problem": "Errors print a stack trace. Users see Python internals.",
        "where": "cli.py:40",
        "suggestion": "Catch it and print one line.",
    }
    review_id = review(project, store, step, node, {**COMPLETE, "issues": [issue]})
    graph = load_graph(project)
    with pytest.raises(CardError, match="has no issue 2"):
        add_issue_task(project, store, graph, review_id, 1)

    task = add_issue_task(project, store, graph, review_id, 0)
    graph = load_graph(project)
    assert (graph[task].title, graph[task].parent) == ("Errors print a stack trace", node)
    body = read_body(project.apm_dir, task)
    assert "found this (minor) in cli.py:40." in body
    assert "Catch it and print one line." in body
    assert task in store.follow_ups()  # built on its own, like the review's other follow-ups
    with pytest.raises(CardError, match="already in the plan"):
        add_issue_task(project, store, graph, review_id, 0)

    now = card(project, store, node)
    assert now["review"]["issues"][0]["task"] == task
    assert now["tasks"] == [task]
    assert now["next"]["key"] == "build"


def test_a_pass_leads_to_the_pull_request(project: Project) -> None:
    node, step, (write,) = feature(project, "Write")
    set_status(project, write, Status.DONE)
    store = Store(project.apm_dir)
    review(project, store, step, node, COMPLETE)
    set_status(project, step, Status.IN_PROGRESS)
    attach_delivery(project, step, branch="feature/x", commits=["a" * 40])
    now = card(project, store, node)
    assert now["next"] == {
        "key": "open_pr",
        "text": "Complete. Open the pull request from `feature/x`.",
    }

    attach_delivery(project, step, pr="https://github.com/o/r/pull/9")
    now = card(project, store, node)
    assert (now["next"]["key"], now["pr"]) == ("merge", "https://github.com/o/r/pull/9")
    set_status(project, step, Status.DONE)
    assert card(project, store, node)["next"]["key"] == "done"


def test_a_failed_review_and_a_running_one(project: Project) -> None:
    node, step, (write,) = feature(project, "Write")
    set_status(project, write, Status.DONE)
    store = Store(project.apm_dir)
    run = store.create_run(node_id=step, agent="apm-feature-reviewer", prompt="", session_id="s")
    now = card(project, store, node)
    assert (now["running"], now["next"]["key"]) == (run.id, "reviewing")
    store.finish_run(run.id, "failed", error="claude exited 1")
    now = card(project, store, node)
    assert now["failed"] == {"run": run.id, "error": "claude exited 1"}
    assert now["next"]["key"] == "failed"


def test_add_to_section() -> None:
    body = "## Intent\n\nX.\n\n## Notes\n\nN.\n"
    added = add_to_section(body, "Decisions", ["- A"])
    assert added == "## Intent\n\nX.\n\n## Decisions\n\n- A\n\n## Notes\n\nN.\n"
    assert add_to_section(added, "Decisions", ["- B"]) == (
        "## Intent\n\nX.\n\n## Decisions\n\n- A\n- B\n\n## Notes\n\nN.\n"
    )
    assert add_to_section("## Intent\n\nX.\n", "Decisions", ["- A"]) == (
        "## Intent\n\nX.\n\n## Decisions\n\n- A\n"
    )
    assert add_to_section("", "Decisions", ["- A"]) == "## Decisions\n\n- A\n"
    assert add_to_section("## Decisions\n", "Decisions", ["- A"]) == "## Decisions\n\n- A\n"
