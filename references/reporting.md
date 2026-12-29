# Templates

## Report
Overall: VERIFIED | FIXED_NOT_VERIFIED | BLOCKED_COMPILE_ERROR | RESOURCE_BLOCKED | PARTIAL | NOT_STARTED
ChangeStatus: NO_CHANGE | APPLIED | REVERTED
VerificationStatus: VERIFIED | NOT_VERIFIED | COMPILE_FAILED | TEST_FAILED | RESOURCE_BLOCKED | NOT_RUN
ReviewStatus: INDEPENDENT_REVIEW_COMPLETE | INDEPENDENT_REVIEW_FINDINGS_OPEN | SELF_REVIEW_ONLY | REVIEW_UNAVAILABLE | NOT_REQUIRED
GateStatus: CLEAN_OF_DETECTED_PATTERNS | WARNINGS_PRESENT | BLOCKED | NOT_RUN
git status --short (raw):
Objective:
Cause (evidence):
Changed (path - why):

| Claim | Label | Command or path:line | Result |
|---|---|---|---|

| Evidence type | PASS / FAIL / NOT_RUN / BLOCKED |
|---|---|

Reviewer: who, and how freshness was checked
Approved overrides (--approve), or none:
Gate status and warnings justified:
Not tested:
Risks and rollback:
Artifact (SHA-256, version, variant), if one was built:

Overall is derived, never chosen for tone:
- VERIFIED: every criterion passes on the final source, required review is
  complete, and the gate is resolved.
- FIXED_NOT_VERIFIED: a change was applied but proof is missing.
- BLOCKED_COMPILE_ERROR / RESOURCE_BLOCKED: name it; with no change applied,
  ChangeStatus is NO_CHANGE and nothing is "fixed".
For a compiler error, name the declaration that causes it (val or var, type,
owner), not only the line it is reported on. Write in one language.

## Defect
Symptom / Preconditions / Steps / Expected / Actual / Evidence /
Root cause (facts separate from hypotheses) / Impact / Minimal fix /
Regression test

## Lesson (project file docs/forge/lessons.md)
Write only if the user allows project files to change. No secrets or personal
data. A lesson belongs to this project; re-verify before applying it.
- Date:
- Failure:
- Root cause:
- How it was found:
- Fix:
- Test that prevents it:
