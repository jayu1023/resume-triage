export type Status = "met" | "partial" | "missing";
export type Requirement = { text: string; kind: "skill" | "experience" | "education"; must_have: boolean; min_years: number | null };
export type Job = { id: string; title: string; body: string; rubric: Requirement[]; weights: Record<string, number>; latest_batch: string | null; ai: string };
export type Item = { position: number; application_id: string | null; duplicate: boolean; status: string; stage: string | null; error: string | null; retry_at: string | null };
export type Progress = { batch_id: string; total: number; counts: Record<string, number>; done: boolean; items: Item[] };
export type Candidate = {
  id: string; label: string; status: string; error: string | null; shortlisted: boolean; total?: number; factors?: Record<string, number>;
  relevant_years?: number; total_years?: number; gaps?: number; missing_must?: number; requirements?: Status[];
};
export type Cite = { block: string; quote: string };
type PastJob = Cite & { title: string; company: string; start: string; end: string };
export type Detail = Candidate & {
  blocks: { id: string; page: number | null; section: string; text: string }[];
  extraction: { jobs: PastJob[]; education: (Cite & { degree: string; field: string })[]; skills: (Cite & { name: string })[]; flagged_blocks: string[]; rejected: number } | null;
  scorecard: { requirements: (Requirement & { status: Status; reason: string; evidence: Cite[] })[]; gaps: { after: number; before: number; months: number }[];
    overlaps: { jobs: number[]; months: number }[]; unreadable_dates: number[]; rejected_quotes: number } | null;
  history: { created_at: string }[];
};

export const FACTORS: Record<string, string> = { must_have: "Must-have skills", experience: "Experience", nice_to_have: "Nice-to-have", education: "Education" };

export async function call<T>(method: string, path: string, body?: unknown, key?: string): Promise<T> {
  const form = body instanceof FormData;
  const response = await fetch(`/api${path}`, {
    method, body: form ? body : body === undefined ? undefined : JSON.stringify(body),
    headers: { ...(form || body === undefined ? {} : { "content-type": "application/json" }), ...(key ? { authorization: `Bearer ${key}` } : {}) },
  });
  if (!response.ok) {
    const detail = await response.json().then((d) => d.detail, () => null);
    throw new Error(typeof detail === "string" ? detail : `Request failed (${response.status})`);
  }
  return (response.headers.get("content-type")?.includes("json") ? response.json() : response.blob()) as Promise<T>;
}
