import { useCallback, useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import { call, type Candidate, type Job } from "./api";
import { Inspector } from "./Inspector";
import { JobPanel, NewJob } from "./JobPanel";
import { Leaderboard } from "./Leaderboard";
import "./style.css";

function App() {
  const [jobs, setJobs] = useState<{ id: string; title: string; candidates: number }[]>([]);
  const [job, setJob] = useState<Job | null>(null);
  const [candidates, setCandidates] = useState<Candidate[]>([]);
  const [open, setOpen] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);
  const [key, setKey] = useState(""); // kept in memory only
  const [error, setError] = useState("");

  const run = useCallback((work: Promise<unknown>) => work.then(() => setError(""), (e: Error) => setError(e.message)), []);
  const loadJobs = useCallback(() => run(call<typeof jobs>("GET", "/jobs").then((list) => { setJobs(list); setCreating(list.length === 0); return list; })), [run]);
  const newest = useRef(0); // a slow old answer must not replace a newer one
  const select = useCallback((id: string) => {
    const turn = ++newest.current;
    run(Promise.all([call<Job>("GET", `/jobs/${id}`), call<Candidate[]>("GET", `/jobs/${id}/candidates`)])
      .then(([j, c]) => { if (turn === newest.current) { setJob(j); setCandidates(c); setOpen(null); setCreating(false); } }));
  }, [run]);
  const jobId = job?.id;
  const refresh = useCallback(() => {
    if (!jobId) return;
    const turn = ++newest.current;
    run(call<Candidate[]>("GET", `/jobs/${jobId}/candidates`).then((c) => { if (turn === newest.current) setCandidates(c); }));
  }, [jobId, run]);
  const patchJob = useCallback((part: Partial<Job>) => setJob((j) => j && { ...j, ...part }), []);

  useEffect(() => { loadJobs(); }, [loadJobs]);
  useEffect(() => { if (!job && jobs.length) select(jobs[0].id); }, [job, jobs, select]);

  return (
    <>
      <header className="top">
        <strong>Resume Triage</strong>
        <label>Job <select value={job?.id ?? ""} onChange={(e) => select(e.target.value)}>
          {jobs.map((j) => <option key={j.id} value={j.id}>{j.title} ({j.id === jobId ? candidates.length : j.candidates})</option>)}
        </select></label>
        <button onClick={() => setCreating(true)}>New job</button>
        <label className="key">Recruiter key <input type="password" autoComplete="off" value={key} onChange={(e) => setKey(e.target.value)} placeholder="needed to shortlist" /></label>
      </header>
      {error && <p className="error" role="alert">{error} <button onClick={() => setError("")}>Close</button></p>}
      {job?.ai === "fake" && <p className="note">Offline mode: no AI key is set, so scores use simple keyword rules.</p>}
      <main>
        {creating ? <NewJob onDone={(id) => { loadJobs(); select(id); }} onError={setError} onCancel={jobs.length ? () => setCreating(false) : undefined} />
          : open ? <Inspector id={open} recruiterKey={key} onBack={() => { setOpen(null); refresh(); }} onError={setError} />
          : job && <><JobPanel key={job.id} job={job} onChange={refresh} onJob={patchJob} onError={setError} />
              <Leaderboard job={job} candidates={candidates} onOpen={setOpen} /></>}
      </main>
    </>
  );
}

createRoot(document.getElementById("root")!).render(<App />);
