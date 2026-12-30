# Evaluation

Run it yourself: `docker compose run --rm eval`. Add `python -m evals.run --all` for all 23 fake resumes, or `--offline` to skip Gemini. The command fails if a promise is broken.

## Result on 30 December 2026, real Gemini API

```text
1. REDACTION (local, no AI)
  development set, rules were tuned on it: 15 resumes, 3 scanned
    identity values hidden   105/105 (100.0%)
    useful facts kept        117/117 (100.0%)
    not scored, OCR misread  0
  PASS  no known identity value survives
  holdout set: 8 resumes, 1 scanned
    identity values hidden   58/58 (100.0%)
    useful facts kept        50/50 (100.0%)
    not scored, OCR misread  0
  PASS  no known identity value survives

2. EXTRACTION AND SCORING (gemini-3.1-flash-lite,gemini-3.5-flash-lite)
  12 resumes in 67 s, including waits for the free-tier limit: {'completed': 12}
  PASS  every file completed
  answers with valid JSON    24/24 (100.0%)
  jobs with right company and dates  16/16 (100.0%)
  listed skills found                39/39 (100.0%)
  AI claims rejected by quote check  0
  PASS  shown quotes that are really in the cited block: 94/94 (100.0%)
  PASS  matches shown without proof: 0
  PASS  resumes credited with COBOL, which none of them has: 0
  PASS  identity values found in 25 real outgoing requests: 0 of 92 checked
  AI calls          outcome          calls   median ms   slowest ms
    extract         ok                  12        1422        47778
    extract         unavailable          1         551          551
    match           ok                  12        1874         5891

3. RECOVERY FROM FAILURES (simulated API)
  injected 2x 429, 2x timeout, 2x 5xx, 2x broken JSON into 12 resumes, finished in 5 s
  calls by outcome: invalid_output 2, ok 24, rate_limited 2, unavailable 4
  PASS  every file completed
  PASS  no finished AI step was paid for twice
  PASS  identity values found in 32 outgoing requests: 0 of 92 checked
  PASS  uploading the same files again: no new records, no AI calls

ALL PROMISES KEPT
```

## How to read it

- **The resumes are fake and quite clean.** That gives an exact answer key, but 100% here does not mean 100% on real resumes.
- **The holdout set is no longer unseen.** On its first run it hid 57 of 58 values (98.3%). I fixed that miss, and it now hides 58 of 58. The development set started at 89 of 98 (90.8%), before some test values were added.
- **COBOL is a trap.** No resume has it, so any credit for it would be invented.
- **"Slowest ms" is the slowest single request.** One took 48 seconds. Such delays are why uploads never wait for the AI.
- **Section 3 uses a simulated API**, so that failures happen on demand. In a separate run of 15 resumes the real API returned 2 rate limits and 4 server errors, and all 15 still finished.

## Checked by hand on the running app

| Check | Result |
|---|---|
| Fresh clone, no AI key, 40 Kaggle resumes + the 18-file test ZIP | 55 completed. The damaged file failed with a clear message and the text file was refused |
| Worker killed with 22 files finished, then restarted | Nothing lost, no finished AI step repeated |
| Same files uploaded again | 0 new records, 0 new AI calls |
| Clicking all 12 quotes of one candidate in a browser | 12 highlighted the right text |
| Reveal without the key, or before shortlisting | Refused (403) |

The Kaggle run used the offline model, so those resumes were not sent to Gemini and their scores say nothing about AI quality.
