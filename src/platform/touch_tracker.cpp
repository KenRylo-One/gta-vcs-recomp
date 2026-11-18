// The fingers between frames (platform.h TouchTracker): pure bookkeeping, no SDL, so the self-test checks it.
#include "platform/platform.h"

#include <algorithm>

namespace platform
{
    void TouchTracker::down(int64_t source, float x, float y)
    {
        // a new finger, even with the id of one lifted a moment ago (that one is still delivered once)
        Entry e;
        e.source = source;
        e.point = {next++, x, y};
        entries.push_back(e);
    }

    void TouchTracker::move(int64_t source, float x, float y)
    {
        for (Entry &e : entries)
            if (e.source == source && !e.lifted)
            {
                e.point.x = x;
                e.point.y = y;
            }
    }

    void TouchTracker::up(int64_t source)
    {
        for (Entry &e : entries)
            if (e.source == source)
                e.lifted = true;
    }

    size_t TouchTracker::take(TouchPoint *out, size_t max)
    {
        size_t n = 0;
        for (const Entry &e : entries)
            if (n < max)
                out[n++] = e.point;
        entries.erase(std::remove_if(entries.begin(), entries.end(), [](const Entry &e) { return e.lifted; }), entries.end());
        return n;
    }
}
