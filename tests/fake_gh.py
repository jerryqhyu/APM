"""A stand-in for the `gh` CLI, for the parts of APM that open pull requests.

It answers the REST calls APM makes:

- `gh api -X GET repos/<o>/<r>/pulls ...`: the open pull requests, from FAKE_GH_OPEN (JSON, `[]`
  by default).
- `gh api -X POST repos/<o>/<r>/pulls ...`: a new pull request, `https://github.com/o/r/pull/7`.
  With FAKE_GH_NUMBERED (`FakeGh.numbered`), each one gets its own number from 101 up and is kept
  in FAKE_GH_PRS, open, with its base and head.
- `gh api [--hostname H] repos/<o>/<r>/pulls/<n>`: one pull request, from the JSON file at
  FAKE_GH_PRS (see `FakeGh.add`); 404 if it isn't there.
- `gh api -X PATCH repos/<o>/<r>/pulls/<n> -f base=<branch>`: retargets it in that file; with
  `-f body=<text>`, rewrites its description there.
- `gh api repos/<o>/<r>/pulls/<n>/reviews` and `.../commits/<sha>/check-runs`: that pull request's
  `reviews` and `checks` as `FakeGh.add` (or `FakeGh.review`) put them in the file.
- `gh api --include [-H "If-None-Match: <etag>"] ...`: the same answer after a status line and
  an `Etag` header (a hash of the answer); `304 Not Modified` with no body, exiting 1 as `gh`
  does, when the ETag sent is the answer's.
- FAKE_GH=fail: every call fails the way GitHub refuses a pull request with no changes.

Every call's arguments are appended to FAKE_GH_LOG as one JSON line.
"""

import contextlib
import hashlib
import io
import json
import os
import re
import shutil
import sys
from collections.abc import Sequence
from pathlib import Path

import pytest

NEW_PR = "https://github.com/o/r/pull/7"


def main() -> int:
    args = sys.argv[1:]
    with Path(os.environ["FAKE_GH_LOG"]).open("a") as log:
        log.write(json.dumps(args) + "\n")
    if args[:1] == ["api"] and "--include" in args:
        return _with_headers(args)
    return _answer(args)


def _with_headers(args: list[str]) -> int:
    """`gh api --include`: the answer after its headers, or 304 for the ETag it already has."""
    rest, sent = [], None
    while args:
        arg = args.pop(0)
        if arg == "-H":
            name, _, value = args.pop(0).partition(":")
            if name.strip().lower() == "if-none-match":
                sent = value.strip()
        elif arg != "--include":
            rest.append(arg)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = _answer(rest)
    body = out.getvalue()
    if code != 0:
        print(f"HTTP/2.0 404 Not Found\r\n\r\n{body}", end="")
        return code
    etag = f'"{hashlib.sha256(body.encode()).hexdigest()[:16]}"'
    if sent == etag:
        print(f"HTTP/2.0 304 Not Modified\r\nEtag: {etag}\r\n\r\n", end="")
        print("gh: HTTP 304", file=sys.stderr)
        return 1
    print(f"HTTP/2.0 200 OK\r\nContent-Type: application/json\r\nEtag: {etag}\r\n\r\n", end="")
    print(body, end="")
    return 0


def _answer(args: list[str]) -> int:
    if os.environ.get("FAKE_GH") == "fail":
        refusal = {"message": "Validation Failed", "errors": [{"message": "No commits between"}]}
        print(json.dumps(refusal))
        print("gh: Validation Failed (HTTP 422)", file=sys.stderr)
        return 1
    if (one := _one_pr(args)) is not None:
        return one
    if (extra := _pr_extras(args)) is not None:
        return extra
    if args[:3] == ["api", "-X", "GET"]:
        print(os.environ.get("FAKE_GH_OPEN", "[]"))
        return 0
    if args[:3] == ["api", "-X", "POST"]:
        if os.environ.get("FAKE_GH_NUMBERED"):
            print(json.dumps(_new_numbered_pr(args)))
            return 0
        print(json.dumps({"html_url": NEW_PR, "number": 7}))
        return 0
    print(f"fake gh: unexpected call {args}", file=sys.stderr)
    return 1


