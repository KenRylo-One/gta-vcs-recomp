// The touch pad (vcs_touch.h; docs/ANDROID.md "Controls and sound", docs/CONTROLS.md "Touch").
#include "game/vcs_touch.h"

#include "platform/platform.h"
#include "settings/settings.h"
#include "ui/settings_menu.h"
#include "ui/trainer_menu.h"

#include "imgui.h"

#include <algorithm>
#include <atomic>
#include <cfloat>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <mutex>
#include <string>

namespace vcs::touch
{
    Layout makeLayout(float width, float height, float scale)
    {
        Layout l;
        l.width = width;
        l.height = height;
        // a screen narrower than 16:10 has no side bands for the controls: there they stop growing at 100 % (above it
        // the D-pad met SELECT on 4:3 - the self-test checks every hit circle)
        const float most = width < height * 1.6f ? 1.0f : kMaxSize / 100.0f;
        const float u = height, s = std::clamp(scale, kMinSize / 100.0f, most), m = 0.03f * u;
        auto add = [&](Kind kind, uint16_t mask, float x, float y, float r, const char *label) {
            l.controls.push_back({kind, mask, x, y, r, label});
        };
        // the face buttons, a diamond in the bottom right corner
        // off: neighbours 0.198 u apart, their hit circles need 0.1875 (0.125 overlapped them - the self-test)
        const float rFace = 0.075f * u * s, off = 0.14f * u * s;
        const float fx = width - (off + rFace + 0.05f * u), fy = height - (off + rFace + 0.07f * u);
        add(Kind::Button, kTriangle, fx, fy - off, rFace, "Triangle");
        add(Kind::Button, kCross, fx, fy + off, rFace, "Cross");
        add(Kind::Button, kSquare, fx - off, fy, rFace, "Square");
        add(Kind::Button, kCircle, fx + off, fy, rFace, "Circle");
        // the shoulders, in the top corners
        const float rSh = 0.065f * u * s;
        add(Kind::Button, kL2, m + rSh, m + rSh, rSh, "L2");
        add(Kind::Button, kL1, m + rSh, m + 3.6f * rSh, rSh, "L1");
        add(Kind::Button, kR2, width - m - rSh, m + rSh, rSh, "R2");
        add(Kind::Button, kR1, width - m - rSh, m + 3.6f * rSh, rSh, "R1");
        // the d-pad beside the left shoulders
        const float rD = 0.05f * u * s, dx = m + 2.0f * rSh + 0.08f * u + 2.1f * rD, dy = m + 3.3f * rD;
        add(Kind::Button, kUp, dx, dy - 2.1f * rD, rD, "Up");
        add(Kind::Button, kDown, dx, dy + 2.1f * rD, rD, "Down");
        add(Kind::Button, kLeft, dx - 2.1f * rD, dy, rD, "Left");
        add(Kind::Button, kRight, dx + 2.1f * rD, dy, rD, "Right");
        // Select / Start and the two icons along the top edge's middle
        const float rS = 0.045f * u * s, rI = 0.042f * u * s;
        // their spacing grows with Size like their circles (at 130 % START and TRAINER overlapped)
        add(Kind::Button, kSelect, width * 0.5f - 0.19f * u * s, m + rS, rS, "SELECT");
        add(Kind::Button, kStart, width * 0.5f + 0.19f * u * s, m + rS, rS, "START");
        add(Kind::Menu, 0, width * 0.5f - 0.07f * u * s, m + rI, rI, "MENU");
        add(Kind::Trainer, 0, width * 0.5f + 0.07f * u * s, m + rI, rI, "TRAINER");
        // the stick clicks, small, in the bottom corners
        const float r3 = 0.05f * u * s;
        add(Kind::Button, kL3, m + r3, height - m - r3, r3, "L3");
        add(Kind::Button, kR3, fx - off - rFace - 0.04f * u - r3, height - m - r3, r3, "R3");

        l.stickRadius = 0.12f * u * s;
        l.moveX = m + 0.10f * u + l.stickRadius;
        l.moveY = height - 0.10f * u - l.stickRadius;
        l.lookX = fx;                       // the camera hint: in the right band, between R1 and the face buttons
        l.lookY = (m + 4.6f * rSh + fy - off - rFace) * 0.5f;
        return l;
    }

    const Control *find(const Layout &layout, Kind kind, uint16_t mask)
    {
        for (const Control &c : layout.controls)
            if (c.kind == kind && (kind != Kind::Button || c.mask == mask))
                return &c;
        return nullptr;
    }

