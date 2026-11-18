// Crash reporting: uncaught C++ exceptions, abort() and SEH exceptions (Windows) / fatal signals (Linux, macOS) print the
// reason and the host stack to stderr before the process dies. Windows symbolizes with dbghelp; Linux prints each
// frame as module + offset (and the symbol dladdr knows: the exe is linked -rdynamic) and an llvm-symbolizer command
// for file and line (docs/LINUX.md).
#include "crash.h"

#include <algorithm>
#include <atomic>
#include <cstdarg>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <csignal>
#include <cstdint>
#include <exception>
#include <initializer_list>

#if defined(_WIN32)
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <dbghelp.h>
#include "win_symbols.h"
#elif defined(__linux__) || defined(__APPLE__)
#include <dlfcn.h>
#include <unistd.h>
#if defined(__ANDROID__)
// bionic has backtrace() only from API 33 (we target 30): the unwinder's own walk. The report goes straight to logcat:
// stderr reaches it through a pipe and a thread (src/platform/android_host.cpp) that may not run again after a fault.
#include <android/log.h>
#include <unwind.h>
#else
#include <execinfo.h>
#endif
#if defined(__APPLE__)
#include <pthread.h>
#include <sys/ucontext.h> // <ucontext.h> wants _XOPEN_SOURCE on macOS
#else
#include <ucontext.h>
#include <sys/syscall.h>
#endif
#define VCS_CRASH_POSIX 1
#endif

namespace vcs
{
    namespace
    {
#if defined(_WIN32)
#define VCS_REPORT(...) std::fprintf(stderr, __VA_ARGS__)
#endif
#if defined(_WIN32)
        void printStack(CONTEXT *context)
        {
            HANDLE process = GetCurrentProcess();
            SymSetOptions(SYMOPT_UNDNAME | SYMOPT_DEFERRED_LOADS | SYMOPT_LOAD_LINES);
            SymInitialize(process, nullptr, TRUE);
            CONTEXT local{};
            if (!context)
            {
                RtlCaptureContext(&local);
                context = &local;
            }
            STACKFRAME64 frame{};
            frame.AddrPC.Offset = context->Rip;
            frame.AddrFrame.Offset = context->Rbp;
            frame.AddrStack.Offset = context->Rsp;
            frame.AddrPC.Mode = frame.AddrFrame.Mode = frame.AddrStack.Mode = AddrModeFlat;
            for (int i = 0; i < 40; ++i)
            {
                if (!StackWalk64(IMAGE_FILE_MACHINE_AMD64, process, GetCurrentThread(), &frame, context, nullptr,
                                 SymFunctionTableAccess64, SymGetModuleBase64, nullptr) ||
                    frame.AddrPC.Offset == 0)
                    break;
                alignas(SYMBOL_INFO) char buffer[sizeof(SYMBOL_INFO) + 256];
                auto *sym = reinterpret_cast<SYMBOL_INFO *>(buffer);
                sym->SizeOfStruct = sizeof(SYMBOL_INFO);
                sym->MaxNameLen = 255;
                DWORD64 disp = 0;
                IMAGEHLP_LINE64 line{sizeof(line)};
                DWORD lineDisp = 0;
                const bool haveSym = symFromAddr(process, frame.AddrPC.Offset, &disp, sym);
                const bool haveLine = SymGetLineFromAddr64(process, frame.AddrPC.Offset, &lineDisp, &line);
                std::fprintf(stderr, "[crash]   #%02d %016llx %s+0x%llx %s:%lu\n", i,
                             static_cast<unsigned long long>(frame.AddrPC.Offset), haveSym ? sym->Name : "?",
                             static_cast<unsigned long long>(disp), haveLine ? line.FileName : "",
                             haveLine ? line.LineNumber : 0ul);
            }
            std::fflush(stderr);
        }

        // First-chance faults (seen before any handler or a later __fastfail): log the first few.
        LONG WINAPI onFirstChance(EXCEPTION_POINTERS *info)
        {
            const DWORD code = info->ExceptionRecord->ExceptionCode;
            if (code != EXCEPTION_ACCESS_VIOLATION && code != EXCEPTION_ILLEGAL_INSTRUCTION &&
                code != EXCEPTION_INT_DIVIDE_BY_ZERO && code != EXCEPTION_STACK_OVERFLOW && code != 0xC0000409u)
                return EXCEPTION_CONTINUE_SEARCH;
            static volatile LONG reported = 0;
            if (InterlockedIncrement(&reported) > 3)
                return EXCEPTION_CONTINUE_SEARCH;
            std::fprintf(stderr, "[crash] first-chance exception 0x%08lx at %p (thread %lu)", code,
                         info->ExceptionRecord->ExceptionAddress, GetCurrentThreadId());
            if (code == EXCEPTION_ACCESS_VIOLATION && info->ExceptionRecord->NumberParameters >= 2)
                std::fprintf(stderr, " %s 0x%llx", info->ExceptionRecord->ExceptionInformation[0] ? "writing" : "reading",
                             static_cast<unsigned long long>(info->ExceptionRecord->ExceptionInformation[1]));
            std::fprintf(stderr, "\n");
            printStack(info->ContextRecord);
            return EXCEPTION_CONTINUE_SEARCH;
        }

