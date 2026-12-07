# Critic with one revision

Status: proposed, not implemented.

## Goal
Fix weak clip boundaries before the user sees them: a slow opening, a missing setup, or an ending that stops before the payoff.
The critic may only move the start and end. It never rewrites speech or adds clips.

## Fix needed first
`highlights.score` sends the judge `text[:900]`, which is roughly the first 150 words. For many 60 s clips the judge never sees
the ending, yet it scores `payoff`. Send the first 600 and last 400 characters instead. This keeps the prompt within `num_ctx`
for 20 to 30 candidates. The comparison in step 3 below sends full text.

## Where it runs
`propose` -> `score` -> `select` -> **`critique`** -> `package`

It runs only on the chosen clips, and before `package` so titles and captions describe the final span.

## Steps
1. **Check, one call per chosen clip.** The model gets the clip's lines (`id|mm:ss|text`) plus 6 lines before and after, marked as
   outside the clip. It returns, in this order:
   `{opens_on_hook, standalone, ends_on_payoff, reason, first, last}`.
   If all three checks are true, the clip is kept and `first`/`last` are ignored.
2. **Guard the proposed span in code.** `first`/`last` must be ids that were shown. Then apply `fit_span` and `span_times`.
   Drop the revision if the span is unchanged, does not fit the duration limits, or overlaps another chosen clip by more than 50%.
3. **Compare, one call in total.** Send every original and its revision, with full text, to the existing judge prompt in one request.
   Take a revision only if its weighted rubric score is strictly higher than its original's. Ties keep the original.
4. **Apply.** Update `first`, `last`, `start_s`, `end_s`, `text`, `continuation` and features. Reset `hook` if it fell outside.
   Add `0.70 * (new rubric - old rubric)` to `final_score` (the rubric weight in `BLEND`), then sort again.

There is no second revision round.

## Cost
At most `count + 1` extra LLM calls (9 with the default of 8), one after another on the local model. Runtime impact is not measured.

## Failure and cancel
- A check call that fails keeps that clip unchanged and logs a warning.
- A failed comparison keeps all originals.
- The critic never fails the project.
- Cancel is checked before each call, as in the rest of the highlights stage.

## Data and UI
No database migration. Add to the existing `scores` JSON:

```json
"critic": {"revised": true, "reason": "opened mid-thought", "from": {"start_s": 120.4, "end_s": 178.9}}
```

The clip card shows one line under the judge note, for example `Critic: start moved from 02:00 (opened mid-thought)`.
Changes: `highlights.py`, `pipeline.py`, `ui/src/App.tsx`, `ui/src/api.ts` (type), tests.

## Tests (fake model)
- All checks true: clip unchanged, no comparison call.
- Better revision: applied, times fall on sentence edges, `from` recorded.
- Worse or equal revision: original kept.
- Ids outside the shown lines, or overlap with another clip: revision dropped.
- Model error: originals kept, run still ends `ready`.

## Does it help?
The same model proposes and judges the revision, so a higher score does not prove a better clip. Before trusting it, run 2 or 3 of
your own videos and watch each revised clip against its `from` span. If you do not prefer the revision clearly more often than the
original, remove the critic or use a stronger model for it.

## Left out
- A separate critic model setting, an on/off setting, and multiple revision rounds.
- Cutting filler from the middle of a clip.
- Audio or video signals. The critic reads only the transcript.
- Asking for fixes inside the `score` call: it has no surrounding lines, so it cannot move a boundary outward.
