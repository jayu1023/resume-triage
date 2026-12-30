import { type FormEvent, useEffect, useRef, useState } from "react";
import { call, FACTORS, type Job, type Progress, type Requirement } from "./api";

const message = (e: unknown) => (e instanceof Error ? e.message : String(e));

export function NewJob({ onDone, onError, onCancel }: { onDone: (id: string) => void; onError: (m: string) => void; onCancel?: () => void }) {
  const [busy, setBusy] = useState(false);
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    setBusy(true);
    try {
      const job = await call<Job>("POST", "/jobs", { title: form.get("title"), body: form.get("body"),
        mask_institutions: form.has("schools"), mask_graduation_year: form.has("years") });
      onDone(job.id);
    } catch (e) { onError(message(e)); } finally { setBusy(false); }
  }
  return (
    <form className="card narrow" onSubmit={submit}>
      <h2>New job description</h2>
      <label>Title <input name="title" required maxLength={200} /></label>
      <label>Job description <textarea name="body" required rows={10} maxLength={20000} /></label>
      <label className="check"><input type="checkbox" name="schools" defaultChecked /> Hide school names</label>
      <label className="check"><input type="checkbox" name="years" defaultChecked /> Hide graduation years</label>
      <p className="muted">Names, emails, phones, addresses and links are always hidden.</p>
      <button className="primary" disabled={busy}>{busy ? "Reading the job…" : "Create job"}</button> {onCancel && <button type="button" onClick={onCancel}>Cancel</button>}
    </form>
  );
}

export function JobPanel({ job, onChange, onJob, onError }: { job: Job; onChange: () => void; onJob: (j: Job) => void; onError: (m: string) => void }) {
  const [progress, setProgress] = useState<Progress | null>(null);
  const [batch, setBatch] = useState({ id: job.latest_batch, round: 0 });
  const [names, setNames] = useState<string[]>([]);
  const [sending, setSending] = useState(false);
  const picker = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (!batch.id) return;
    const events = new EventSource(`/api/batches/${batch.id}/events`); // reconnects by itself
    events.addEventListener("progress", (e) => { setProgress(JSON.parse((e as MessageEvent).data)); onChange(); });
    events.addEventListener("done", () => { events.close(); onChange(); });
    return () => events.close();
  }, [batch, onChange]);

  async function upload(files: FileList | null) {
    if (!files?.length) return;
    const form = new FormData();
    [...files].forEach((f) => form.append("files", f));
    setSending(true);
    try {
      const result = await call<{ batch_id: string; rejected: { name: string; reason: string }[] }>("POST", `/jobs/${job.id}/batches`, form);
      setNames(result.rejected.map((r) => `${r.name}: ${r.reason}`));
      setBatch((b) => ({ id: result.batch_id, round: b.round + 1 }));
    } catch (e) { onError(message(e)); } finally { setSending(false); if (picker.current) picker.current.value = ""; }
  }
  async function retry() {
    try { await call("POST", `/batches/${batch.id}/retry`); setBatch((b) => ({ ...b, round: b.round + 1 })); } catch (e) { onError(message(e)); }
  }
  const counts = progress?.counts;
  return (
    <aside>
      <section className="card">
        <h2>Upload resumes</h2>
        <label className="drop" onDragOver={(e) => e.preventDefault()} onDrop={(e) => { e.preventDefault(); upload(e.dataTransfer.files); }}>
          {sending ? "Uploading…" : "Choose or drop PDF, DOCX or ZIP files"}
          <input ref={picker} type="file" multiple accept=".pdf,.docx,.zip" onChange={(e) => upload(e.target.files)} />
        </label>
        {counts && progress && <>
          <progress max={progress.total} value={counts.completed + counts.failed} aria-label="Batch progress" />
          <p className="counts" aria-live="polite">{(["queued", "processing", "completed", "failed"] as const).map((s) => <span key={s} className={`pill ${s}`}>{counts[s]} {s}</span>)}</p>
          {names.map((n) => <p key={n} className="bad">{n}</p>)}
          <details open={!progress.done}><summary>Files</summary><ul className="files">{progress.items.map((i) => (
            <li key={i.position}><span>File {i.position}{i.duplicate && " (already uploaded)"}</span>
              <span className={`pill ${i.status}`}>{i.retry_at ? "waiting for AI limit" : i.status === "processing" ? i.stage : i.status}</span>
              {i.error && <small>{i.error}</small>}</li>))}</ul></details>
          {progress.done && counts.failed > 0 && <button onClick={retry}>Retry failed files</button>}
        </>}
      </section>
      <Weights job={job} onSaved={(weights) => { onJob({ ...job, weights }); onChange(); }} onError={onError} />
      <Rubric job={job} onSaved={(rubric) => { onJob({ ...job, rubric }); setBatch((b) => ({ ...b, round: b.round + 1 })); }} onError={onError} />
    </aside>
  );
}

function Weights({ job, onSaved, onError }: { job: Job; onSaved: (w: Record<string, number>) => void; onError: (m: string) => void }) {
  const [weights, setWeights] = useState(job.weights);
  const save = () => call<Record<string, number>>("PUT", `/jobs/${job.id}/weights`, weights).then(onSaved, (e) => onError(message(e)));
  return (
    <section className="card">
      <h2>Weights</h2>
      {Object.entries(FACTORS).map(([name, label]) => (
        <label key={name} className="slider"><span>{label}</span><output>{weights[name]}</output>
          <input type="range" min={0} max={100} step={5} value={weights[name]} onChange={(e) => setWeights({ ...weights, [name]: +e.target.value })} onPointerUp={save} onKeyUp={save} /></label>))}
      <p className="muted">Re-ranks at once, with no AI call.</p>
    </section>
  );
}

function Rubric({ job, onSaved, onError }: { job: Job; onSaved: (r: Requirement[]) => void; onError: (m: string) => void }) {
  const [rows, setRows] = useState(job.rubric);
  const change = (index: number, part: Partial<Requirement>) => setRows(rows.map((r, i) => (i === index ? { ...r, ...part } : r)));
  const save = () => call("PUT", `/jobs/${job.id}/rubric`, { requirements: rows }).then(() => onSaved(rows), (e) => onError(message(e)));
  return (
    <section className="card">
      <h2>Requirements</h2>
      {rows.map((r, i) => (
        <fieldset key={i}><input aria-label={`Requirement ${i + 1}`} value={r.text} onChange={(e) => change(i, { text: e.target.value })} />
          <div><select aria-label="Type" value={r.kind} onChange={(e) => change(i, { kind: e.target.value as Requirement["kind"] })}><option>skill</option><option>experience</option><option>education</option></select>
            <label className="check"><input type="checkbox" checked={r.must_have} onChange={(e) => change(i, { must_have: e.target.checked })} /> must</label>
            <label className="check">years <input type="number" min={0} max={40} value={r.min_years ?? ""} onChange={(e) => change(i, { min_years: e.target.value ? +e.target.value : null })} /></label>
            <button aria-label={`Remove requirement ${i + 1}`} onClick={() => setRows(rows.filter((_, n) => n !== i))}>×</button></div></fieldset>))}
      <button onClick={() => setRows([...rows, { text: "", kind: "skill", must_have: true, min_years: null }])}>Add</button>{" "}
      <button className="primary" disabled={!rows.length || rows.some((r) => !r.text.trim()) || rows === job.rubric} onClick={save}>Save and re-score</button>
    </section>
  );
}
