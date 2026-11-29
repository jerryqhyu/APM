"""The review card through the API: a review that asks questions, your answers, and the next
review that takes them.
"""

import time
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from apm.core.files import read_body
from apm.core.store import Store
from apm.server.app import create_app
from tests.conftest import CodeRepo, configure
from tests.core.test_feature_review import built
from tests.fake_gh import FakeGh
from tests.runner.fake import FakeClaude
from tests.server.test_app import AUTH, BASE, TOKEN, wait_for_runs


def card_when(client: TestClient, node: str, key: str, timeout: float = 10.0) -> dict[str, Any]:
    """The node's review card, once its next step is `key`: APM records a verdict, then acts."""
    deadline = time.monotonic() + timeout
    while True:
        card = client.get(f"/api/nodes/{node}").json()["feature_review"]
        if card["next"]["key"] == key or time.monotonic() > deadline:
            return card
        time.sleep(0.05)


@pytest.fixture
def client(code_repo: CodeRepo, fake_claude: FakeClaude, fake_gh: FakeGh) -> Iterator[TestClient]:
    # Nothing on its own: the test starts every run.
    configure(
        code_repo.project,
        "automation:\n  task_review: false\n  feature_review: false\n"
        "  implement_follow_ups: false\n",
    )
    app = create_app(code_repo.project, TOKEN, static_dir=None)
    with TestClient(app, base_url=BASE, headers=AUTH) as test_client:
        yield test_client


def test_answer_the_reviewer_from_the_card(
    client: TestClient, code_repo: CodeRepo, fake_claude: FakeClaude
) -> None:
    project = code_repo.project
    feature, step, _, _ = built(code_repo, project, "Write")
    before = client.get(f"/api/nodes/{feature}").json()["feature_review"]
    assert (before["step"], before["next"]["key"]) == (step, "start")

    fake_claude.mode("review-questions")
    started = client.post("/api/runs", json={"agent": "apm-feature-reviewer", "node_id": feature})
    assert started.status_code == 201
    wait_for_runs(client)
    card = card_when(client, feature, "answer")
    assert card["next"]["key"] == "answer"
    review = card["review"]
    assert [q["options"] for q in review["questions"]] == [["Stop", "Skip it"], []]
    assert card["proposal"] is not None  # the follow-up waits for the answers
    assert client.get(f"/api/nodes/{step}").json()["feature_review"] == card

    url = f"/api/nodes/{feature}/feature-review"
    bad = client.post(f"{url}/answers", json={"review": review["id"], "answers": {}})
    assert (bad.status_code, bad.json()["error"]) == (409, "answer at least one question")
    sent = client.post(f"{url}/answers", json={"review": review["id"], "answers": {"0": "Skip it"}})
    assert sent.status_code == 201
    assert sent.json()["run"]["parent_run"] == review["run_id"]  # the same conversation, resumed
    wait_for_runs(client)

    asked = next(c for c in fake_claude.calls if c["prompt"].startswith("I answered"))
    assert asked["agent"] == "apm-feature-reviewer"
    assert "1. Should a bad line stop the import, or be skipped?\n   Skip it" in asked["prompt"]
    assert "**Skip it**" in read_body(project.apm_dir, feature).split("## Decisions", 1)[1]

    card = card_when(client, feature, "merge")  # once APM has opened the pull request
    assert card["review"]["id"] != review["id"]
    assert (card["review"]["complete"], card["review"]["questions"]) == (True, [])
    assert card["proposal"] is None  # the first turn's follow-up was replaced
    assert card["pr"] == "https://github.com/o/r/pull/7"


def test_an_issue_becomes_a_task_from_the_card(
    client: TestClient, code_repo: CodeRepo, fake_claude: FakeClaude
) -> None:
    feature, _, _, _ = built(code_repo, code_repo.project, "Write")
    fake_claude.mode("review-gaps")
    client.post("/api/runs", json={"agent": "apm-feature-reviewer", "node_id": feature})
    wait_for_runs(client)
    review = client.get(f"/api/nodes/{feature}").json()["feature_review"]["review"]

    url = f"/api/nodes/{feature}/feature-review/issues/0/task"
    added = client.post(url, json={"review": review["id"]})
    assert added.status_code == 201
    task = added.json()
    assert (task["title"], task["parent"]) == ("No error handling", feature)
    again = client.post(url, json={"review": review["id"]})
    assert again.status_code == 409
    issue = client.get(f"/api/nodes/{feature}").json()["feature_review"]["review"]["issues"][0]
    assert issue["task"] == task["id"]

    assert client.post("/api/nodes/nope/feature-review/pr").status_code == 404
    lonely = client.post("/api/nodes", json={"title": "Alone"}).json()
    no_card = client.post(f"/api/nodes/{lonely['id']}/feature-review/pr")
    assert (no_card.status_code, no_card.json()["error"]) == (
        409,
        "this node has no feature review",
    )


def test_answers_to_a_review_with_no_conversation_are_only_recorded(
    client: TestClient, code_repo: CodeRepo
) -> None:
    project = code_repo.project
    feature, step, _, _ = built(code_repo, project, "Write")
    store = Store(project.apm_dir)
    question = {"question": "Keep the old flag?", "why": "", "options": ["Yes", "No"]}
    data = {"verdict": "incomplete", "complete": False, "questions": [question]}
    record = store.add_feature_review(
        node_id=step, feature=feature, branch="feature/x", sha="a" * 40, data=data
    )
    url = f"/api/nodes/{step}/feature-review/answers"
    sent = client.post(url, json={"review": record.id, "answers": {"0": "No"}})
    assert (sent.status_code, sent.json()) == (201, {"run": None})
    assert client.get("/api/runs").json() == []
    assert "Keep the old flag? **No**" in read_body(project.apm_dir, feature)
    card = client.get(f"/api/nodes/{feature}").json()["feature_review"]
    assert card["review"]["questions"][0]["answer"] == "No"
    assert card["next"]["key"] == "rerun"
