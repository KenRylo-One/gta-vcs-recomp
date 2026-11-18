// [gta-recomp] See runtime/ps2_host_std.h. The clock / waits: Windows with libc++ only (llvm-mingw); elsewhere the
// header is inline. ps2x::Thread: every platform.
#include "runtime/ps2_host_std.h"
#include "runtime/ps2_thread_placement.h" // [gta-recomp] a new thread leaves its creator's placement

#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <exception>
#include <memory>
#if defined(__linux__)
#include <time.h> // [gta-recomp] CLOCK_MONOTONIC_COARSE
#endif
#if defined(__APPLE__)
#include <pthread/qos.h>
#endif

namespace ps2x
{
#if defined(_WIN32)
    Thread::Thread(size_t, bool, std::function<void()> fn) : m_thread(std::move(fn)) {}
    Thread::~Thread()
    {
        if (m_thread.joinable())
            std::terminate();
    }
    bool Thread::joinable() const noexcept { return m_thread.joinable(); }
    void Thread::join() { m_thread.join(); }
    void Thread::detach() { m_thread.detach(); }
    void Thread::swap(Thread &o) noexcept { m_thread.swap(o.m_thread); }
#else
    namespace
    {
        struct Start
        {
            std::function<void()> fn;
            bool interactive;
        };

        void *threadMain(void *arg)
        {
            std::unique_ptr<Start> start(static_cast<Start *>(arg));
            unplaceThisThread(); // [gta-recomp] not its creator's placement (runtime/ps2_thread_placement.h)
#if defined(__APPLE__)
            if (start->interactive)
                pthread_set_qos_class_self_np(QOS_CLASS_USER_INTERACTIVE, 0);
#endif
            start->fn(); // an escaping exception ends the program, as with std::thread
            return nullptr;
        }
    }

    Thread::Thread(size_t stackBytes, bool interactive, std::function<void()> fn)
    {
        pthread_attr_t attr;
        pthread_attr_init(&attr);
        if (stackBytes)
            pthread_attr_setstacksize(&attr, stackBytes);
        auto *start = new Start{std::move(fn), interactive};
        const int err = pthread_create(&m_thread, &attr, threadMain, start);
        pthread_attr_destroy(&attr);
        if (err != 0)
        {
            delete start;
            std::fprintf(stderr, "[thread] pthread_create failed (%d)\n", err);
            std::abort();
        }
        m_running = true;
    }
    Thread::~Thread()
    {
        if (m_running)
            std::terminate();
    }
    bool Thread::joinable() const noexcept { return m_running; }
    void Thread::join()
    {
        if (m_running)
            pthread_join(m_thread, nullptr);
        m_running = false;
    }
    void Thread::detach()
    {
        if (m_running)
            pthread_detach(m_thread);
        m_running = false;
    }
    void Thread::swap(Thread &o) noexcept
    {
        std::swap(m_thread, o.m_thread);
        std::swap(m_running, o.m_running);
    }
#endif
}

#if PS2X_HOST_TIME_WIN32
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>

namespace ps2x
{
    namespace
    {
        int64_t qpcFrequency() noexcept
        {
            LARGE_INTEGER f;
            QueryPerformanceFrequency(&f);
            return f.QuadPart;
        }
    }

    std::chrono::steady_clock::time_point hostNow() noexcept
    {
        // fixed at boot (Windows' documentation); a local static, as other files' globals read the clock while they
        // are initialised
        static const int64_t f = qpcFrequency();
        LARGE_INTEGER c;
        QueryPerformanceCounter(&c);
        // libc++'s own formula (whole seconds, then the fraction), so the values equal steady_clock::now's; 10 MHz,
        // what Windows 10 and later report, is the same as a multiply
        const int64_t ns = f == 10000000 ? c.QuadPart * 100
                                         : c.QuadPart / f * 1000000000 + c.QuadPart % f * 1000000000 / f;
        return std::chrono::steady_clock::time_point(std::chrono::nanoseconds(ns));
    }

    bool waitMs(std::condition_variable &cv, std::unique_lock<std::mutex> &lock, unsigned long ms) noexcept
    {
        // libc++'s condition_variable and mutex are a CONDITION_VARIABLE and an SRWLOCK on Windows (what its own
        // __libcpp_condvar_timedwait passes); the lock stays held across the call as the wait expects
        return SleepConditionVariableSRW(reinterpret_cast<PCONDITION_VARIABLE>(cv.native_handle()),
                                         reinterpret_cast<PSRWLOCK>(lock.mutex()->native_handle()), ms, 0) != 0;
    }
}
#endif

