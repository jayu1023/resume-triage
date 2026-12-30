# Blinded Resume Triage

Upload a batch of resumes, hide who the people are, score them against a job description, and see the proof for every score.

- **Blind:** names, contact details, links, schools and graduation years are hidden on your machine before any AI call.
- **Proven:** every match links to a quote that code has checked against the resume. No proof means `missing`.
- **Hard to break:** rate limits, crashes and bad AI answers delay a file. They do not lose it.

![Candidate comparison](docs/images/dashboard.png)
![Evidence next to the anonymised resume](docs/images/inspector.png)

All people in the screenshots are invented.

## Start

You need Docker with Compose. Python and Node are not needed.

```sh
git clone https://github.com/jayu1023/resume-triage.git && cd resume-triage
./scripts/setup.sh                    # creates .env with an encryption key and a recruiter key
docker compose up -d --build --wait
```

Open <http://localhost:8080>. It runs without an AI key: a simple offline model answers, and the page says so.

**Use real AI:** put a free key from [Google AI Studio](https://aistudio.google.com/apikey) in `.env` as `GEMINI_API_KEY=...`, then run `docker compose up -d`.

**Shortlist and reveal identities:** copy `RECRUITER_TOKEN` from `.env` into "Recruiter key" on the page.

**Stop:** `docker compose down`. Add `-v` to also delete all stored data.

## Try it

Make 15 fake resumes (scans, two columns, Word files), plus a damaged file, a duplicate and a text file:

```sh
mkdir -p data && docker compose run --rm --user "$(id -u)" -v "$PWD/data:/data" eval python -m evals.synthetic /data/synthetic
```

1. Create a job. The AI suggests requirements, and you can edit them.
2. Upload `data/synthetic/batch.zip` and watch each file.
3. Tick two candidates to compare them. Move a weight to re-rank at once.
4. Open a candidate and click a quote. The matching line lights up in the resume.
5. Shortlist the candidate, then reveal who it is.

## Test and measure

```sh
docker compose run --rm eval pytest -q   # 112 tests, no real AI calls
docker compose run --rm eval             # full evaluation, about 80 seconds with a Gemini key
```

Both use their own databases. Results and their limits: [docs/EVALUATION.md](docs/EVALUATION.md).

## More

- [ARCHITECTURE.md](ARCHITECTURE.md): how it works, the trade-offs, and what breaks at 10,000 resumes a day
- `backend/app/`: `ingest` → `parse` → `redact` → `evaluate`, run by `worker` and served by `api`
- `backend/evals/`: evaluation and fake resumes
- `scripts/sample_kaggle.py`: takes 70 PDFs from the Kaggle Resume Dataset. That data is not in this repository.

| Setting in `.env` | Default | Meaning |
|---|---|---|
| `GEMINI_API_KEY` | empty | Empty means the offline model |
| `GEMINI_MODELS` | `gemini-3.1-flash-lite,gemini-3.5-flash-lite` | First choice, then fallback |
| `REQUESTS_PER_MINUTE`, `REQUESTS_PER_DAY` | 15, 500 | Limits per model. Set them to match your account |