    namespace
    {
        bool over(const Control &c, float x, float y, float hit)
        {
            const float dx = x - c.x, dy = y - c.y, r = c.r * hit;
            return dx * dx + dy * dy <= r * r;
        }

        const Finger *findFinger(const Finger *fingers, size_t count, int64_t id)
        {
            for (size_t i = 0; i < count; ++i)
                if (fingers[i].id == id)
                    return &fingers[i];
            return nullptr;
        }

        bool contains(const std::vector<int64_t> &ids, int64_t id) { return std::find(ids.begin(), ids.end(), id) != ids.end(); }

        // the stick is anchored where its finger landed (the circle never moves while
        // held); past the edge the deflection is full in the finger's direction
        void moveStick(Stick &st, const Finger &f, float radius, float &ax, float &ay)
        {
            st.x = f.x;
            st.y = f.y;
            float dx = (f.x - st.ox) / radius, dy = (f.y - st.oy) / radius;
            const float mag = std::sqrt(dx * dx + dy * dy);
            if (mag > 1.0f)
            {
                dx /= mag;
                dy /= mag;
            }
            ax = dx;
            ay = dy;
        }
    }

    Pad update(State &state, const Layout &layout, const Finger *fingers, size_t count)
    {
        Pad pad;
        pad.touched = count > 0;
        // fingers gone: their sticks rest, their icon marks go
        if (state.move.finger >= 0 && !findFinger(fingers, count, state.move.finger))
            state.move = {};
        if (state.look.finger >= 0 && !findFinger(fingers, count, state.look.finger))
            state.look = {};
        state.icons.erase(std::remove_if(state.icons.begin(), state.icons.end(),
                                         [&](int64_t id) { return !findFinger(fingers, count, id); }),
                          state.icons.end());

        // fingers that just landed: an icon, a button, or a stick by the half of the screen
        for (size_t i = 0; i < count; ++i)
        {
            const Finger &f = fingers[i];
            if (contains(state.known, f.id))
                continue;
            bool taken = false;
            for (const Control &c : layout.controls)
                if (c.kind != Kind::Button && over(c, f.x, f.y, kHitScale))
                {
                    (c.kind == Kind::Menu ? pad.menu : pad.trainer) = true;
                    state.icons.push_back(f.id);
                    taken = true;
                    break;
                }
            for (const Control &c : layout.controls)
                taken = taken || (c.kind == Kind::Button && over(c, f.x, f.y, kHitScale));
            if (taken)
                continue;
            Stick &st = f.x < layout.width * 0.5f ? state.move : state.look;
            if (st.finger < 0)
                st = {f.id, f.x, f.y, f.x, f.y};
        }

        // every finger down: its stick, or the buttons it is over
        for (size_t i = 0; i < count; ++i)
        {
            const Finger &f = fingers[i];
            if (f.id == state.move.finger)
                moveStick(state.move, f, layout.stickRadius, pad.lx, pad.ly);
            else if (f.id == state.look.finger)
                moveStick(state.look, f, layout.stickRadius, pad.rx, pad.ry);
            else if (!contains(state.icons, f.id))
                for (const Control &c : layout.controls)
                    if (c.kind == Kind::Button && over(c, f.x, f.y, kHitScale))
                        pad.buttons |= c.mask;
        }

        state.known.clear();
        for (size_t i = 0; i < count; ++i)
            state.known.push_back(fingers[i].id);
        return pad;
    }

    void ignoreAll(State &state, const Finger *fingers, size_t count)
    {
        for (size_t i = 0; i < count; ++i)
        {
            if (!contains(state.icons, fingers[i].id))
                state.icons.push_back(fingers[i].id);
            if (!contains(state.known, fingers[i].id))
                state.known.push_back(fingers[i].id);
        }
        state.move = {};
        state.look = {};
    }

    bool shownFor(int mode, bool otherLast, bool touchedEver, bool phone, bool gamepad)
    {
        if (mode == 2)
            return true;
        return mode == 1 && !otherLast && (touchedEver || (phone && !gamepad));
    }

    uint16_t stretch(Hold &hold, uint16_t buttons, double nowMs)
    {
        uint16_t out = buttons;
        for (int b = 0; b < 16; ++b)
        {
            const uint16_t bit = static_cast<uint16_t>(1u << b);
            if ((buttons & bit) && !(hold.held & bit))
                hold.pressedAt[b] = nowMs; // a new press
            else if (!(buttons & bit) && (hold.held & bit) && nowMs - hold.pressedAt[b] < kMinPressMs)
                out |= bit; // lifted too soon: held to the minimum
        }
        hold.held = out;
        return out;
    }

