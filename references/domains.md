# Domain checks
Contents: Mobile, Audio/BLE, Backend, Frontend, Data structures, Data
analysis, UI/UX, Network, Embedded, Mechatronics, Hardware

## Mobile
- Lifecycle, rotation, background, process death, foreground services
- UI side effects, stable list keys, lifecycle-aware collection
- Permissions per OS level; release build (shrinking, signing) differs from debug

## Audio and BLE
- One GATT operation at a time; disconnect mid-operation; close connections
- Route and session changes; effect created, read back, released
- Sample rate, channels, clipping, limiter, double processing
- Requested gain is not applied gain; digital level is not acoustic level
- Keep headphone loudness within recognised safe-listening limits

## Backend
- Authorization per object, idempotency, transactions, partial failure
- Pagination, N+1, rate limits, timeouts, migration and rollback

## Frontend
- Loading, empty, error, offline states; stale response after navigation
- Listener leaks, back button, deep links, XSS, CSRF

## Data structures and algorithms
- Invariants and complexity; compare with a brute-force oracle
- Random property tests with a recorded seed

## Data analysis
- Row counts before and after joins; duplicates, missing values, outliers
- Units, time zones, leakage; reconcile totals with the source
- Report sample size; correlation is not cause

## UI/UX
- Main user task, hierarchy, consistent tokens, plain error text, undo
- Small, large, foldable; right-to-left; large font; screen reader
- Body text contrast 4.5:1; touch targets about 48 dp; light and dark
- Judge from a screenshot or running screen, not from code alone

## Network
- DNS, IPv4 and IPv6, MTU, TLS, proxies, captive portals
- Loss, latency, reordering; reconnect with backoff and jitter
- Diagnose layer by layer with captured evidence

## Embedded
- Short interrupts without blocking or allocation; protect shared data
- Stack and heap budget, watchdog, brownout, boot-loop recovery
- volatile is not synchronization; endianness and alignment
- Pins and voltages checked against the datasheet revision

## Mechatronics
- Safe state on boot, reset, lost signal, sensor fault
- Limits, stall, overcurrent, end stops, hardware emergency stop
- Calibration, loop timing, saturation and windup
- Simulate first; a person approves before anything moves

## Hardware review
- Code access does not show the board. Ask for schematic, photos, datasheets,
  measurements; otherwise UNKNOWN.
- Power budget, polarity, level shifting, decoupling, protection, thermals,
  connectors, battery charging safety
