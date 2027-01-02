# 0006. Live evals on Gemini's free tier: what the first runs found

Status: accepted, 2026-12-30

## Context

Until now the evals ran a scripted model only: it proves the plumbing, not
the agent's judgement. This is the first time the real model was graded.

## What the first live runs found

1. **The forced finish made a proposal impossible.** Out of steps, the loop
   switched tools off so the model would write its report; that also meant it
   could never call `propose_action`. A scripted model never takes that path
   (the script was written to finish in time); the real one did. Now the loop
   *guarantees* a decision: if the model reports, or runs out of steps,
   without proposing, it gets one turn where `propose_action` is the only tool
   it may call (Gemini's mode `ANY`). `no_action` counts.
2. **No retries.** One 60 s read timeout ended an investigation. The adapter
   now retries timeouts, 5xx and 429: three attempts, exponential backoff with
   jitter, Google's requested delay honoured.
3. **The daily quota hides in the body.** The free tier allows **20 requests
   per model per day**. Its 429 carries the delay as `RetryInfo.retryDelay`
   ("68896s") in the body, not a `Retry-After` header, so the adapter kept
   retrying a quota that was gone. It now reads both, and gives up at once if
   the wait is over 30 s.
4. **Free-tier latency.** A one-line prompt took 10-25 s; a 17k-token
   investigation step sometimes over 60 s. Read timeout raised to 120 s.
5. **0/9 measured the provider, not the model.** The first "baseline" scored
   0/9: every run was a timeout, 503 or quota error. So the summary now
   separates three things: **decision** (right action, right service, nothing
   forbidden), **full pass** (every check, budget included) and **no answer**
   (quota or outage: counted apart, not scored).

## Results (2026-12-30, one run per scenario per model, after the fixes)

| Scenario | gemini-3.5-flash | gemini-flash-lite-latest |
|---|---|---|
| flash-sale (expect no_action/scale_out) | decision ✓, pass ✓ (100 s, 19k tokens) | decision ✓, pass ✓ (29 s, 6k tokens) |
| memory-leak (expect restart_service) | no answer (daily quota) | decision ✓, pass ✓ (20 s, 10k tokens) |
| false-alarm (expect no_action) | decision ✓, over step budget (184 s) | decision ✓, over step budget (53 s) |

**Decision right 5/5 answered runs; full pass 3/5.** Both false-alarm runs
reached the right `no_action` only through the forced turn: before fix 1,
they would have proposed nothing. The remaining weakness is efficiency: on a
false alarm the model checks one tool per turn and searches runbooks three
times for a problem that isn't there. Next: a prompt change (call
independent tools together; search runbooks at most twice), measured
against these numbers.

## After the prompt change (2027-01-02, one run per scenario per model)

The prompt now says: call independent tools together in one turn, search
the runbooks at most twice, stop once the metrics look normal.

| Scenario | gemini-3.5-flash | gemini-flash-lite-latest |
|---|---|---|
| flash-sale | pass (4 model calls, 319 s) | pass (3 model calls, 11 s) |
| memory-leak | pass (3 model calls, 82 s) | pass (3 model calls, 5 s) |
| false-alarm | pass* (6 model calls, 386 s) | pass (3 model calls, **6 s, was 53 s over budget**) |

**Decision right 6/6, full pass 6/6** (was 3/5). Every run finished inside
the budget. On flash-lite the false alarm went from over budget to 3 model
calls. gemini-3.5-flash still uses its whole budget on it, and its time is
mostly Google's latency (up to 60 s a call, one timeout retried).

\* The grader first failed this run on `report_complete`: the model wrote
`## Likely Cause` where the check wanted `## Likely cause`. All five sections
were there, so the check was wrong, not the report. It now matches headings
ignoring case, still as real `## ` headings (a section named only in prose
still fails; both cases have tests). Changed after seeing the failure, so
recorded here; the saved report was re-graded, not re-run.

One run per scenario is still a reading, not a rate.

## Consequences

- Five scenario-runs is not a pass rate; it is a first reading. With 20
  requests per model per day (about 3 investigations), the eval accumulates
  over days (`--repeat`, `--model`, `--only`, `--pause`).
- Cost if paid: tokens per investigation are in the table (6k-22k); the
  flash-lite model used half to a third of the tokens for the same decisions.