def _new_numbered_pr(args: list[str]) -> dict:
    """With FAKE_GH_NUMBERED: a new open pull request numbered from 101 up, kept in FAKE_GH_PRS
    with its head and base, so it can be read and retargeted afterwards.
    """
    fields = dict(a.partition("=")[::2] for a in args if "=" in a and not a.startswith("repos/"))
    repo = args[3].removeprefix("repos/").removesuffix("/pulls")
    store = Path(os.environ["FAKE_GH_PRS"])
    prs = json.loads(store.read_text()) if store.exists() else {}
    number = 101 + sum(1 for pr in prs.values() if pr.get("created"))
    pr = {
        "number": number,
        "html_url": f"https://github.com/{repo}/pull/{number}",
        "state": "open",
        "merged": False,
        "merge_commit_sha": None,
        "base": {"ref": fields.get("base", "")},
        "head": {"ref": fields.get("head", "")},
        "title": fields.get("title", ""),
        "body": fields.get("body", ""),
        "created": True,
    }
    prs[f"repos/{repo}/pulls/{number}"] = pr
    store.write_text(json.dumps(prs))
    return pr


_ONE_PR = re.compile(r"^repos/[^/]+/[^/]+/pulls/\d+$")


def _one_pr(args: list[str]) -> int | None:
    """Answers a call about one pull request (read or retarget); None if it isn't one."""
    if not args or args[0] != "api":
        return None
    rest, method, fields, path = args[1:], "GET", {}, None
    while rest:
        arg = rest.pop(0)
        if arg in ("--hostname", "-X", "-f"):
            value = rest.pop(0)
            if arg == "-X":
                method = value
            elif arg == "-f":
                key, _, field = value.partition("=")
                fields[key] = field
        else:
            path = arg
    if path is None or not _ONE_PR.match(path):
        return None
    store = Path(os.environ.get("FAKE_GH_PRS", "/nonexistent"))
    prs = json.loads(store.read_text()) if store.exists() else {}
    if path not in prs:
        print(json.dumps({"message": "Not Found"}))
        print("gh: Not Found (HTTP 404)", file=sys.stderr)
        return 1
    if method == "PATCH" and "base" in fields:
        prs[path]["base"]["ref"] = fields["base"]
        store.write_text(json.dumps(prs))
    if method == "PATCH" and "body" in fields:
        prs[path]["body"] = fields["body"]
        store.write_text(json.dumps(prs))
    print(json.dumps(prs[path]))
    return 0


_REVIEWS = re.compile(r"^(repos/[^/]+/[^/]+/pulls/\d+)/reviews$")
_CHECKS = re.compile(r"^repos/[^/]+/[^/]+/commits/([^/]+)/check-runs$")


def _pr_extras(args: list[str]) -> int | None:
    """A pull request's reviews, or the check runs on its head commit; None if it isn't either."""
    path = args[-1] if args and args[0] == "api" else ""
    store = Path(os.environ.get("FAKE_GH_PRS", "/nonexistent"))
    prs = json.loads(store.read_text()) if store.exists() else {}
    if match := _REVIEWS.match(path):
        print(json.dumps(prs.get(match[1], {}).get("reviews", [])))
        return 0
    if match := _CHECKS.match(path):
        runs = [
            c
            for pr in prs.values()
            if pr.get("head", {}).get("sha") == match[1]
            for c in pr.get("checks", [])
        ]
        print(json.dumps({"total_count": len(runs), "check_runs": runs}))
        return 0
    return None


