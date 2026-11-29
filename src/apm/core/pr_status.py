"""Where a task's pull request stands on GitHub right now: open, draft, merged or closed, what its
reviewers said, and whether its checks pass. Read with `gh api` (REST), and kept for a while, so the
UI and `apm serve`'s loop can both ask often without asking GitHub each time.

`PrStatuses` asks GitHub with the ETag of its last answer, so a pull request that hasn't changed
comes back as 304 Not Modified, which GitHub doesn't count against its rate limit: watching every
few seconds costs nothing until something changes.
"""

import json
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from apm.core.delivery import GhError, gh, gh_failure, parse_pr_url, run_gh
from apm.core.graph import Graph
from apm.core.model import NodeId, Status

MAX_AGE_S = 10.0
"""How long a status read from GitHub is good for."""

_FAILED = {"failure", "timed_out", "cancelled", "action_required", "startup_failure", "stale"}


@dataclass(frozen=True, slots=True)
class PrStatus:
    url: str
    state: str
    """`open`, `draft`, `merged` or `closed` (without merging)."""
    review: str
    """`approved`, `changes_requested`, or `waiting` for a review."""
    checks: str
    """`passing`, `failing`, `running`, or `none` when the pull request has no checks."""
    checked: float
    """When GitHub was asked, Unix seconds."""


type Getter = Callable[[list[str], str], Any]
"""Reads one GitHub API path (with `gh api`'s host arguments) and returns the parsed JSON."""


def read_pr_status(
    repo_dir: Path, url: str, now: float, get: Getter | None = None
) -> PrStatus | None:
    """Asks GitHub. None if it can't be read: not a GitHub pull request URL, no `gh`, not signed
    in, offline. `get` reads one API path; by default a plain `gh api`.
    """
    ref = parse_pr_url(url)
    if ref is None:
        return None
    read = get or (lambda host_args, path: json.loads(gh(repo_dir, ["api", *host_args, path])))
    try:
        pr = read(ref.host_args, ref.api_path)
        if pr.get("merged") or pr.get("merged_at"):
            return PrStatus(url, "merged", "waiting", "none", now)
        if pr["state"] == "closed":
            return PrStatus(url, "closed", "waiting", "none", now)
        reviews = read(ref.host_args, f"{ref.api_path}/reviews")
        checks = f"repos/{ref.owner}/{ref.repo}/commits/{pr['head']['sha']}/check-runs"
        runs = read(ref.host_args, checks)
    except GhError, ValueError, KeyError, TypeError:
        return None
    state = "draft" if pr.get("draft") else "open"
    return PrStatus(url, state, _review(reviews), _checks(runs.get("check_runs", [])), now)


@dataclass(frozen=True, slots=True)
class Answer:
    """What GitHub last said for one API path, and its ETag."""

    etag: str | None
    body: Any


def conditional_get(
    repo_dir: Path, host_args: list[str], path: str, last: Answer | None
) -> tuple[Answer, bool]:
    """GETs `path` with `gh api`. With `last`, sends its ETag: if nothing changed, GitHub says
    304 Not Modified (free of its rate limit) and `last` is returned. Also says whether GitHub
    sent a new answer. Raises `GhError` if it can't be read.
    """
    args = ["api", "--include", *host_args]
    if last is not None and last.etag:
        args += ["-H", f"If-None-Match: {last.etag}"]
    result = run_gh(repo_dir, [*args, path])
    status, headers, body = split_response(result.stdout)
    if status == 304 and last is not None:
        return last, False
    if result.returncode != 0 or status not in (None, 200):
        failed = subprocess.CompletedProcess(result.args, result.returncode, body, result.stderr)
        raise GhError(f"`gh api` failed: {gh_failure(failed)}")
    return Answer(headers.get("etag"), json.loads(body)), True


def split_response(text: str) -> tuple[int | None, dict[str, str], str]:
    """`gh api --include`'s output → (HTTP status, headers by lowercase name, body). Output
    without a status line is all body, with no status.
    """
    if not text.startswith("HTTP/"):
        return None, {}, text
    for sep in ("\r\n\r\n", "\n\n"):
        head, found, body = text.partition(sep)
        if found:
            break
    else:
        head, body = text, ""
    lines = head.replace("\r\n", "\n").split("\n")
    parts = lines[0].split()
    status = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else None
    headers = {}
    for line in lines[1:]:
        name, colon, value = line.partition(":")
        if colon:
            headers[name.strip().lower()] = value.strip()
    return status, headers, body


def _review(reviews: list[dict[str, Any]]) -> str:
    """Each reviewer's latest say counts; a comment says nothing either way."""
    latest: dict[str, str] = {}
    for review in reviews:
        state = str(review.get("state", "")).upper()
        who = str((review.get("user") or {}).get("login", ""))
        if state in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
            latest[who] = state
    said = set(latest.values())
    if "CHANGES_REQUESTED" in said:
        return "changes_requested"
    return "approved" if "APPROVED" in said else "waiting"


def _checks(runs: list[dict[str, Any]]) -> str:
    if not runs:
        return "none"
    if any(str(r.get("conclusion") or "") in _FAILED for r in runs):
        return "failing"
    if any(r.get("status") != "completed" for r in runs):
        return "running"
    return "passing"


class PrStatuses:
    """The latest status of each pull request asked about, shared by the server and its loop. Safe
    to use from several threads at once.
    """

    def __init__(self, repo_dir: Path, clock: Callable[[], float] = time.time) -> None:
        self.repo_dir = repo_dir
        self.clock = clock
        self._known: dict[str, PrStatus] = {}
        self._answers: dict[tuple[str, ...], Answer] = {}
        """GitHub's last answer for each API path, to ask only for a change next time."""
        self.unchanged = 0
        """How many reads GitHub answered with 304 Not Modified: free of its rate limit."""
        self._lock = threading.Lock()

    def _get(self, host_args: list[str], path: str) -> Any:
        key = (*host_args, path)
        with self._lock:
            last = self._answers.get(key)
        answer, fresh = conditional_get(self.repo_dir, host_args, path, last)
        with self._lock:
            self._answers[key] = answer
            self.unchanged += not fresh
        return answer.body

    def get(self, url: str, max_age: float = MAX_AGE_S) -> PrStatus | None:
        """The status of `url`, from GitHub if what is known is older than `max_age`. When GitHub
        can't be asked, the last known status (or None).
        """
        with self._lock:
            known = self._known.get(url)
        if known is not None and self.clock() - known.checked < max_age:
            return known
        fresh = read_pr_status(self.repo_dir, url, self.clock(), self._get)
        if fresh is None:
            return known
        with self._lock:
            self._known[url] = fresh
        return fresh

    def known(self, url: str) -> PrStatus | None:
        """What is known about `url`, without asking GitHub."""
        with self._lock:
            return self._known.get(url)


def awaiting_merge(graph: Graph) -> dict[NodeId, str]:
    """The tasks whose work is delivered with a pull request and not yet merged: in progress, with a
    pull request on record. Node → pull request URL.
    """
    return {
        node_id: node.delivery.pr
        for node_id, node in graph.nodes.items()
        if node.status is Status.IN_PROGRESS and node.delivery is not None and node.delivery.pr
    }
