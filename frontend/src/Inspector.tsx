import { useCallback, useEffect, useRef, useState } from "react";
import { call, type Cite, type Detail, FACTORS } from "./api";

export function Inspector({ id, recruiterKey, onBack, onError }: { id: string; recruiterKey: string; onBack: () => void; onError: (m: string) => void }) {
  const [data, setData] = useState<Detail | null>(null);
  const [cite, setCite] = useState<Cite | null>(null);
  const [identity, setIdentity] = useState<{ filename: string; identity: Record<string, string[]> } | null>(null);
  const page = useRef<HTMLDivElement>(null);
  const attempt = useCallback((work: Promise<unknown>) => work.then(() => onError(""), (e: Error) => onError(e.message)), [onError]);
  const load = useCallback(() => attempt(call<Detail>("GET", `/candidates/${id}`).then(setData)), [attempt, id]);
  useEffect(() => { load(); }, [load]);
  useEffect(() => { if (cite) page.current?.querySelector(`[data-block="${CSS.escape(cite.block)}"]`)?.scrollIntoView({ block: "center", behavior: "smooth" }); }, [cite]);
  if (!data) return <p className="card">Loading…</p>;
  const card = data.scorecard, found = data.extraction;
  const where = (c: Cite) => { const b = data.blocks.find((x) => x.id === c.block); return b ? `${b.page ? `page ${b.page}, ` : ""}${b.section}` : c.block; };
  const proof = (c: Cite, n?: number) => <Proof key={n} c={c} on={cite === c} where={where(c)} onPick={setCite} />;
  const toggle = () => attempt(call("PUT", `/candidates/${id}/shortlist`, { shortlisted: !data.shortlisted }, recruiterKey).then(() => { setIdentity(null); return load(); }));
  const download = () => attempt(call<Blob>("POST", `/candidates/${id}/original`, undefined, recruiterKey).then((blob) => {
    const link = Object.assign(document.createElement("a"), { href: URL.createObjectURL(blob), download: `resume.${data.blocks[0]?.page ? "pdf" : "docx"}` });
    link.click(); URL.revokeObjectURL(link.href); }));
  return (
    <div className="inspector">
      <div className="bar"><button onClick={onBack}>← Back</button><h2>{data.label} {data.total !== undefined && <b>{data.total}</b>}</h2>
        <button className="primary" onClick={toggle}>{data.shortlisted ? "Remove from shortlist" : "Shortlist"}</button>
        <button disabled={!data.shortlisted} onClick={() => attempt(call<typeof identity>("POST", `/candidates/${id}/reveal`, undefined, recruiterKey).then(setIdentity))}>Reveal identity</button>
        <button disabled={!data.shortlisted} onClick={download}>Original file</button></div>
      {identity && <div className="card identity"><b>{identity.identity.NAME?.[0] ?? "No name was found"}</b> {["EMAIL", "PHONE", "ADDRESS", "LINK"].flatMap((k) => identity.identity[k] ?? []).join(" · ")} <small>{identity.filename}</small></div>}
      <div className="split">
        <div className="card doc" ref={page} aria-label="Anonymised resume">
          {data.blocks.map((b, i) => <div key={b.id}>{b.page && b.page !== data.blocks[i - 1]?.page && <h3>Page {b.page}</h3>}
            <p data-block={b.id} className={`${cite?.block === b.id ? "hit" : ""} ${found?.flagged_blocks.includes(b.id) ? "flag" : ""}`}>{cite?.block === b.id ? <Marked text={b.text} quote={cite.quote} /> : b.text}</p></div>)}
        </div>
        <div className="card score">
          {!!found?.flagged_blocks.length && <p className="note">This resume has text that tries to give orders to the AI. It was not sent, and is outlined in red on the left.</p>}
          {card && <>
            <div className="factors">{Object.entries(data.factors ?? {}).map(([f, v]) => <div key={f}><span>{FACTORS[f]}</span><b>{v}</b><meter min={0} max={100} value={v} /></div>)}</div>
            <h3>Requirements</h3>
            {card.requirements.map((r, i) => <div key={i} className="req"><p><span className={`pill ${r.status}`}>{r.status}</span> {r.text}{!r.must_have && <small> (nice to have)</small>}</p><small>{r.reason}</small>{r.evidence.map(proof)}</div>)}
            <h3>Work history <small>{data.relevant_years} relevant of {data.total_years} years</small></h3>
            {found?.jobs.map((j, i) => <div key={i} className="req"><p>{j.title}, {j.company}</p>{proof(j)}</div>)}
            {card.gaps.map((g, i) => <p key={i} className="info">Gap of {g.months} months after {found?.jobs[g.after]?.company}. Shown for information, not scored.</p>)}
            {card.overlaps.map((o, i) => <p key={i} className="info">{o.months} months overlap between {o.jobs.map((n) => found?.jobs[n]?.company).join(" and ")}. Counted once.</p>)}
            {!!card.unreadable_dates.length && <p className="info">{card.unreadable_dates.length} job(s) have dates that could not be read, so they add no years.</p>}
            <h3>Education</h3>{found?.education.length ? found.education.map(proof) : <p className="muted">None found</p>}
            <h3>Skills</h3><div className="skills">{found?.skills.map((s, i) => <button key={i} className="pill" onClick={() => setCite(s)}>{s.name}</button>)}</div>
            <p className="muted">{(found?.rejected ?? 0) + card.rejected_quotes} AI claims rejected because their quote was not in the resume. Scored {data.history.length} time(s).</p>
          </>}
          {data.error && <p className="bad">{data.error}</p>}
        </div>
      </div>
    </div>
  );
}

function Proof({ c, on, where, onPick }: { c: Cite; on: boolean; where: string; onPick: (c: Cite) => void }) {
  return <button className={`cite ${on ? "on" : ""}`} aria-pressed={on} onClick={() => onPick(c)}>“{c.quote}” <small>{where}</small></button>;
}

/** Mark the quote inside its block. If spacing differs, the whole block stays highlighted. */
function Marked({ text, quote }: { text: string; quote: string }) {
  const at = text.toLowerCase().indexOf(quote.toLowerCase());
  return at < 0 ? <mark>{text}</mark> : <>{text.slice(0, at)}<mark>{text.slice(at, at + quote.length)}</mark>{text.slice(at + quote.length)}</>;
}
