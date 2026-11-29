// The feature review card, at the top of a feature's Details and its review step's: the latest
// review's verdict, the one thing to do next, and what you do about it here: answer the
// reviewer's questions, add its follow-up tasks, turn an issue into a task.

import { useEffect, useState } from "react";
import { acceptProposal, addIssueTask, answerReview, openFeaturePr, rejectProposal } from "./api";
import type { DetailActions } from "./Details";
import type {
  Batch,
  FeatureReviewCard,
  FeatureReviewCriterion,
  FeatureReviewIssue,
  FeatureReviewQuestion,
  FeatureReviewView,
  NodeView,
  Proposal,
  ReviewNextKey,
} from "./types";
import { Spinner, StatePill } from "./ui";
import { cx, errorText, stateOf, timeAgo } from "./util";

/** The card's colour: what the step needs from you. */
const TONE: Record<ReviewNextKey, string> = {
  waiting: "state-todo",
  start: "state-ready",
  reviewing: "state-in_progress",
  failed: "state-blocked",
  answer: "state-review",
  accept: "state-review",
  build: "state-in_progress",
  rerun: "state-blocked",
  merge: "state-review",
  open_pr: "state-review",
  done: "state-done",
};

const CRITERION: Record<FeatureReviewCriterion["status"], { mark: string; label: string }> = {
  met: { mark: "✓", label: "Met" },
  partial: { mark: "◐", label: "Partly met" },
  missing: { mark: "✕", label: "Missing" },
  unverified: { mark: "?", label: "Not checked: it can't be checked by reading the code" },
};

export function FeatureReviewSection({
  card,
  here,
  nodes,
  actions,
}: {
  card: FeatureReviewCard;
  /** The node whose Details these are: the feature, or its review step. */
  here: string;
  nodes: NodeView[];
  actions: DetailActions;
}) {
  const review = card.review;
  const byId = new Map(nodes.map((n) => [n.id, n]));
  return (
    <section className={cx("next-step", "review-card", TONE[card.next.key])} aria-label="Feature review">
      <div className="next-head">
        <span className="next-label">Feature review</span>
        {review ? (
          <>
            <span className={cx("verdict", review.complete ? "complete" : "incomplete")}>
              {review.complete ? "Complete" : "Incomplete"}
            </span>
            <span className="review-where">
              <code>{review.branch}</code> at <code>{review.sha.slice(0, 7)}</code> · {timeAgo(review.created)}
            </span>
          </>
        ) : (
          <span className="review-where">Not reviewed yet</span>
        )}
      </div>

      <div className="review-next">
        <span className="review-next-label">Next</span>
        <p>{card.next.text}</p>
      </div>
      <NextActions card={card} here={here} byId={byId} actions={actions} />

      {review && review.questions.length > 0 && (
        <Questions key={review.id} card={card} review={review} running={!!card.running} onSent={actions.refresh} />
      )}
      {card.proposal && <ProposedFollowUps key={card.proposal.id} proposal={card.proposal} actions={actions} />}
      {card.tasks.length > 0 && (
        <div className="review-block">
          <h4>Follow-up tasks ({card.tasks.length})</h4>
          <ul className="review-tasks">
            {card.tasks.map((id) => {
              const node = byId.get(id);
              return (
                node && (
                  <li key={id}>
                    <StatePill node={node} />
                    <button className="link" onClick={() => actions.goTo(id)}>
                      {node.title}
                    </button>
                  </li>
                )
              );
            })}
          </ul>
        </div>
      )}
      {review && <Findings card={card} review={review} actions={actions} />}
      {review?.run_id && (
        <button className="link review-conversation" onClick={() => actions.openRun(review.run_id!)}>
          Open the review conversation
        </button>
      )}
    </section>
  );
}