// ---- [gta-recomp] thread placement on fast / slow cores (ps2_thread_placement.h; docs/ANDROID.md "Speed and memory") --
#include "runtime/ps2_thread_placement.h"
#if defined(__linux__)
#include <sched.h>
#include <fstream>
#include <mutex>
#endif

namespace ps2x
{
#if defined(__linux__)
    namespace
    {
        void setMask(uint64_t mask, const char *who)
        {
            cpu_set_t set;
            CPU_ZERO(&set);
            for (int cpu = 0; cpu < 64; ++cpu)
                if ((mask >> cpu) & 1u)
                    CPU_SET(cpu, &set);
            if (sched_setaffinity(0, sizeof(set), &set) != 0)
                std::fprintf(stderr, "[thread] %s: sched_setaffinity failed\n", who);
        }
    }
#endif

    void unplaceThisThread()
    {
#if defined(__linux__)
        const char *e = std::getenv("PS2X_THREAD_PLACEMENT");
        if (!e || !*e || std::strcmp(e, "off") == 0)
            return; // no spec: nothing placed, nothing to undo
        placeThisThread(ThreadRole::Count); // a spec's "any": every core
#endif
    }

    void placeThisThread(ThreadRole role)
    {
#if defined(__linux__)
        static const Placement placement = [] {
            std::vector<int> capacity;
            for (int cpu = 0; cpu < 64; ++cpu)
            {
                std::ifstream f("/sys/devices/system/cpu/cpu" + std::to_string(cpu) + "/cpu_capacity");
                int c = 0;
                if (!(f >> c))
                    break;
                capacity.push_back(c);
            }
            const char *e = std::getenv("PS2X_THREAD_PLACEMENT");
            const Placement p = choosePlacement(capacity, e ? e : "");
            std::string line;
            for (int r = 0; r < static_cast<int>(ThreadRole::Count); ++r)
            {
                const CoreSet s = p.role[r];
                line += std::string(line.empty() ? "" : ", ") + threadRoleName(static_cast<ThreadRole>(r)) + " " +
                        (s == CoreSet::Fast ? "fast" : s == CoreSet::Slow ? "slow" : "any");
            }
            if (p.fast)
                std::fprintf(stderr, "[thread] placement: fast cores 0x%llx, slow 0x%llx: %s%s\n",
                             static_cast<unsigned long long>(p.fast), static_cast<unsigned long long>(p.slow), line.c_str(),
                             e && *e ? " (PS2X_THREAD_PLACEMENT)" : "");
            return p;
        }();
        // ThreadRole::Count: no role (unplaceThisThread) - every core under a spec
        const uint64_t mask = role == ThreadRole::Count ? (placement.spec ? (placement.fast | placement.slow) : 0) : placement.mask(role);
        if (mask)
            setMask(mask, role == ThreadRole::Count ? "a new thread" : threadRoleName(role));
#else
        (void)role;
#endif
    }

    // [gta-recomp] the clock's cost (ps2_host_std.h)
    bool fewClockReadsFor(double readNs, const char *env) noexcept
    {
        if (env && std::strcmp(env, "all") == 0)
            return false;
        if (env && std::strcmp(env, "few") == 0)
            return true;
        return readNs > 400.0;
    }

    bool fewClockReads() noexcept
    {
        static const bool few = [] {
            const char *env = std::getenv("PS2X_CLOCK_READS");
            // the cheapest of 8 groups of 32 reads: one preemption inside a ~3 us group must not make a 100 ns clock look
            // slow
            double ns = 1e12;
            volatile int64_t sink = 0;
            for (int g = 0; g < 8; ++g)
            {
                constexpr int kReads = 32;
                const auto t0 = hostNow();
                for (int i = 0; i < kReads; ++i)
                    sink = sink + (hostNow().time_since_epoch().count() & 1);
                ns = std::min(ns, std::chrono::duration<double, std::nano>(hostNow() - t0).count() / (kReads + 1));
            }
            const bool result = fewClockReadsFor(ns, env);
            if (result || env)
                std::fprintf(stderr, "[clock] a precise read costs %.0f ns: %s (PS2X_CLOCK_READS=all|few)\n", ns,
                             result ? "hot paths read it less often" : "every read");
            return result;
        }();
        return few;
    }

    uint64_t coarseNowNs() noexcept
    {
#if defined(__linux__)
        struct timespec t;
        if (clock_gettime(CLOCK_MONOTONIC_COARSE, &t) == 0)
            return static_cast<uint64_t>(t.tv_sec) * 1000000000ull + static_cast<uint64_t>(t.tv_nsec);
#endif
        return static_cast<uint64_t>(
            std::chrono::duration_cast<std::chrono::nanoseconds>(hostNow().time_since_epoch()).count());
    }
}
