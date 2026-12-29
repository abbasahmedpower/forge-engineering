# Fresh-context review

The idea of a context-holding planner checked by fresh readers follows Google's
Elephant-Goldfish Model (Apache-2.0). The text here is original.
A fresh reviewer is not proof: it does not replace tests, tools, or the user.

## Is the reviewer really fresh?
A subagent tool alone does not show that. Once per host and version, probe it:
put a random word in your own conversation, start a reviewer without writing the
word in its task, and ask it to list any such word it can see.
- It cannot: FRESH_CONTEXT_CONFIRMED (necessary, not sufficient).
- It can, or you did not probe: UNVERIFIED. Report it as self-review.
- No subagent: UNAVAILABLE. The user can paste the packet into a new chat.
Project instruction files may still reach the reviewer; say so if they do.
A prompt saying "read-only" is not a sandbox. Use host permissions if they exist.

## Packet
`review.py --base <BASE> --packet <file outside the repo> --goal "..." --accept "..." --context <caller>`
Do not add your diagnosis, your preferred solution, or your confidence.

## Lenses (run only the ones triggered)
- semantic-integrity: does each caller keep DENIED, RATE_LIMITED, TIMEOUT,
  CANCELLED, UNKNOWN apart? Are requested, applied, and observed state confused?
  Are units and limits right at the edges?
- state-concurrency-time: force the bad order. ABA, stale epoch, clock rollback,
  reboot, check-then-act, release during use, reset order versus limit checks.
- security-privacy-safety: bypass by recreating the object, audit lost on an
  exception, hash collisions, overflow in a limit, fail-open defaults.
- architecture: is it wired in production? Duplicate source of truth? A layer
  that hides a cause? Code the request did not need?
- test-quality: was the precondition true before the action (non-null before
  asserting cleared)? Would the test fail without the fix?

Two different lenses for HIGH work (add test-quality when only one fired).
One is enough otherwise.

## Findings
Check each against the current source before acting:
CONFIRMED, NOT_REPRODUCED, UNSUPPORTED, DUPLICATE, or ACCEPTED_RISK (only the
user decides that). A fix is closed only when its check passes. If a material
finding was fixed, one more round; stop after two and give the user what is open.
