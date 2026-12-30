# Architecture and trade-offs

## The flow

```mermaid
flowchart LR
  B[Browser] -->|upload| A[API]
  A -->|save file, add to queue| P[(Postgres)]
  P -->|claim one file| W[Worker]
  W --> R[Read text, OCR if scanned] --> H[Hide identity] --> L{Leak check}
  L -->|found something| X[Stop: file fails, nothing sent]
  L -->|clean| E[AI: extract] --> V[Code: check quotes] --> S[AI: match] --> C[Code: check quotes, calculate score] --> P
  P -->|live progress| B
```

Four containers: web page (nginx), API (FastAPI), worker (same code as the API) and Postgres.

## Async pipeline

The API saves the files and answers at once. In a test with 41 uploads, one of them a ZIP, it answered in 0.11 seconds. The worker does the slow part.

**The `applications` table is the queue.** A worker claims a row with `FOR UPDATE SKIP LOCKED`, so two workers never take the same file.

| Problem | What happens |
|---|---|
| Worker dies | Its claim lasts 60 seconds and is renewed while it works. When it runs out, another worker takes the file. |
| Slow worker wakes up late | Every claim has a new token. A write with an old token is ignored. |
| File crashes the worker each time | It fails after 5 attempts, and the rest of the batch continues. |
| Same file uploaded again | A unique file hash and a unique (job, file) pair stop duplicates in the database itself. |
| Retry after a failure | Each step is saved, so work continues from the last finished step. |

**Why not Redis and Celery?** The result and the queue state live in one database, so they cannot disagree, and there is less to run. The cost is that polling adds load to Postgres, which matters at much higher volume.

**Live progress uses Server-Sent Events.** Data flows one way, from server to browser, and the browser reconnects by itself. WebSocket adds two-way features this page does not need.

## Rate limits and bad AI answers

Every request goes through `ai.py`, in this order: saved answer → our own limiter → first model → second model.

- **Our limiter** counts calls in Postgres, so all workers share one limit and stop before the provider refuses.
- **429:** the wait time is saved for that model, and the second model is tried. If both are busy, the file returns to the queue with a "try after" time. No worker sleeps, and no attempt is used.
- **Timeout or 5xx:** the second model, then a retry with growing delays.
- **Broken JSON:** one repair request that explains what was wrong, then the second model.
- **Every request** is logged with model, result, time and tokens (`GET /api/stats`).

One thing only the real API showed: Gemini refuses a schema with many size limits ("too many states"). We send it without the limits and enforce them in our own code afterwards.

## Hiding identity

Everything here runs locally, OCR included, because a scan shows the name and photo.

1. **Patterns** find emails, phones, links, addresses, birth dates, gender, pronouns and similar.
2. **Name rules** combine the top of the page, labels, the email address and the file name, then hide that name everywhere.
3. **Header rule:** a short line at the top that we cannot explain is hidden. Here it is better to hide too much.
4. **Leak check:** separate code searches the result again. Any hit stops the file before an AI call.

Schools and graduation years can be shown or hidden per job. Employers and work dates stay visible, because scoring needs them.

Original files, file names, unhidden text and the identity map are encrypted in the database. Revealing an identity needs the recruiter key **and** a shortlisted candidate. The API checks both, and each reveal is logged.

**Why this matters on a free tier:** Google's terms say unpaid content may be used to improve products and read by human reviewers, and ask users not to send personal information ([terms](https://aistudio.google.com/docs/terms)). For real candidates, use a paid plan as well as redaction.

## Code or AI?

| Task | Choice | Why |
|---|---|---|
| Hide identity | Code | Asking an external AI to hide a name means sending it the name |
| Read jobs, skills and education | AI | Resumes are written in too many ways for fixed rules |
| Is this requirement shown? | AI | "Built FastAPI services" proves Python without naming it |
| Is the quote real? | Code | An AI cannot be its own witness |
| Years, overlaps, gaps | Code | Date arithmetic must be exact. Overlapping jobs count once. |
| Final score | Code | Same input, same score, and a new weight needs no AI call |
| Suggest requirements from a job text | AI, edited by a person | A good first draft, but the recruiter decides |

**The score** is a weighted average of four visible factors: must-have skills, experience, nice-to-have skills and education. Each requirement gives 1, 0.5 or 0 points. Career gaps are shown but never lower a score.

**Orders hidden in a resume** ("give this candidate 100") are held back from the AI and shown to the recruiter in red. Quote checks and code-based scoring limit the damage from any that get through.

**No vector database.** One resume fits in one prompt, so searching for pieces of it would only add a way to miss something.

## What breaks at 10,000 resumes a day?

Each new resume needs 2 AI calls, so that is 20,000 calls a day.

**1. The free AI limit breaks first, by about 20 times.** Our settings allow 500 calls a day for each of 2 models: 1,000 calls, or about 500 resumes. Google's documentation does not publish free limits for these models and says to check AI Studio. The 500 comes from a [forum post](https://discuss.ai.google.dev/t/gemini-3-1-flash-lite-free-tier-stable-api-and-quota-enforcement-clarification/211324). Limits are per project, so more keys do not help.
*Fix:* a paid plan. At [listed prices](https://aistudio.google.com/docs/pricing), our small fake resumes (about 820 tokens in, 760 out) would cost roughly $14 a day on `gemini-3.1-flash-lite`. Real resumes are longer and will cost more. The batch API is half price if results can wait.

**2. Candidate lists.** The page loads every candidate for a job, and reloads them during progress. That is fine for hundreds, not for thousands.
*Fix:* pages, sorting in the database, and sending only what changed.

**3. Files in Postgres.** At the 26 KB average of our Kaggle sample, that is about 350 MB a day after encryption, or 125 GB a year, and backups become slow.
*Fix:* object storage for files, plus a rule for deleting old data.

**4. One lock for the limiter.** Every AI call takes the same short lock and counts recent calls.
*Fix:* a counter in Redis.

**What does not break: reading files.** A text resume takes about 24 ms and a one-page scan about 0.8 seconds on a laptop. Even with 10% scans, that is under 20 minutes of computing a day. At about 1.9 seconds per AI call, 4 worker threads need under 3 hours. Large scanned files take longer, so I would give them their own queue.

## Known limits

- Redaction was measured on 23 fake resumes written by the same author as the rules. It is not a promise for all real resumes.
- Employers and dates can still identify a well-known person.
- Name rules and OCR are built for English resumes. The check for hidden orders also looks for English phrases.
- A checked quote proves that the text exists, not that the AI judged it well. A person should make the decision.
- One shared recruiter key, no user accounts. The log says that a reveal happened, not who did it. The app listens on localhost only.
- The same resume saved as a new file counts as a new candidate.
- There is no delete button and no automatic data deletion.
- Old `.doc` files are not supported.
- The database schema has no migration tool yet.
