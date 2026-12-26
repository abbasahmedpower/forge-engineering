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