class FakeGh:
    """Puts the fake `gh` first on PATH and reads back what it was called with."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self._monkeypatch = monkeypatch
        self.bin = tmp_path / "gh-bin"
        self.bin.mkdir()
        self.log = tmp_path / "gh-calls.jsonl"
        script = self.bin / "gh"
        script.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{__file__}" "$@"\n')
        script.chmod(0o755)
        monkeypatch.setenv("PATH", f"{self.bin}{os.pathsep}{os.environ['PATH']}")
        monkeypatch.setenv("FAKE_GH_LOG", str(self.log))
        self.prs = tmp_path / "gh-prs.json"
        monkeypatch.setenv("FAKE_GH_PRS", str(self.prs))
        monkeypatch.delenv("FAKE_GH", raising=False)
        monkeypatch.delenv("FAKE_GH_OPEN", raising=False)

    def fail(self) -> None:
        self._monkeypatch.setenv("FAKE_GH", "fail")

    def numbered(self) -> None:
        """Each new pull request gets its own number (101, 102, …) and can be read back."""
        self._monkeypatch.setenv("FAKE_GH_NUMBERED", "1")

    def merge(self, number: int, merge_commit: str, repo: str = "o/r") -> None:
        """Marks pull request `number` merged by `merge_commit`, into the base it has now."""
        prs = json.loads(self.prs.read_text())
        prs[f"repos/{repo}/pulls/{number}"] |= {
            "state": "closed",
            "merged": True,
            "merge_commit_sha": merge_commit,
        }
        self.prs.write_text(json.dumps(prs))

    def open_prs(self, *urls: str) -> None:
        self._monkeypatch.setenv("FAKE_GH_OPEN", json.dumps([{"html_url": u} for u in urls]))

    def missing(self, tmp_path: Path) -> None:
        """No `gh` at all: PATH holds only git."""
        only_git = tmp_path / "only-git"
        only_git.mkdir()
        git = shutil.which("git")
        assert git is not None
        (only_git / "git").symlink_to(git)
        self._monkeypatch.setenv("PATH", str(only_git))

    def add(
        self,
        number: int,
        *,
        base: str = "main",
        state: str = "open",
        merged: bool = False,
        merge_commit: str | None = None,
        repo: str = "o/r",
        body: str = "",
    ) -> str:
        """Makes pull request `number` exist, as `gh api .../pulls/<n>` will return it. Returns
        its URL.
        """
        prs = json.loads(self.prs.read_text()) if self.prs.exists() else {}
        url = f"https://github.com/{repo}/pull/{number}"
        prs[f"repos/{repo}/pulls/{number}"] = {
            "number": number,
            "html_url": url,
            "state": state,
            "merged": merged,
            "merge_commit_sha": merge_commit,
            "base": {"ref": base},
            "head": {"sha": f"head{number}"},
            "body": body,
        }
        self.prs.write_text(json.dumps(prs))
        return url

    def review(
        self,
        number: int,
        *,
        reviews: Sequence[dict] = (),
        checks: Sequence[dict] = (),
        repo: str = "o/r",
    ) -> None:
        """Gives pull request `number` reviews (`{"state": "APPROVED", "user": {"login": …}}`)
        and check runs on its head (`{"status": "completed", "conclusion": "success"}`).
        """
        prs = json.loads(self.prs.read_text())
        prs[f"repos/{repo}/pulls/{number}"] |= {"reviews": list(reviews), "checks": list(checks)}
        self.prs.write_text(json.dumps(prs))

    def pr(self, number: int, repo: str = "o/r") -> dict:
        """Pull request `number` as the fake holds it now."""
        return json.loads(self.prs.read_text())[f"repos/{repo}/pulls/{number}"]

    @property
    def calls(self) -> list[list[str]]:
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def field(self, call: list[str], name: str) -> str:
        """The value of `-f <name>=...` in a call."""
        prefix = f"{name}="
        return next(a.removeprefix(prefix) for a in call if a.startswith(prefix))


if __name__ == "__main__":
    sys.exit(main())
