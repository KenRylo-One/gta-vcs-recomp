// A finger as the mouse (the phone launcher's platform_android.cpp; pure, so the PC's --self-test checks it). A touch has
// no hover before it, and ui::interact clicks the widget that was under the pointer the frame before the press: so the
// finger lands first (a frame of hover), the press comes at the next frame, and a lift in between waits for the press's
// frame to pass. A second tap that lands before the first one's release waits for that release.
#pragma once

namespace platform::touch
{
    enum class Phase
    {
        None,
        PressNext,        // landed: the press at the next frame
        PressThenRelease, // landed and lifted within one frame: the press, then the release a frame later
        Pressed,          // the press delivered: a lift releases at once
        ReleaseNext,      // the release at the next frame
    };

    struct State
    {
        Phase phase = Phase::None;
        bool queued = false; // a new landing while the last tap still finishes
    };

    struct Step
    {
        bool press = false, release = false;
    };

    // the finger lands
    inline void down(State &s)
    {
        if (s.phase == Phase::PressThenRelease || s.phase == Phase::ReleaseNext)
            s.queued = true;
        else
            s.phase = Phase::PressNext;
    }

    // the finger lifts: a release now (the press was in an earlier frame), or later
    inline Step up(State &s)
    {
        Step now;
        if (s.queued) // the queued tap lifted too: it is dropped (two taps inside one frame are one)
            s.queued = false;
        else if (s.phase == Phase::PressNext)
            s.phase = Phase::PressThenRelease;
        else if (s.phase == Phase::Pressed)
        {
            now.release = true;
            s.phase = Phase::None;
        }
        return now;
    }

    // the system took the gesture, or the window lost the focus: no click
    inline void cancel(State &s) { s = State(); }

    // at a frame's end: what the next frame sees
    inline Step frameEnd(State &s)
    {
        Step next;
        switch (s.phase)
        {
        case Phase::PressNext:
            next.press = true;
            s.phase = Phase::Pressed;
            break;
        case Phase::PressThenRelease:
            next.press = true;
            s.phase = Phase::ReleaseNext;
            break;
        case Phase::ReleaseNext:
            next.release = true;
            s.phase = s.queued ? Phase::PressNext : Phase::None;
            s.queued = false;
            break;
        default: break;
        }
        return next;
    }

    inline bool pending(const State &s) { return s.phase != Phase::None && s.phase != Phase::Pressed; }
}