        // The CRT's invalid-parameter path ends in __fastfail (0xC0000409) without any exception.
        void onInvalidParameter(const wchar_t *expression, const wchar_t *function, const wchar_t *file, unsigned int line,
                                uintptr_t)
        {
            std::fprintf(stderr, "[crash] CRT invalid parameter (%ls in %ls at %ls:%u)\n", expression ? expression : L"?",
                         function ? function : L"?", file ? file : L"?", line);
            printStack(nullptr);
            std::_Exit(3);
        }

        LONG WINAPI onUnhandled(EXCEPTION_POINTERS *info)
        {
            std::fprintf(stderr, "[crash] unhandled exception 0x%08lx at %p\n", info->ExceptionRecord->ExceptionCode,
                         info->ExceptionRecord->ExceptionAddress);
            printStack(info->ContextRecord);
            return EXCEPTION_CONTINUE_SEARCH;
        }
#elif VCS_CRASH_POSIX
#if defined(__ANDROID__)
        // Lines for logcat: the printf pieces of one line collected, written when the line ends. Static buffer: no
        // allocation in a signal handler.
        char g_line[1024];
        size_t g_lineLength = 0;

        __attribute__((format(printf, 1, 2))) void report(const char *format, ...)
        {
            va_list args;
            va_start(args, format);
            const int n = std::vsnprintf(g_line + g_lineLength, sizeof(g_line) - g_lineLength, format, args);
            va_end(args);
            if (n > 0)
                g_lineLength = std::min(sizeof(g_line) - 1, g_lineLength + size_t(n));
            if (g_lineLength && g_line[g_lineLength - 1] == '\n')
            {
                g_line[g_lineLength - 1] = 0;
                __android_log_write(ANDROID_LOG_FATAL, "VCS", g_line);
                g_lineLength = 0;
            }
        }
#define VCS_REPORT(...) report(__VA_ARGS__)

        struct UnwindFrames
        {
            void **frames;
            int count, max;
        };

        _Unwind_Reason_Code collectFrame(_Unwind_Context *context, void *arg)
        {
            auto *state = static_cast<UnwindFrames *>(arg);
            const uintptr_t pc = _Unwind_GetIP(context);
            if (pc && state->count < state->max)
                state->frames[state->count++] = reinterpret_cast<void *>(pc);
            return state->count < state->max ? _URC_NO_REASON : _URC_END_OF_STACK;
        }

        int captureFrames(void **frames, int max)
        {
            UnwindFrames state{frames, 0, max};
            _Unwind_Backtrace(&collectFrame, &state);
            return state.count;
        }

        struct sigaction g_previous[32]; // the handlers before ours (debuggerd's): chained to after the report
#else
#define VCS_REPORT(...) std::fprintf(stderr, __VA_ARGS__)
        int captureFrames(void **frames, int max) { return backtrace(frames, max); }
#endif

