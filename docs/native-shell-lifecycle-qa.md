# Bookbind: native window startup, teardown and idle check

**Scope:** private source candidate based on `d37714af28891a98fab16bbcded1713bccdd4ded`.
The actual AppKit controller and WKWebView ran offscreen on an Apple silicon Mac. The app did not activate or open a user folder.
A fake bundled child on an isolated loopback port gave a deliberately incorrect readiness response for one second, then the correct owned-PID/secret proof; the served page was plain text in HTML. Temporary HOME, CF home, TMPDIR, bundle ID, log and ephemeral WebKit storage; no installed app, real provider, media, or existing user library.

## What failed and how it was fixed

- Window creation synchronously waited for Python/server readiness on the AppKit thread. A 50 ms queued callback actually ran at **1.33–1.41 seconds**. Closing during fake startup had to wait for readiness. Readiness now runs away from AppKit, with a per-launch cancellation ticket; only its own child is terminated. Stale completions cannot load a page or stop a newer attempt. The original origin, PID and secret checks remain in place.
- A strong reference from WebKit's script-message controller back to the window controller kept every closed reader alive in a repeated, same-host test. Closed-owner/web counts rose **1 → 2 → 3 → 4**. Closing now removes the handler, clears delegates/stops loading, releases the view/window and closes the owned server/log. Counts stayed **0 → 0 → 0 → 0**. Normal app behavior is to exit when its last window closes; the fixture deliberately keeps its host alive to expose faulty object ownership, not to claim four readers persisted after the installed app quit.
- Simply moving the wait off-thread was not enough: a first attempt that still loaded a temporary HTML startup page failed to deliver the authenticated page in this hidden host. The placeholder now uses one native label, the same text, size, centering and light/dark colors. The first actual WebKit document comes from the authenticated child. We verified the child received the page request **and** WebKit displayed its title.

## Measurements

One sequential matched pair; release-optimized Swift, no Instruments attachment. Five-second open and closed windows. CPU is POSIX `getrusage` user + system CPU time; physical footprint is `proc_pid_rusage(RUSAGE_INFO_V2).ri_phys_footprint`, not peak RSS. The fake child's CPU sample includes the sampling callback. The closed phase has no owned server; Apple-managed WebKit/GPU/XPC processes are not counted. Do not equate this with total app-family memory, an encoding benchmark, energy measurements, or a hot-machine/thermal test.

| Matched observation | Baseline | Candidate |
|---|---:|---:|
| Host CPU, 5 s with blank fixture page open | 16.68 ms | 17.71 ms |
| Fake child CPU, open | 0.64 ms | 1.04 ms |
| Host physical footprint, end of open sample | 25.52 MiB | 25.30 MiB |
| Host CPU, 5 s after four teardowns | 13.87 ms | 6.11 ms |
| Host physical footprint, end of closed sample | 29.20 MiB | 25.30 MiB |
| Main-run-loop callback requested for 50 ms | 1,330–1,409 ms | 52–70 ms |
| Closed reader references remaining | 4 of 4 | 0 of 4 |

The meaningful evidence is responsiveness, timely child cancellation, and release of owned objects. The one idle sample is not a general CPU savings claim, and normal RAM use is expected. No arbitrary memory limit, polling cap, or sleep was added to force green results.

## Reproduce

From the checkout, run `python3 tests/native_shell/test_shell.py`. Supply the baseline `build/window.swift` as its sole argument for the red comparison. The launcher compiles temporary copies of the real shell: it replaces the UI presentation, port, frame autosave, WebKit store and modal alert in the **test copy only**, and runs the fixture entry point. The success path checks real title/requests rather than inspecting source strings. Three ready opens and one cancellation are followed by same-controller restart coverage.

Both release-target native architectures also compiled to scratch executables (macOS 11 deployment target, Swift 5 mode; lipo reported x86_64 and arm64). No bundle, signing, install, updater, or release was performed. Still needed: real packaged foreground launch & interaction, genuine project/workload, longer resource/temperature measurements and installed update/rollback validation in their proper release environment.

### Raw measurements (seconds and bytes)

Baseline:
```text
open_idle child_cpu_s=0.0006419999999999898 wall_s=5.008946833346272 host_cpu_s=0.016682000000000002 host_footprint_bytes=27460592,26756104 child_footprint_bytes=18923928,18923928
cycle=0 open_return_s=1.3820717500057071 heartbeat_s=1.4093715416674968 close_to_sample_s=0.273269083321793 retained=1
cycle=1 open_return_s=1.3336367500014603 heartbeat_s=1.349898625019705 close_to_sample_s=0.2719712916587014 retained=2
cycle=2 open_return_s=1.3291998749773484 heartbeat_s=1.3300827916536946 close_to_sample_s=0.2638831249787472 retained=3
cycle=3 open_return_s=1.324186958343489 heartbeat_s=1.3304070833255537 close_to_sample_s=0.2708556250145193 retained=4
closed_idle wall_s=5.126903249998577 host_cpu_s=0.01387499999999997 host_footprint_bytes=30802952,30622728
failures=["closed window/web retained at cycle 0", "AppKit heartbeat blocked at cycle 0", "closed window/web retained at cycle 1", "AppKit heartbeat blocked at cycle 1", "close was blocked behind startup", "closed window/web retained at cycle 2", "AppKit heartbeat blocked at cycle 2", "closed window/web retained at cycle 3", "AppKit heartbeat blocked at cycle 3"]
```
Candidate:
```text
open_idle child_cpu_s=0.0010430000000000161 wall_s=5.084839749993989 host_cpu_s=0.017709000000000003 host_footprint_bytes=26674160,26526728 child_footprint_bytes=19087792,19087792
cycle=0 open_return_s=0.05553983332356438 heartbeat_s=0.07032925001112744 close_to_sample_s=0.2701150833454449 retained=0
cycle=1 open_return_s=0.019003291672561318 heartbeat_s=0.05570466667995788 close_to_sample_s=0.2642412083223462 retained=0
cycle=2 open_return_s=0.01763570832554251 heartbeat_s=0.052387500007171184 close_to_sample_s=0.27632283334969543 retained=0
cycle=3 open_return_s=0.016577208327362314 heartbeat_s=0.051940541656222194 close_to_sample_s=0.2797233749879524 retained=0
closed_idle wall_s=5.00701616666629 host_cpu_s=0.006107000000000029 host_footprint_bytes=26690568,26526728
failures=[]
```
