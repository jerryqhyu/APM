// The Costs tab: the whole plan's cost per feature, per agent and per day.

import { useCallback, useEffect, useState, type ReactNode } from "react";
import { getCosts } from "./api";
import { useLiveEvents } from "./live";
import type { PlanCosts } from "./types";
import { errorText, money } from "./util";

type Row = { key: string; label: ReactNode; total: number };

function CostTable({ title, rows }: { title: string; rows: Row[] }) {
  return (
    <section className="node-list">
      <h3>{title}</h3>
      {rows.length === 0 ? (
        <p className="hint">Nothing yet.</p>
      ) : (
        <table>
          <tbody>
            {rows.map((row) => (
              <tr key={row.key}>
                <td>{row.label}</td>
                <td>{money(row.total)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  );
}

/** Fetches /api/costs while shown, and again whenever a run finishes. */
export function CostsPanel({ shown, onSelect }: { shown: boolean; onSelect: (id: string) => void }) {
  const [costs, setCosts] = useState<PlanCosts | null>(null);
  const [error, setError] = useState<string | null>(null);
  const load = useCallback(() => {
    getCosts().then(
      (next) => {
        setCosts(next);
        setError(null);
      },
      (err) => setError(errorText(err)),
    );
  }, []);
  useEffect(() => {
    if (shown) load();
  }, [shown, load]);
  useLiveEvents((event) => {
    if (shown && event.type === "run.finished") load();
  });

  const features = (costs?.by_feature ?? []).map((f) => ({
    key: f.id,
    total: f.total,
    label: (
      <button className="link" onClick={() => onSelect(f.id)}>
        {f.title}
      </button>
    ),
  }));
  const agents = Object.entries(costs?.by_agent ?? {}).map(([agent, total]) => ({ key: agent, label: agent, total }));
  const days = (costs?.by_day ?? []).map((d) => ({ key: d.day, label: d.day, total: d.total }));
  return (
    <article className="details">
      <h2 className="headline">Total {costs ? money(costs.total) : ""}</h2>
      {error && <p className="form-error">{error}</p>}
      {!costs && !error && <p className="hint">Loading…</p>}
      {costs && (
        <>
          <CostTable title="By feature" rows={features} />
          <CostTable title="By agent" rows={agents} />
          <CostTable title="By day" rows={days} />
        </>
      )}
    </article>
  );
}