        // Frames as "module+0xoffset (symbol+0xoffset)", then one llvm-symbolizer (macOS: atos) line per module seen. Called from
        // signal handlers: no allocation; dladdr is not async-signal-safe in theory, but the process is ending anyway.
        void printStack(void *faultPc)
        {
            void *frames[64];
            int n = captureFrames(frames, 64);
            int first = 0;
            if (faultPc) // skip the handler and the signal trampoline: start at the faulting instruction
                for (int i = 0; i < n; ++i)
                    if (frames[i] == faultPc)
                    {
                        first = i;
                        break;
                    }
            const char *modules[8] = {};
            for (int i = first; i < n; ++i)
            {
                Dl_info info{};
                const bool known = dladdr(frames[i], &info) != 0 && info.dli_fname;
                const unsigned long long off = known ? reinterpret_cast<uintptr_t>(frames[i]) - reinterpret_cast<uintptr_t>(info.dli_fbase) : 0;
                VCS_REPORT("[crash]   #%02d %016llx %s+0x%llx", i - first,
                             static_cast<unsigned long long>(reinterpret_cast<uintptr_t>(frames[i])), known ? info.dli_fname : "?", off);
                if (known && info.dli_sname)
                    VCS_REPORT(" (%s+0x%llx)", info.dli_sname,
                                 static_cast<unsigned long long>(reinterpret_cast<uintptr_t>(frames[i]) - reinterpret_cast<uintptr_t>(info.dli_saddr)));
                VCS_REPORT("\n");
                for (const char *&m : modules)
                    if (known && (!m || m == info.dli_fname))
                    {
                        m = info.dli_fname;
                        break;
                    }
            }
            for (const char *m : modules)
            {
                if (!m)
                    break;
#if defined(__APPLE__)
                // atos takes the run's load address and the addresses as they were (macOS loads at a random slide)
                Dl_info base{};
                for (int i = first; i < n; ++i)
                    if (dladdr(frames[i], &base) && base.dli_fname == m)
                        break;
                VCS_REPORT("[crash] file and line: atos -o %s -l 0x%llx", m,
                             static_cast<unsigned long long>(reinterpret_cast<uintptr_t>(base.dli_fbase)));
#else
                VCS_REPORT("[crash] file and line: llvm-symbolizer -e %s", m);
#endif
                for (int i = first; i < n; ++i)
                {
                    Dl_info info{};
                    if (dladdr(frames[i], &info) && info.dli_fname == m)
                    {
                        // the return address minus one: the call, not the instruction after it (not for the fault)
                        const uintptr_t back = i == first && faultPc ? 0 : 1;
#if defined(__APPLE__)
                        VCS_REPORT(" 0x%llx", static_cast<unsigned long long>(reinterpret_cast<uintptr_t>(frames[i]) - back));
#else
                        VCS_REPORT(" 0x%llx",
                                     static_cast<unsigned long long>(reinterpret_cast<uintptr_t>(frames[i]) - reinterpret_cast<uintptr_t>(info.dli_fbase) - back));
#endif
                    }
                }
                VCS_REPORT("\n");
            }
            std::fflush(stderr);
        }

        void onFatalSignal(int sig, siginfo_t *info, void *context)
        {
#if defined(__ANDROID__)
            // one report: a second thread faulting meanwhile (or a fault inside the report) goes straight on to
            // debuggerd, instead of mixing its lines into the first's buffer
            static std::atomic_flag reporting = ATOMIC_FLAG_INIT;
            if (reporting.test_and_set())
            {
                sigaction(sig, &g_previous[sig], nullptr);
                if (!info || info->si_code <= 0)
                    raise(sig);
                return;
            }
#else
            static volatile sig_atomic_t inside = 0;
            if (inside) // a fault while reporting one: just go
                _exit(128 + sig);
            inside = 1;
#endif
            const ucontext_t *uc = static_cast<const ucontext_t *>(context);
#if defined(__APPLE__) && defined(__aarch64__)
            void *pc = uc && uc->uc_mcontext ? reinterpret_cast<void *>(uc->uc_mcontext->__ss.__pc) : nullptr;
#elif defined(__APPLE__)
            void *pc = uc && uc->uc_mcontext ? reinterpret_cast<void *>(uc->uc_mcontext->__ss.__rip) : nullptr;
#elif defined(__aarch64__) // Linux on ARM, Android
            void *pc = uc ? reinterpret_cast<void *>(uc->uc_mcontext.pc) : nullptr;
#else
            void *pc = uc ? reinterpret_cast<void *>(uc->uc_mcontext.gregs[REG_RIP]) : nullptr;
#endif
            const char *name = sig == SIGSEGV ? "SIGSEGV" : sig == SIGBUS ? "SIGBUS" : sig == SIGILL ? "SIGILL" : sig == SIGFPE ? "SIGFPE" : "signal";
            VCS_REPORT("[crash] %s at %p", name, pc);
            if ((sig == SIGSEGV || sig == SIGBUS) && info)
                VCS_REPORT(" %s address %p", info->si_code == SEGV_ACCERR ? "no access to" : "bad", info->si_addr);
#if defined(__APPLE__)
            uint64_t tid = 0;
            pthread_threadid_np(nullptr, &tid);
            VCS_REPORT(" (thread %llu)\n", static_cast<unsigned long long>(tid));
#else
            VCS_REPORT(" (thread %ld)\n", static_cast<long>(syscall(SYS_gettid)));
#endif
            printStack(pc);
#if defined(__ANDROID__)
            // the handler before ours (debuggerd's, which writes the tombstone): put back, and the faulting instruction
            // runs again into it with the real context. A signal someone sent (not a fault) is raised again instead.
            if (sig > 0 && sig < 32)
                sigaction(sig, &g_previous[sig], nullptr);
            if (!info || info->si_code <= 0)
                raise(sig);
            return;
#else
            // the default action: the exit status (and a core dump where enabled) say what happened
            signal(sig, SIG_DFL);
            raise(sig);
#endif
        }

#endif