    // ---- the game's side ----------------------------------------------------------------------------------------
    namespace
    {
        enum Mode
        {
            kOff = 0,
            kAuto = 1, // shown after a touch, hidden when a gamepad (or, on a PC, the keyboard) is used
            kAlways = 2,
        };
        std::atomic<int> g_mode{kAuto}, g_size{100}, g_opacity{50};
        std::atomic<bool> g_otherLast{false}; // a gamepad / the keyboard was used after the last touch
        bool g_touchedEver = false;           // main thread
        std::atomic<bool> g_visible{false};
        std::mutex g_padMutex;
        Pad g_pad;     // the game thread's (current)
        State g_state; // main thread

#if defined(__ANDROID__)
        constexpr bool kPhone = true; // no F2 / F5 keys: the icons stay whatever the setting
#else
        constexpr bool kPhone = false;
#endif

        ImU32 rgba(int r, int g, int b, float a) { return IM_COL32(r, g, b, static_cast<int>(std::clamp(a, 0.0f, 1.0f) * 255.0f)); }

        void centredText(ImDrawList *d, float x, float y, float size, ImU32 col, const char *text)
        {
            ImFont *font = ImGui::GetFont();
            const ImVec2 t = font->CalcTextSizeA(size, FLT_MAX, 0.0f, text);
            d->AddText(font, size, ImVec2(x - t.x * 0.5f, y - t.y * 0.5f), col, text);
        }

        void drawButton(ImDrawList *d, const Control &c, bool pressed, float a)
        {
            const ImVec2 o(c.x, c.y);
            d->AddCircleFilled(o, c.r, pressed ? rgba(255, 255, 255, 0.45f * a) : rgba(0, 0, 0, 0.35f * a), 32);
            d->AddCircle(o, c.r, rgba(255, 255, 255, 0.8f * a), 32, std::max(1.5f, c.r * 0.05f));
            const float k = c.r * 0.45f, w = std::max(2.0f, c.r * 0.09f);
            if (c.kind == Kind::Button)
                switch (c.mask)
                {
                case kTriangle:
                    d->AddTriangle(ImVec2(c.x, c.y - k), ImVec2(c.x + k * 0.95f, c.y + k * 0.65f),
                                   ImVec2(c.x - k * 0.95f, c.y + k * 0.65f), rgba(64, 224, 160, a), w);
                    return;
                case kCircle: d->AddCircle(o, k * 0.85f, rgba(255, 96, 96, a), 32, w); return;
                case kCross:
                    d->AddLine(ImVec2(c.x - k * 0.8f, c.y - k * 0.8f), ImVec2(c.x + k * 0.8f, c.y + k * 0.8f), rgba(128, 160, 255, a), w);
                    d->AddLine(ImVec2(c.x + k * 0.8f, c.y - k * 0.8f), ImVec2(c.x - k * 0.8f, c.y + k * 0.8f), rgba(128, 160, 255, a), w);
                    return;
                case kSquare:
                    d->AddRect(ImVec2(c.x - k * 0.75f, c.y - k * 0.75f), ImVec2(c.x + k * 0.75f, c.y + k * 0.75f),
                               rgba(255, 128, 192, a), 0.0f, 0, w);
                    return;
                case kUp:
                case kDown:
                case kLeft:
                case kRight:
                {
                    const float dx = c.mask == kLeft ? -1.0f : c.mask == kRight ? 1.0f : 0.0f;
                    const float dy = c.mask == kUp ? -1.0f : c.mask == kDown ? 1.0f : 0.0f;
                    const ImVec2 tip(c.x + dx * k, c.y + dy * k);
                    const ImVec2 b1(c.x - dx * k * 0.6f + dy * k * 0.8f, c.y - dy * k * 0.6f + dx * k * 0.8f);
                    const ImVec2 b2(c.x - dx * k * 0.6f - dy * k * 0.8f, c.y - dy * k * 0.6f - dx * k * 0.8f);
                    d->AddTriangleFilled(tip, b1, b2, rgba(255, 255, 255, 0.9f * a));
                    return;
                }
                default: break;
                }
            centredText(d, c.x, c.y, c.r * (std::strlen(c.label) > 3 ? 0.5f : 0.75f), rgba(255, 255, 255, 0.95f * a), c.label);
        }

