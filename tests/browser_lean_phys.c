// Optional macOS-only sampler for browser_lean.cjs. Built in a scratch directory.
// Only explicitly supplied renderer PIDs from this test's own Chrome CDP session.
#include <libproc.h>
#include <sys/resource.h>
#include <stdio.h>
#include <stdlib.h>
#include <limits.h>
int main(int argc, char **argv) {
    unsigned long long bytes = 0;
    for (int i = 1; i < argc; ++i) {
        char *end = NULL;
        long pid = strtol(argv[i], &end, 10);
        if (!*argv[i] || *end || pid <= 0 || pid > INT_MAX) return 2;
        struct rusage_info_v2 r = {0};
        if (proc_pid_rusage((int)pid, RUSAGE_INFO_V2, (rusage_info_t *)&r)) return 1;
        bytes += r.ri_phys_footprint;
    }
    printf("%llu\n", bytes);
    return 0;
}