function NextActions({
  card,
  here,
  byId,
  actions,
}: {
  card: FeatureReviewCard;
  here: string;
  byId: Map<string, NodeView>;
  actions: DetailActions;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const review = () => actions.runAgent("apm-feature-reviewer", card.step);
  const openPr = async () => {
    setBusy(true);
    setError(null);
    try {
      const outcome = await openFeaturePr(card.step);
      if (!outcome.pr) setError(outcome.problem ?? "APM couldn't open it.");
      await actions.refresh();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  };
  const [started, setStarted] = useState<string | null>(null);
  const batch = async (start: () => Promise<Batch>) => {
    setBusy(true);
    setError(null);
    try {
      const done = await start();
      const parts = [
        done.started.length > 0 && `Started ${done.started.length}.`,
        done.waiting.length > 0 && `${done.waiting.length} wait for room under Agents at once.`,
        ...done.skipped.map((s) => `Skipped ${s.title}: ${s.reason}.`),
      ].filter(Boolean);
      setStarted(parts.length ? parts.join(" ") : "Nothing to start.");
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  };
  const buttons = (() => {
    switch (card.next.key) {
      case "start":
        return (
          <button className="primary" onClick={review} title="Claude checks the feature branch against the feature's description">
            Review the feature
          </button>
        );
      case "failed":
      case "rerun":
        return (
          <>
            <button className="primary" onClick={review}>
              Review the feature again
            </button>
            {card.next.key === "rerun" && card.review?.run_id && (
              <button onClick={() => actions.openRun(card.review!.run_id!)} title="Tell it what it got wrong, in its conversation">
                Reply to the reviewer
              </button>
            )}
          </>
        );
      case "reviewing":
        return (
          card.running && (
            <button onClick={() => actions.openRun(card.running!)}>
              <Spinner /> Watch the review
            </button>
          )
        );
      case "merge":
        return (
          card.pr && (
            <a className="button primary" href={card.pr} target="_blank" rel="noreferrer">
              Review pull request #{card.pr.split("/").pop()}
            </a>
          )
        );
      case "open_pr":
        return (
          <button className="primary" onClick={() => void openPr()} disabled={busy}>
            {busy && <Spinner />} Open the pull request
          </button>
        );
      case "build": {
        // What the feature waits on, by what it needs: a task review, a build, or your merge.
        const left = card.waiting_on.map((id) => byId.get(id)).filter((n): n is NodeView => !!n);
        const unreviewed = left.filter((n) => stateOf(n).key === "unreviewed").length;
        const ready = left.filter((n) => ["ready", "stacked"].includes(stateOf(n).key)).length;
        return (
          <>
            {unreviewed > 0 && (
              <button className="primary" onClick={() => void batch(() => actions.reviewTasks(card.feature))} disabled={busy}>
                Review {unreviewed === 1 ? "1 task" : `${unreviewed} tasks`}
              </button>
            )}
            {ready > 0 && (
              <button
                className={cx(unreviewed === 0 && "primary")}
                onClick={() => void batch(() => actions.implementAll(card.feature))}
                disabled={busy}
                title="Claude builds each ready task in its own worktree and opens its pull request"
              >
                Implement {ready === 1 ? "1 ready task" : `${ready} ready tasks`}
              </button>
            )}
            {here !== card.feature && <button onClick={() => actions.goTo(card.feature)}>Go to the feature</button>}
          </>
        );
      }
      case "waiting": {
        const left = card.waiting_on.map((id) => byId.get(id)).filter((n): n is NodeView => !!n);
        return (
          left.length > 0 && (
            <ul className="review-tasks">
              {left.map((node) => (
                <li key={node.id}>
                  <StatePill node={node} />
                  <button className="link" onClick={() => actions.goTo(node.id)}>
                    {node.title}
                  </button>
                </li>
              ))}
            </ul>
          )
        );
      }
      default:
        return null;
    }
  })();
  return (
    <>
      {buttons && <div className="next-actions">{buttons}</div>}
      {started && <p className="hint">{started}</p>}
      {card.failed && <p className="next-warn">It said: {card.failed.error ?? "no reason given"}</p>}
      {error && <p className="form-error">{error}</p>}
    </>
  );
}

/** The reviewer's questions: pick an answer or write one, and send them back to it. */
function Questions({
  card,
  review,
  running,
  onSent,
}: {
  card: FeatureReviewCard;
  review: FeatureReviewView;
  running: boolean;
  onSent: () => Promise<void>;
}) {
  const [answers, setAnswers] = useState<Record<number, string>>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const count = Object.values(answers).filter((a) => a.trim()).length;

  if (review.answered) {
    return (
      <div className="review-block">
        <h4>Your answers</h4>
        <ol className="review-questions answered">
          {review.questions.map((q, i) => (
            <li key={i}>
              <p className="question-text">{q.question}</p>
              <p className="question-answer">{q.answer ?? <em>No answer: left to the reviewer.</em>}</p>
            </li>
          ))}
        </ol>
        <p className="hint">
          {running && <Spinner />}
          {running
            ? "Claude is reviewing the feature again with your answers."
            : "They are in the feature's Decisions, where every later review reads them."}
        </p>
      </div>
    );
  }

  const send = async () => {
    setBusy(true);
    setError(null);
    try {
      await answerReview(card.step, review.id, answers);
      await onSent();
    } catch (err) {
      setError(errorText(err));
      setBusy(false);
    }
  };
  return (
    <div className="review-block">
      <h4>
        {review.questions.length === 1 ? "A question for you" : `${review.questions.length} questions for you`}
      </h4>
      <ol className="review-questions">
        {review.questions.map((q, i) => (
          <Question
            key={i}
            question={q}
            value={answers[i] ?? ""}
            onChange={(value) => setAnswers((all) => ({ ...all, [i]: value }))}
          />
        ))}
      </ol>
      <div className="next-actions">
        <button className="primary" onClick={() => void send()} disabled={busy || count === 0 || running}>
          {busy && <Spinner />} Send {count > 1 ? `${count} answers` : "answer"} to the reviewer
        </button>
        <span className="hint">
          {count < review.questions.length && count > 0
            ? "The ones you skip are left to its judgement. "
            : ""}
          Your answers also go into the feature's Decisions.
        </span>
      </div>
      {error && <p className="form-error">{error}</p>}
    </div>
  );
}

function Question({
  question,
  value,
  onChange,
}: {
  question: FeatureReviewQuestion;
  value: string;
  onChange: (value: string) => void;
}) {
  const picked = question.options.includes(value);
  return (
    <li>
      <p className="question-text">{question.question}</p>
      {question.why && <p className="question-why">{question.why}</p>}
      {question.options.length > 0 && (
        <div className="choices" role="radiogroup" aria-label={question.question}>
          {question.options.map((option) => (
            <button
              key={option}
              type="button"
              role="radio"
              aria-checked={value === option}
              className={cx("choice", value === option && "on")}
              onClick={() => onChange(value === option ? "" : option)}
            >
              {option}
            </button>
          ))}
        </div>
      )}
      <input
        className="question-input"
        value={picked ? "" : value}
        placeholder={question.options.length ? "Or write your own answer…" : "Your answer…"}
        onChange={(e) => onChange(e.target.value)}
      />
    </li>
  );
}

/** The follow-up tasks the review proposes, while they wait for you: tick the ones to add. */
function ProposedFollowUps({ proposal, actions }: { proposal: Proposal; actions: DetailActions }) {
  const children = proposal.data.children;
  const [kept, setKept] = useState<Set<string>>(() => new Set(children.map((c) => c.key)));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => setKept(new Set(children.map((c) => c.key))), [children]);

  const act = async (change: () => Promise<unknown>) => {
    setBusy(true);
    setError(null);
    try {
      await change();
      await actions.refresh();
    } catch (err) {
      setError(errorText(err));
      setBusy(false);
    }
  };
  const add = () =>
    act(() => {
      if (kept.size === children.length) return acceptProposal(proposal.id);
      // A dependency on a task you left out goes with it.
      const chosen = children
        .filter((c) => kept.has(c.key))
        .map((c) => ({ ...c, depends_on_keys: c.depends_on_keys.filter((k) => kept.has(k)) }));
      return acceptProposal(proposal.id, chosen);
    });
  const toggle = (key: string) =>
    setKept((all) => {
      const next = new Set(all);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  return (
    <div className="review-block">
      <h4>Proposed follow-up tasks ({children.length})</h4>
      <ul className="follow-ups">
        {children.map((child) => (
          <li key={child.key}>
            <label>
              <input type="checkbox" checked={kept.has(child.key)} onChange={() => toggle(child.key)} />
              <span className="follow-up-title">{child.title}</span>
            </label>
            {child.intent && <p className="follow-up-intent">{child.intent}</p>}
            {child.acceptance.length > 0 && (
              <ul className="follow-up-criteria">
                {child.acceptance.map((a, i) => (
                  <li key={i}>{a}</li>
                ))}
              </ul>
            )}
          </li>
        ))}
      </ul>
      <div className="next-actions">
        <button className="primary" onClick={() => void add()} disabled={busy || kept.size === 0}>
          {busy && <Spinner />} Add {kept.size === 1 ? "1 task" : `${kept.size} tasks`} to the feature
        </button>
        <button onClick={() => actions.review(proposal)} disabled={busy} title="Edit their descriptions before adding them">
          Edit first…
        </button>
        <button onClick={() => void act(() => rejectProposal(proposal.id))} disabled={busy}>
          Dismiss
        </button>
      </div>
      {error && <p className="form-error">{error}</p>}
    </div>
  );
}

/** What the review found: its summary, every criterion, and the issues, each one a task away. */
function Findings({ card, review, actions }: { card: FeatureReviewCard; review: FeatureReviewView; actions: DetailActions }) {
  const met = review.criteria.filter((c) => c.status === "met").length;
  return (
    <div className="review-block findings">
      {review.summary && <p className="review-summary">{review.summary}</p>}
      {review.criteria.length > 0 && (
        <details open={!review.complete}>
          <summary>
            Acceptance criteria: {met} of {review.criteria.length} met
          </summary>
          <ul className="criteria">
            {review.criteria.map((c, i) => (
              <li key={i} className={`criterion-${c.status}`}>
                <span className="criterion-mark" title={CRITERION[c.status].label} aria-label={CRITERION[c.status].label}>
                  {CRITERION[c.status].mark}
                </span>
                <span>
                  {c.criterion}
                  {c.evidence && <span className="criterion-evidence">{c.evidence}</span>}
                </span>
              </li>
            ))}
          </ul>
        </details>
      )}
      {review.issues.length > 0 && (
        <details open>
          <summary>Issues ({review.issues.length})</summary>
          <ul className="review-issues">
            {review.issues.map((issue, i) => (
              <Issue key={i} card={card} review={review} issue={issue} index={i} actions={actions} />
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}

function Issue({
  card,
  review,
  issue,
  index,
  actions,
}: {
  card: FeatureReviewCard;
  review: FeatureReviewView;
  issue: FeatureReviewIssue;
  index: number;
  actions: DetailActions;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const add = async () => {
    setBusy(true);
    setError(null);
    try {
      await addIssueTask(card.step, review.id, index);
      await actions.refresh();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  };
  return (
    <li>
      <span className={cx("severity", issue.severity)}>{issue.severity}</span>
      <div className="issue-text">
        <p>
          {issue.problem}
          {issue.where && <span className="issue-where"> ({issue.where})</span>}
        </p>
        {issue.suggestion && <p className="issue-suggestion">{issue.suggestion}</p>}
        {error && <p className="form-error">{error}</p>}
      </div>
      {issue.task ? (
        <button className="link" onClick={() => actions.goTo(issue.task!)}>
          Task added →
        </button>
      ) : (
        <button onClick={() => void add()} disabled={busy} title="Add a task to the feature for this issue">
          {busy && <Spinner />} Add as task
        </button>
      )}
    </li>
  );
}
