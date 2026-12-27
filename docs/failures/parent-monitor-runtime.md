# Parent monitor: replace idle polling where the OS supports it

The standalone service used a periodic one-second sleep/check for its parent
even while completely idle. On macOS listen for a kernel process-exit event
bound to the actual launcher PID, verify the parent immediately before and
after registering, and retain the original one-second portable fallback when
registration is unavailable. The actual parent's death, not a guessed delay
or a stale unrelated port, still stops this service. Manual server sessions
without a parent retain their behavior. Tests include parent already gone,
registration unavailable, and a real disposable parent/child fixture: count
actual monitor wakeups for 5.15s and measure time to child EOF after its own
parent exits. No real user application is launched, no media processing is
involved. Measure process CPU and RSS independently; idle CPU was already tiny.