        void drawStick(ImDrawList *d, const Stick &st, float restX, float restY, float radius, float ax, float ay, float a,
                       const char *label)
        {
            const bool held = st.finger >= 0;
            if (!held && !label[0])
                return;
            const ImVec2 o(held ? st.ox : restX, held ? st.oy : restY);
            d->AddCircleFilled(o, radius, rgba(0, 0, 0, (held ? 0.30f : 0.18f) * a), 48);
            d->AddCircle(o, radius, rgba(255, 255, 255, (held ? 0.8f : 0.45f) * a), 48, std::max(1.5f, radius * 0.03f));
            d->AddCircleFilled(ImVec2(o.x + ax * radius, o.y + ay * radius), radius * 0.42f,
                               rgba(255, 255, 255, (held ? 0.55f : 0.3f) * a), 32);
            if (!held)
                centredText(d, o.x, o.y + radius * 1.25f, radius * 0.22f, rgba(255, 255, 255, 0.5f * a), label);
        }
    }

    void registerSettings()
    {
        using settings::Type;
        settings::Spec s;
        s.key = "touch.mode";
        s.page = "Touch";
        s.section = "Touch pad";
        s.label = "Touch controls";
        s.help = "An on-screen PS2 controller: a move stick on the left (where your thumb lands), a camera stick on the "
                 "right, the buttons where a DualShock has them. Auto: shown after a touch, hidden while a gamepad is used. "
                 "On a phone the MENU and TRAINER icons at the top stay in any case.";
        s.type = Type::Choice;
        s.choices = {{"Off", kOff}, {"Auto", kAuto}, {"Always", kAlways}};
        s.defaultValue = kAuto;
        s.env = "VCS_TOUCH";
        s.onChange = [](int v) { g_mode.store(v, std::memory_order_relaxed); };
        settings::add(s);

        s = {};
        s.key = "touch.size";
        s.page = "Touch";
        s.section = "Touch pad";
        s.label = "Size";
        s.help = "The buttons and sticks, bigger or smaller (100%: for a phone's screen). A screen narrower than 16:10 (4:3, "
                 "3:2) has no room beside the picture: there they stop growing at 100%.";
        s.type = Type::Integer;
        s.min = kMinSize;
        s.max = kMaxSize; // larger: hit circles overlap on a phone (VCS_SELFTEST checks the layout)
        s.format = "%d%%";
        s.defaultValue = 100;
        s.onChange = [](int v) { g_size.store(v, std::memory_order_relaxed); };
        settings::add(s);

        s = {};
        s.key = "touch.opacity";
        s.page = "Touch";
        s.section = "Touch pad";
        s.label = "Opacity";
        s.help = "How strongly the controls are drawn over the picture.";
        s.type = Type::Integer;
        s.min = 10;
        s.max = 100;
        s.format = "%d%%";
        s.defaultValue = 50;
        s.onChange = [](int v) { g_opacity.store(v, std::memory_order_relaxed); };
        settings::add(s);
    }

