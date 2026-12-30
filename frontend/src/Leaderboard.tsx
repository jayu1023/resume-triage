import { useState } from "react";
import { type Candidate, FACTORS, type Job } from "./api";

type Sort = "total" | "relevant_years" | "missing_must" | keyof typeof FACTORS;
const value = (c: Candidate, sort: Sort): number => (sort === "missing_must" ? -(c.missing_must ?? 99) : sort === "total" || sort === "relevant_years" ? c[sort] : c.factors?.[sort]) ?? -1;
const SYMBOL = { met: "✓", partial: "◐", missing: "✕" };

export function Leaderboard({ job, candidates, onOpen }: { job: Job; candidates: Candidate[]; onOpen: (id: string) => void }) {
  const [sort, setSort] = useState<Sort>("total");
  const [minimum, setMinimum] = useState(0);
  const [complete, setComplete] = useState(false);
  const [short, setShort] = useState(false);
  const [picked, setPicked] = useState<string[]>([]);
  const used = Object.keys(FACTORS).filter((f) => candidates.some((c) => c.factors?.[f] !== undefined));
  const rows = candidates.filter((c) => c.total !== undefined && c.total >= minimum && (!complete || !c.missing_must) && (!short || c.shortlisted))
    .sort((a, b) => value(b, sort) - value(a, sort));
  const compared = candidates.filter((c) => picked.includes(c.id) && c.total !== undefined);
  const head = (name: Sort, label: string) => <th aria-sort={sort === name ? "descending" : "none"}><button className="link" onClick={() => setSort(name)}>{label}{sort === name && " ↓"}</button></th>;
  return (
    <section className="card wide">
      <h2>Candidates <small>{rows.length} of {candidates.length}</small></h2>
      <div className="filters">
        <label>Minimum score <input type="number" min={0} max={100} value={minimum} onChange={(e) => setMinimum(+e.target.value)} /></label>
        <label className="check"><input type="checkbox" checked={complete} onChange={(e) => setComplete(e.target.checked)} /> No must-have missing</label>
        <label className="check"><input type="checkbox" checked={short} onChange={(e) => setShort(e.target.checked)} /> Shortlisted only</label>
        <span className="muted">Tick 2 or 3 to compare</span>
      </div>
      {compared.length > 1 && <div className="scroll"><table className="compare"><thead><tr><th>Compare <button onClick={() => setPicked([])}>Clear</button></th>{compared.map((c) => <th key={c.id}>{c.label}</th>)}</tr></thead><tbody>
        <tr><td>Total</td>{compared.map((c) => <td key={c.id}><b>{c.total}</b></td>)}</tr>
        {used.map((f) => <tr key={f}><td>{FACTORS[f]}</td>{compared.map((c) => <td key={c.id}>{c.factors?.[f]}</td>)}</tr>)}
        <tr><td>Relevant / all years</td>{compared.map((c) => <td key={c.id}>{c.relevant_years} / {c.total_years}</td>)}</tr>
        {job.rubric.map((r, i) => <tr key={i}><td>{r.text}</td>{compared.map((c) => { const s = c.requirements?.[i] ?? "missing"; return <td key={c.id}><span className={`pill ${s}`}>{SYMBOL[s]} {s}</span></td>; })}</tr>)}
      </tbody></table></div>}
      {rows.length ? <div className="scroll"><table><thead><tr><th><span className="sr">Compare</span></th><th>Candidate</th>{head("total", "Total")}{used.map((f) => <FactorHead key={f}>{head(f, FACTORS[f])}</FactorHead>)}{head("relevant_years", "Relevant years")}{head("missing_must", "Must-haves missing")}</tr></thead>
        <tbody>{rows.map((c) => (
          <tr key={c.id}><td><input type="checkbox" aria-label={`Compare ${c.label}`} checked={picked.includes(c.id)} disabled={picked.length > 2 && !picked.includes(c.id)}
            onChange={() => setPicked(picked.includes(c.id) ? picked.filter((p) => p !== c.id) : [...picked, c.id])} /></td>
            <td><button className="link" onClick={() => onOpen(c.id)}>{c.label}</button> {c.shortlisted && <span className="pill completed">shortlisted</span>} {!!c.gaps && <span className="pill">career gap</span>}</td>
            <td><b>{c.total}</b></td>{used.map((f) => <td key={f}><meter min={0} max={100} value={c.factors?.[f] ?? 0} aria-label={FACTORS[f]} /> {c.factors?.[f]}</td>)}
            <td>{c.relevant_years}</td><td>{c.missing_must}</td></tr>))}</tbody></table></div>
        : <p className="muted">{candidates.length ? "No scored candidate matches these filters yet." : "Upload resumes to see ranked candidates here."}</p>}
    </section>
  );
}

const FactorHead = ({ children }: { children: React.ReactNode }) => <>{children}</>;
