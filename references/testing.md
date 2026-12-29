# Testing strategy

## Match tests to the change
| Change | Minimum |
|---|---|
| Text or color | Build and look |
| State or logic | Unit tests with boundaries |
| Layout | Small, large, right-to-left |
| Playback, BLE, hardware | Integration and real device |
| Database | Migration from old data, recovery |
| Auth, input, permissions | Negative and abuse cases |
| Signal processing | Known signals, clipping, NaN |

## Evidence is a matrix, not a ladder
STATIC, COMPILED, UNIT, INTEGRATION, DEVICE, SECURITY, HUMAN each prove
different things. Give each its own PASS, FAIL, NOT_RUN, or BLOCKED. A device
run does not replace unit tests; a human check does not prove thread safety.

## Attack list
Empty, malformed, oversized input. Offline, timeout, slow, duplicate, late
response. Double tap, rapid changes. Rotation, background, process death.
Permission denied or revoked. Disk full. Cancel halfway. Old data, new schema.

## Weak tests to reject
- Asserts the mock or internal flag it just set
- Only the happy path
- Expected value copied from the current output
- Retried until green; flaky results hidden
A regression test fails without the fix and passes with it. Show both runs.

## Concurrency
A test that passes once proves little. Force the order (controlled scheduler,
latches, fake clock), run repeatedly, and use a race detector where the
platform has one (`go test -race`, ThreadSanitizer). Include: stop while
starting, two starts, callback after close, cancel during write.

## Cleared state
Before asserting that a transition, cancel, or release clears a value, assert the
value was set. `assertNull` on something that was never non-null proves nothing.

## Fresh evidence
`python "<skill folder>/scripts/evidence.py" run --record <file> --results "app/build/test-results/**/*.xml" -- ./gradlew test --rerun-tasks`
(on Windows use `gradlew.bat`). Only XML written by that run counts. Old, missing,
empty, up-to-date, or cached results are STALE_OR_MISSING_RESULT. Leaving old
XML that the run did not rewrite also gives that result: narrow the glob or rerun.
For one targeted class (`--tests "a.FooTest"`), point `--results` at that
class only (`".../test-results/**/TEST-a.FooTest.xml"`); other classes' old XML
would otherwise count as stale.
After any edit: `evidence.py check <file>`. A build that failed before the tests
means tests NOT_RUN, not zero failures.

## Build and resource failures
Name the failure before changing any setting.
| Message | First look at |
|---|---|
| Java heap space, GC overhead | the failing JVM's real -Xmx |
| Could not reserve enough space | requested heap, 32 or 64 bit, free memory |
| Metaspace, Direct buffer memory | that limit, not the heap |
| native allocation, paging file | OS commit and page file, other processes |
| no space left | the disks holding cache, temp, and output |

For Gradle: find which process failed (daemon, single-use daemon, Kotlin daemon,
test JVM) and read its actual arguments. `gradle.properties`, `GRADLE_OPTS`, and
command-line `-Dorg.gradle.jvmargs` do not all reach the same process. Raise one
limit at a time, only when it is shown to be the cap, and keep project values in
the project. Never delete caches to diagnose.