    void onHostFrame(bool blocked)
    {
        int w = 0, h = 0;
        platform::windowSize(w, h);
        if (w <= 0 || h <= 0)
            return;
        constexpr size_t kMaxFingers = 10;
        platform::TouchPoint points[kMaxFingers];
        Finger fingers[kMaxFingers];
        const size_t n = platform::touches(points, kMaxFingers);
        for (size_t i = 0; i < n; ++i)
            fingers[i] = {points[i].id, points[i].x, points[i].y};
        const int mode = g_mode.load(std::memory_order_relaxed);
        // a PC that was never touched: nothing to do (no layout, no log line, nothing drawn)
        if (!kPhone && !g_touchedEver && n == 0 && mode != kAlways)
            return;
        const int size = std::clamp(g_size.load(std::memory_order_relaxed), kMinSize, kMaxSize);
        const Layout layout = makeLayout(static_cast<float>(w), static_cast<float>(h), size / 100.0f);
        static int loggedW = 0, loggedH = 0, loggedSize = 0;
        if (w != loggedW || h != loggedH || size != loggedSize) // the layout in the log: android.py touch-check taps from it
        {
            loggedW = w;
            loggedH = h;
            loggedSize = size;
            std::string line = "[touch] layout " + std::to_string(w) + "x" + std::to_string(h);
            char part[96];
            std::snprintf(part, sizeof(part), " stick %.1f:", layout.stickRadius);
            line += part;
            for (const Control &c : layout.controls)
            {
                std::snprintf(part, sizeof(part), " %s %.1f,%.1f,%.1f", c.label, c.x, c.y, c.r);
                line += part;
            }
            std::fprintf(stderr, "%s\n", line.c_str());
        }
        // shown before this frame's touches: a touch that makes a hidden overlay appear only shows it (it would otherwise
        // press a button the player could not see)
        const bool gamepad = platform::gamepadConnected();
        const bool wasShown = shownFor(mode, g_otherLast.load(std::memory_order_relaxed), g_touchedEver, kPhone, gamepad);
        Pad pad = update(g_state, layout, fingers, n);
        if (!wasShown && n > 0)
        {
            const bool menu = pad.menu && kPhone, trainer = pad.trainer && kPhone; // the phone's icons are always there
            ignoreAll(g_state, fingers, n);
            pad = {};
            pad.menu = menu;
            pad.trainer = trainer;
        }
        if (n > 0)
        {
            g_touchedEver = true;
            g_otherLast.store(false, std::memory_order_relaxed);
        }
        const bool shown = shownFor(mode, g_otherLast.load(std::memory_order_relaxed), g_touchedEver, kPhone, gamepad);
        const bool icons = shown || kPhone;
        static int loggedShown = -1;
        if (static_cast<int>(shown) != loggedShown) // rare: at the start, and when the player changes device
        {
            loggedShown = shown;
            std::fprintf(stderr, "[touch] controller %s\n",
                         shown              ? "shown"
                         : mode == kOff     ? "hidden (Touch controls: Off)"
                         : kPhone           ? "hidden (a gamepad in use; MENU / TRAINER stay until the screen is touched)"
                                            : "hidden");
        }
        if (icons && pad.menu)
            ui::toggleSettingsMenu();
        if (icons && pad.trainer)
            ui::toggleTrainerMenu();
        if (blocked) // a menu has the input: what is down now presses nothing in the game until lifted
            ignoreAll(g_state, fingers, n);
        {
            static Hold hold;
            const double nowMs = std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now().time_since_epoch()).count();
            std::lock_guard<std::mutex> lock(g_padMutex);
            g_pad = shown && !blocked ? pad : Pad{};
            g_pad.buttons = stretch(hold, g_pad.buttons, nowMs); // a tap lasts long enough for the game to see it
            g_pad.menu = g_pad.trainer = false;
        }
        g_visible.store(shown && !blocked, std::memory_order_relaxed);
        if (logOn() && n > 0) // VCS_TOUCH_LOG=1: what the fingers make, twice a second at most
        {
            static auto last = std::chrono::steady_clock::now();
            const auto now = std::chrono::steady_clock::now();
            if (now - last > std::chrono::milliseconds(500))
            {
                last = now;
                std::fprintf(stderr, "[touch] %zu finger(s), first at %.0f,%.0f: buttons %04x move %.2f,%.2f camera %.2f,%.2f%s%s\n",
                             n, fingers[0].x, fingers[0].y, pad.buttons, pad.lx, pad.ly, pad.rx, pad.ry,
                             shown ? "" : " (hidden)", blocked ? " (a menu has the input)" : "");
            }
        }

        const float a = g_opacity.load(std::memory_order_relaxed) / 100.0f;
        if (shown && !blocked)
        {
            ImDrawList *d = ImGui::GetBackgroundDrawList(); // over the game's picture, under the menus
            drawStick(d, g_state.move, layout.moveX, layout.moveY, layout.stickRadius, pad.lx, pad.ly, a, "MOVE");
            // the camera stick floats anywhere on the right half: drawn while held, a hint in the side band otherwise
            drawStick(d, g_state.look, layout.lookX, layout.lookY, layout.stickRadius, pad.rx, pad.ry, a, "");
            if (g_state.look.finger < 0)
                centredText(d, layout.lookX, layout.lookY, layout.stickRadius * 0.22f, rgba(255, 255, 255, 0.5f * a),
                            "CAMERA: drag");
            for (const Control &c : layout.controls)
                drawButton(d, c, c.kind == Kind::Button && (pad.buttons & c.mask), a);
        }
        else if (icons) // a menu open, or the pad hidden: the icons only, over the menus
        {
            ImDrawList *d = ImGui::GetForegroundDrawList();
            for (const Control &c : layout.controls)
                if (c.kind != Kind::Button)
                    drawButton(d, c, false, std::max(a, 0.6f));
        }
    }

    bool logOn()
    {
        static const bool on = [] {
            const char *e = std::getenv("VCS_TOUCH_LOG");
            return e && *e == '1';
        }();
        return on;
    }

    Pad current()
    {
        std::lock_guard<std::mutex> lock(g_padMutex);
        return g_pad;
    }

    bool visible() { return g_visible.load(std::memory_order_relaxed); }

    void noteOtherDevice() { g_otherLast.store(true, std::memory_order_relaxed); }
}
