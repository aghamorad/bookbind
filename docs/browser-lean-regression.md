# Chapter selection, keyboard focus and the progress queue

Standalone Bookbind, private UI QA. Source baseline: `d37714af28891a98fab16bbcded1713bccdd4ded`.

## What failed and why

- Toggling one checkbox rebuilt the entire list of chapter controls. With 1,200 invented chapter names, a keyboard user lost focus after one toggle. Repeated toggles made thousands of unnecessary elements.
- Moving a chapter up one position also rebuilt every row and discarded focus. Subsequent clicks or edits need to follow the moved chapter, not the old row number.
- A live job refreshes progress about every 800 ms. Even if only that job changed, all 239 other cards were rebuilt. A focused button in an unchanged progress dialogue was replaced too. Idle after completion was already quiet: there was no idle polling bug to fix.

## What changed

Ticking a file changes one checkbox row and updates included duration/count. Duration uses the scanner’s hundredth-second precision without endless fractional additions. Moving a chapter moves its existing neighbor around the focused row and updates both positions and arrow limits. Bulk sort, removal and fresh scans still rebuild from the real list. Every row remains present and selectable; there is no display cap or truncated binding request.

If job order or length changes, the queue is rebuilt in server order. Otherwise only cards whose displayed information changed are replaced. An unchanged watched job retains its dialogue controls. Progress, checks, the last displayed log lines and successful completion are still updated. A row whose own active status changes can still be replaced.

## Reproduce without a library or audio

The regression uses an actual headless Chromium page and serves the production HTML via intercepted Playwright requests. No server, files of audio, output encoding, original relocation, account or updater request is used. It checks all 1,200 switches, one moved/renamed chapter, exact outgoing source paths, row identity, both arrow boundaries, the 240 jobs’ order, check/log updates, the watched dialogue, automatic live polling, terminal idle and an empty queue. A `/api/start` fixture records the JSON payload and refuses to create any job.

Provide Playwright and its Chromium (or set `CHROME_BIN` to an existing executable). If Playwright isn't project-local, set `NODE_PATH` to the directory containing the Playwright module. Run from the repository root:

```sh
node --test tests/test_ui_state.cjs
# Optional, macOS only: include summed per-renderer physical footprints.
d=$(mktemp -d)
clang -Wall -Wextra -Werror tests/browser_lean_phys.c -o "$d/phys"
BOOKBIND_FOOTPRINT="$d/phys" node tests/browser_lean.cjs
# Or on any supported platform, without the footprint helper:
node tests/browser_lean.cjs
```

Set `BOOKBIND_HTML` to an absolute path to the baseline's static/index.html to reproduce the red result. In an earlier controlled comparison, adding row-local checkboxes but leaving whole-list arrow moves in place still failed the independent move focus/identity assertion.

## Local sample (macOS 27.3; headless Chrome 159)

The production server returns at most **30** jobs. The **240** job fixture is deliberately an eightfold UI stress case; it is not a claim about a real user's queue. Set `BOOKBIND_QUEUE_FIXTURE=normal` to exercise the server's 30-row limit instead.

At 1,200 chapters and 240 invented jobs, one baseline/candidate run measured 16 checkbox clicks at 117.4/1.5 ms. The active renderer cohort used 0.469/0.136 CPU seconds between initial load and the post-work sample; sampled RSS was 518/373 MiB and sampled physical footprint 290/159 MiB. No new job polls occurred during the 2.45-second terminal-idle window on either revision. These are point samples of a disposable headless browser, not peaks, whole-app memory, zero idle CPU, or a proof that native WKWebView has no leaks. The deterministic regressions are focus, element identity, exact selection/order and live/terminal behavior, not machine-specific timing thresholds.