        void onTerminate()
        {
            VCS_REPORT("[crash] std::terminate");
            if (auto ep = std::current_exception())
            {
                try
                {
                    std::rethrow_exception(ep);
                }
                catch (const std::exception &e)
                {
                    VCS_REPORT(": %s", e.what());
                }
                catch (...)
                {
                    VCS_REPORT(": non-std exception");
                }
            }
            VCS_REPORT("\n");
#if defined(_WIN32) || VCS_CRASH_POSIX
            printStack(nullptr);
#endif
#if defined(__ANDROID__)
            std::abort(); // through onAbortSignal to debuggerd: the tombstone and the abort message
#else
            std::_Exit(3);
#endif
        }

#if defined(__ANDROID__)
        // abort() (FORTIFY, the heap's checks, CheckJNI, onTerminate): reported, then debuggerd's handler put back and
        // the signal raised again - it arrives when this returns, so the tombstone is written as without us
        void onAbortSignal(int sig, siginfo_t *, void *)
        {
            VCS_REPORT("[crash] abort()\n");
            printStack(nullptr);
            sigaction(sig, &g_previous[sig], nullptr);
            raise(sig);
        }
#else
        void onAbort(int)
        {
            VCS_REPORT("[crash] abort()\n");
#if defined(_WIN32) || VCS_CRASH_POSIX
            printStack(nullptr);
#endif
            std::_Exit(3);
        }
#endif
    }

    // not inlined, not optimised away: the fault must be a real store at a known function (the report names it)
    __attribute__((noinline)) void crashTestWrite(volatile int *target)
    {
        *target = 0x5A5A;
    }

    void installCrashHandlers()
    {
        std::set_terminate(&onTerminate);
#if !defined(__ANDROID__) // Android: a sigaction below, chained to debuggerd's
        std::signal(SIGABRT, &onAbort);
#endif
#if defined(_WIN32)
        _set_abort_behavior(0, _WRITE_ABORT_MSG | _CALL_REPORTFAULT);
        SetUnhandledExceptionFilter(&onUnhandled);
        _set_invalid_parameter_handler(&onInvalidParameter);
        if (std::getenv("VCS_CRASH_FIRST_CHANCE"))
            AddVectoredExceptionHandler(1, &onFirstChance);
#elif VCS_CRASH_POSIX
        // the handler runs on its own stack, so a stack overflow is reported too (the main thread's; other threads
        // report on their own stack)
        static char altStack[64 * 1024];
        stack_t ss{};
        ss.ss_sp = altStack;
        ss.ss_size = sizeof(altStack);
        sigaltstack(&ss, nullptr);
        void *warm[1];
        captureFrames(warm, 1); // loads the unwinder now, not inside a signal handler
        struct sigaction sa{};
        sa.sa_sigaction = &onFatalSignal;
        sa.sa_flags = SA_SIGINFO | SA_ONSTACK;
        sigemptyset(&sa.sa_mask);
        for (int sig : {SIGSEGV, SIGBUS, SIGILL, SIGFPE})
        {
#if defined(__ANDROID__)
            sigaction(sig, &sa, &g_previous[sig]);
#else
            sigaction(sig, &sa, nullptr);
#endif
        }
#if defined(__ANDROID__)
        struct sigaction abortAction{};
        abortAction.sa_sigaction = &onAbortSignal;
        abortAction.sa_flags = SA_SIGINFO | SA_ONSTACK;
        sigemptyset(&abortAction.sa_mask);
        sigaction(SIGABRT, &abortAction, &g_previous[SIGABRT]);
#endif
#endif
        // VCS_CRASH_TEST=1: a write through a null pointer right here - the handlers' check (tools/tests/test_crash.py,
        // tools/android.py crash-test)
        const char *test = std::getenv("VCS_CRASH_TEST");
        if (test && std::strcmp(test, "abort") == 0) // the abort path (FORTIFY, heap checks, std::terminate)
        {
            std::fprintf(stderr, "[crash-test] abort()\n");
            std::fflush(stderr);
            std::abort();
        }
        if (test && test[0] == '1')
        {
            std::fprintf(stderr, "[crash-test] writing through a null pointer\n");
            std::fflush(stderr);
            // the address from the variable's text after "1" (empty: 0), so no optimiser can see a constant null and
            // turn the store into a trap instruction
            crashTestWrite(reinterpret_cast<volatile int *>(static_cast<uintptr_t>(std::strtoull(test + 1, nullptr, 10))));
        }
    }
}
