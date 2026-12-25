# Changelog

## 2026-12-25

Public showcase refreshed from the production workspace (last sync: 2026-11-23). Two decision modules extracted, stdlib only, each with offline tests. Nothing here needs a network or a subprocess.

### Added
- `quota/burn_watch.py` - **who drained the window, doing what.** From priced tool-call records, alerts when the recent burn rate would empty the 5-hour window at least 30 minutes before it resets, or when one shift spends 7% of the window in a single 15-minute slot. The alert names the shift and its dominant action and suggests a fix (stop subagents / hand over a bloated context / pause). An official used-fraction from the provider overrides our own estimate. One incident alerts once per window. Origin: a window that emptied in about an hour with no way to say which shift caused it.
- `engine/memory_yield.py` - **when RAM runs low, cap the heavy jobs; never kill them.** Decision table only (`plan`): small jobs are satisfied first, big ones share the rest, caps are lifted when memory returns, a job that cannot shrink is ignored. Origin: on one 16 GB workstation, with under 1 GB free the foreground stalled for more than 0.1 s on about one input in four; capping a 12 GB render at 5 GB took that to 0% for roughly 10% longer render time (single measurement, one machine).
- 14 offline tests (`tests/test_burn_watch.py`, `tests/test_memory_yield.py`).

### Production upgrade of 2026-12-25 (the private console this showcase is extracted from)
Status: **live since 2026-12-25 (build b858fcd39 at 10:47); a further build followed at 14:31, not described here. Post-upgrade acceptance: 18 of 19 re-run checks passed, 1 covered by a sibling check (see below).** One owner-approved upgrade ticket, with automatic rollback to the previous version if the post-upgrade health check fails.
- *Less reading.* Status and usage queries return summaries instead of full dumps. Replaying 24 Dec's real logs: roughly 2.14 M characters down to roughly 0.68 M. **This is a replay estimate, not a measurement after rollout.**
- *Burn-rate watch* (the module above) checks every 5 minutes.
- *Messaging.* "Next step" goes only to the named shift; long messages are no longer truncated; concurrent writers no longer drop messages; an owner's answer survives a crash mid-send.
- *Restart.* Shifts reattach after a restart and queued messages are re-sent; closed shifts stay closed.
- *Hidden console window.* The three vendors' main processes no longer carry a hidden console window (closing it used to stop the whole batch of processes). Block/allow rules were compared segment by segment and are identical.
- *Stand-in architect.* When the architect's quota runs out, a stand-in can dispatch work (8 tools, none of them deploy / publish / delete; revoked when the stand-in finishes). It self-tests on takeover and hands over to another vendor if it cannot dispatch. Tested in simulation only, not with a real exhausted quota.
- *Housekeeping.* Stalled background jobs notify; the nightly-test folder went from 6.4 GB to 0.4 GB; expired files are removed automatically.
- **Net size: more code, not less.** About +4,460 lines of code and +6,650 lines of tests against the live version. A separate pass deleted 475 unused lines the same night; the bug fixes added far more.
- **What went wrong on the way.** The first upgrade at 10:25 left out one file, so the console's tools would not start. The automatic post-upgrade health check did not catch it. A build with the file added was installed at 10:47 and the tools recovered.
- **Acceptance.** Live checks right after the first install: 38 run, 19 passed, 2 failed, 17 not reached (the automatic post-upgrade run is capped at 5 minutes, so it never got to most of them). We then re-ran 19 of them by hand against build b858fcd39: **18 passed; 1 could not be re-run** because its temporary file had already been cleaned up, so it is represented by another check from the same program, not verified on its own. Two of the passing checks are weak: the duplicate-video check is a dry run only, and the string-tool check only confirms it can be called. The full test suite did not finish on the candidate either (the nightly cleanup deleted its working folder mid-run; cause fixed); the engine suite, 2,710 tests, passed on an earlier build.

### Planned, narrowed on 2026-12-25
The shared-ledger idea (messages, hand-offs and deliverables written once) was cut back the same day. Batch 1 (messages) is written and under review; it is not live. After re-counting, the later batches would save almost no usage, so the owner limited the rest to: patching six holes that can still drop a record, and retiring 15 unused old scripts (347 lines). No database migration; the watcher batch is not built. The earlier estimate of 7,100-7,600 fewer lines no longer applies. Done and live: Batch 0 (nine one-off acceptance scripts deleted, about 2,800 lines net) and the six-hole patch plus the 15-script cleanup (merged to the main branch, live since the 14:31 build of 2026-12-25).
