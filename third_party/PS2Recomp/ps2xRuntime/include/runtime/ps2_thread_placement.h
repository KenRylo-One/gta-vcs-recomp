// [gta-recomp] Where the game's heavy threads run on a CPU with fast and slow cores (phones: docs/ANDROID.md
// "Speed and memory"). Linux's scheduler judges a thread by its load scaled to the core it is on: half a slow core
// looks light, so the GS stage and the render worker stayed on a Helio G90T's slow cores while they were the frame's
// limit. The policy here is a pure function of the cores' capacities (/sys/devices/system/cpu/cpuN/cpu_capacity) -
// VCS_SELFTEST checks it on the phones' tables - and ps2x::placeThisThread applies it (sched_setaffinity; Linux /
// Android only, nothing elsewhere).
#pragma once

#include <cstdint>
#include <string>
#include <vector>

namespace ps2x
{
    enum class ThreadRole : int
    {
        Game = 0,     // the EE (the generated code)
        GsStage,      // the GS front end and frame building
        RenderWorker, // render submission (the RHI calls)
        Main,         // the window, input, present
        Count
    };

    constexpr const char *threadRoleName(ThreadRole r)
    {
        return r == ThreadRole::Game ? "game" : r == ThreadRole::GsStage ? "gs" : r == ThreadRole::RenderWorker ? "worker" : "main";
    }

    enum class CoreSet : int
    {
        Any = 0, // no affinity: the scheduler's choice
        Fast,
        Slow
    };

    struct Placement
    {
        uint64_t fast = 0, slow = 0;                                       // the core masks (bit N: cpuN)
        CoreSet role[static_cast<int>(ThreadRole::Count)] = {};           // each role's set
        bool spec = false;                                                 // set by a spec (PS2X_THREAD_PLACEMENT)
        // A role's cores; 0: leave the thread as it is. Under a spec a role left "any" gets every core, not the mask it
        // inherited: Linux gives a new thread its creator's mask, so a placed creator would hold it
        uint64_t mask(ThreadRole r) const
        {
            const CoreSet s = role[static_cast<int>(r)];
            return s == CoreSet::Fast ? fast : s == CoreSet::Slow ? slow : spec ? (fast | slow) : 0;
        }
    };

    // The fast cores: capacity at least 60 % of the largest (a Snapdragon 8 Gen 3's 1024 / 897 / 842 against 369; a Helio G90T's
    // 1024 against 435). Fewer than two cores, cores all alike (a PC, or no capacities): no placement (masks 0).
    // `spec`: "off" / "" (auto) / a list "game:fast,gs:fast,worker:slow,main:any" - each role's set; roles left out: any.
    // Auto (no spec): nothing - the scheduler's own choice; a mask gained nothing on the phones (docs/ANDROID.md
    // "Speed and memory"). A spec places threads, for experiments. Only ps2x::Thread unplaces
    // itself: std::threads, SDL's and the driver's threads made by a placed thread keep its mask under a spec.
    inline Placement choosePlacement(const std::vector<int> &capacity, const std::string &spec)
    {
        Placement p;
        if (spec == "off")
            return p;
        int maxCap = 0, minCap = 1 << 30;
        for (int c : capacity)
        {
            maxCap = c > maxCap ? c : maxCap;
            minCap = c < minCap ? c : minCap;
        }
        if (capacity.size() < 2 || capacity.size() > 64 || maxCap <= 0 || minCap == maxCap)
            return p; // alike, or unknown
        for (size_t i = 0; i < capacity.size(); ++i)
            (capacity[i] * 10 >= maxCap * 6 ? p.fast : p.slow) |= uint64_t(1) << i;
        if (!spec.empty())
        {
            p.spec = true;
            // "role:set" pairs, comma-separated
            size_t pos = 0;
            while (pos < spec.size())
            {
                const size_t end = spec.find(',', pos) == std::string::npos ? spec.size() : spec.find(',', pos);
                const std::string item = spec.substr(pos, end - pos);
                const size_t colon = item.find(':');
                if (colon != std::string::npos)
                {
                    const std::string role = item.substr(0, colon), set = item.substr(colon + 1);
                    for (int r = 0; r < static_cast<int>(ThreadRole::Count); ++r)
                        if (role == threadRoleName(static_cast<ThreadRole>(r)))
                            p.role[r] = set == "fast" ? CoreSet::Fast : set == "slow" ? CoreSet::Slow : CoreSet::Any;
                }
                pos = end + 1;
            }
            return p;
        }
        return p; // the masks found, no role placed
    }

    // The calling thread to its role's cores (PS2X_THREAD_PLACEMENT: off / a spec as above; once, a log line with the
    // cores and the roles). Nothing on a CPU with cores all alike, and nothing outside Linux / Android.
    void placeThisThread(ThreadRole role);

    // Under a spec: the calling thread back on every core (a new ps2x::Thread does this first, so it does not keep its
    // creator's placement). Nothing without a spec.
    void unplaceThisThread();
}
