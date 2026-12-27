import AppKit
import WebKit
import Darwin

// The AppKit run loop is real and the WebKit store is ephemeral. All timings
// below are monotonic and CPU is user + system CPU for the host, not wall time.
private func now() -> Double { ProcessInfo.processInfo.systemUptime }
private func cpu() -> Double {
    var r = rusage()
    precondition(getrusage(RUSAGE_SELF, &r) == 0)
    return Double(r.ru_utime.tv_sec + r.ru_stime.tv_sec) +
        Double(r.ru_utime.tv_usec + r.ru_stime.tv_usec) / 1e6
}
private func footprint(_ pid: Int32) -> UInt64 {
    var r = rusage_info_v2()
    let status = withUnsafeMutablePointer(to: &r) {
        $0.withMemoryRebound(to: rusage_info_t?.self, capacity: 1) {
            proc_pid_rusage(pid, RUSAGE_INFO_V2, $0)
        }
    }
    precondition(status == 0, "missing footprint")
    return r.ri_phys_footprint
}
private func sleepMS(_ n: Int) async { try? await Task.sleep(nanoseconds: UInt64(n) * 1_000_000) }
private final class WeakViews {
    weak var owner: MainWindow?
    weak var web: WKWebView?
    init(_ owner: MainWindow) { self.owner = owner; self.web = owner.web }
}
@main struct ShellFixture {
    @MainActor static func run() async {
        let root = URL(fileURLWithPath: ProcessInfo.processInfo.environment["SHELL_FIXTURE"]!)
        var failed: [String] = []
        func check(_ ok: Bool, _ why: String) { if !ok { failed.append(why) } }
        let pidFile = root.appendingPathComponent("child.pid")
        func childCPU(_ pid: Int32, _ nth: Int) async -> Double {
            precondition(kill(pid, SIGUSR1) == 0)
            let url = root.appendingPathComponent("cpu-\(pid)")
            for _ in 0..<100 {
                if let s = try? String(contentsOf: url, encoding: .utf8) {
                    let samples = s.split(separator: "\n").compactMap { Double($0) }
                    if samples.count == nth { return samples[nth-1] }
                }
                await sleepMS(5)
            }
            preconditionFailure("missing child CPU sample")
        }
        var lifetimes: [WeakViews] = []
        for cycle in 0..<4 {
            try? FileManager.default.removeItem(at: pidFile)
            var shell: MainWindow? = MainWindow()
            var beat: Double?
            let began = now()
            DispatchQueue.main.asyncAfter(deadline: .now()+0.05) { beat = now() - began }
            shell!.open()
            let returned = now() - began
            lifetimes.append(WeakViews(shell!))
            var pid: Int32 = 0
            for _ in 0..<250 {
                if let v = try? String(contentsOf: pidFile, encoding: .utf8), let n = Int32(v) { pid = n; break }
                await sleepMS(20)
            }
            guard pid > 0 else { print("FAIL: no owned fixture child"); exit(2) }
            let ready = root.appendingPathComponent("ready-\(pid)").path
            let loaded = root.appendingPathComponent("load-\(pid)").path
            if cycle != 2 {
                for _ in 0..<250 {
                    if FileManager.default.fileExists(atPath: loaded), shell!.web?.title == "Shell fixture" { break }
                    await sleepMS(20)
                }
                check(fm.fileExists(atPath: ready) && fm.fileExists(atPath: loaded) &&
                      shell!.web?.title == "Shell fixture", "owned page not loaded")
            } else {
                check(!fm.fileExists(atPath: ready), "close was blocked behind startup")
            }
            if cycle == 0 {
                let childStart = await childCPU(pid, 1)
                let t = now(), c = cpu(), f = footprint(getpid()), child = footprint(pid)
                await sleepMS(5000)
                let childDelta = await childCPU(pid, 2) - childStart
                print("open_idle child_cpu_s=\(childDelta) wall_s=\(now()-t) host_cpu_s=\(cpu()-c) host_footprint_bytes=\(f),\(footprint(getpid())) child_footprint_bytes=\(child),\(footprint(pid))")
            }
            check(!fm.fileExists(atPath: root.appendingPathComponent("early-load-\(pid)").path),
                  "navigation occurred before authenticated readiness")
            let beforeClose = now()
            shell!.close()
            shell = nil
            for _ in 0..<200 {
                if kill(pid, 0) != 0 && errno == ESRCH { break }
                await sleepMS(10)
            }
            check(kill(pid, 0) != 0 && errno == ESRCH, "owned child survived close")
            await sleepMS(250)
            let alive = lifetimes.filter { $0.owner != nil || $0.web != nil }.count
            check(alive == 0, "closed window/web retained at cycle \(cycle)")
            check((beat ?? 10) < 1.0, "AppKit heartbeat blocked at cycle \(cycle)")
            if cycle == 2 { check(!fm.fileExists(atPath: loaded), "cancelled window navigated") }
            print("cycle=\(cycle) open_return_s=\(returned) heartbeat_s=\(beat ?? -1) close_to_sample_s=\(now()-beforeClose) retained=\(alive)")
        }
        let t = now(), c = cpu(), f = footprint(getpid())
        await sleepMS(5000)
        print("closed_idle wall_s=\(now()-t) host_cpu_s=\(cpu()-c) host_footprint_bytes=\(f),\(footprint(getpid()))")
        // A recently cancelled attempt can still post its completion. Restart
        // the SAME controller immediately after the old PID exits, without a
        // grace period for that callback. It must not clear the new child/page.
        let reused = MainWindow()
        func freshPID(otherThan previous: Int32 = -1) async -> Int32 {
            for _ in 0..<250 {
                if let v = try? String(contentsOf: pidFile, encoding: .utf8),
                   let n = Int32(v), n != previous { return n }
                await sleepMS(10)
            }
            return -1
        }
        try? fm.removeItem(at: pidFile)
        reused.open()
        let old = await freshPID()
        guard old > 0 else { print("FAIL: no restart fixture child"); exit(2) }
        reused.close()
        for _ in 0..<200 {
            if kill(old, 0) != 0 && errno == ESRCH { break }
            await sleepMS(10)
        }
        reused.open()
        let fresh = await freshPID(otherThan: old)
        guard fresh > 0 else { print("FAIL: restart did not launch a distinct child"); exit(2) }
        for _ in 0..<250 {
            if fm.fileExists(atPath: root.appendingPathComponent("load-\(fresh)").path),
               reused.web?.title == "Shell fixture" { break }
            await sleepMS(20)
        }
        check(reused.web?.title == "Shell fixture" &&
              fm.fileExists(atPath: root.appendingPathComponent("load-\(fresh)").path),
              "stale completion interfered with restart")
        reused.close()
        for _ in 0..<200 {
            if kill(fresh, 0) != 0 && errno == ESRCH { break }
            await sleepMS(10)
        }
        check(kill(old, 0) != 0 && errno == ESRCH, "original child survived restart")
        check(kill(fresh, 0) != 0 && errno == ESRCH, "replacement child survived final close")
        print("same_controller_restart=completed distinct_child=\(old != fresh)")
        print("failures=\(failed)")
        exit(failed.isEmpty ? 0 : 1)
    }
    static func main() {
        setbuf(stdout, nil)
        let app = NSApplication.shared
        app.setActivationPolicy(.prohibited)
        Task { @MainActor in await run() }
        app.run()
    }
}
