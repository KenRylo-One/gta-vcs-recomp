// VCS_SELFTEST=1: before booting, run a few recompiled libgcc helpers on known
// inputs and compare with native results. Catches recompiler/instruction bugs in
// code every other function depends on.
#include "selftest.h"

#include "ps2_runtime.h"
#include "ps2_runtime_macros.h"
#include <ps2_recompiled_functions.h>

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <utility>
#include <vector>

#include "disc/iso_image.h"
#include "game/vcs_hud.h"
#include "game/vcs_touch.h"
#include "ui/trainer_menu.h"

#include <string>
#if defined(_WIN32)
#include <fcntl.h>
#include <io.h>
#else
#include <fcntl.h>
#include <unistd.h>
#endif
#include "platform/platform.h"
#include "platform/surface_handshake.h"
#include "rhi/rhi.h"
#include "runtime/gs/gs_blend.h"
#include "runtime/gs/gs_hw.h"
#include "runtime/ps2_thread_placement.h"
#include "runtime/ps2_host_std.h"
#include "game/vcs_rsl_world.h"
#include "game/vcs_mpeg_es.h"
#include "mpeg2/mpeg2_feed.h"
#if defined(__ANDROID__)
#include "debug/mpeg2_test_stream.h"
#endif
#include "runtime/gs/gs_cpu_backend.h"
#include "runtime/ps2_audio_out.h"
#include "runtime/ps2_iop_native.h"

namespace vcs
{
    namespace
    {
        using GuestFn = PS2Runtime::RecompiledFunction;

        uint64_t call2(PS2Runtime &runtime, GuestFn fn, uint32_t pc, uint64_t a, uint64_t b)
        {
            uint8_t *rdram = runtime.memory().getRDRAM();
            R5900Context storage{};
            R5900Context *ctx = &storage;
            SET_GPR_U64(ctx, 4, a);
            SET_GPR_U64(ctx, 5, b);
            SET_GPR_U32(ctx, 29, 0x01F00000u); // scratch stack, below the game's
            SET_GPR_U32(ctx, 31, 0u);
            ctx->pc = pc;
            fn(rdram, ctx, &runtime);
            return GPR_U64(ctx, 2);
        }

        // The MMI macros the recompiler emits for PADDUH, PSUBUH, PABSW, PABSH, PSLLVW, PSRLVW and PSRAVW against a
        // scalar model of the EE instruction (GitHub issue 80: all seven gave wrong values). Called the way the
        // generated code calls them: rd = op(rs, rt) for the adds, op(rt) for the abs, op(rt value, rs amount) for the
        // shifts. VCS itself uses none of the seven (none in generated/ee), so this is the only thing that runs them.
        // The IOP clock's wall-clock catch-up (ps2_iop_native::catchUpCycles; docs/ANDROID.md "Vulkan on a phone"): a
        // resync after a pause replays nothing - before it, 10 s in Android's background came back as 1 s of sound at
        // once
        int checkIopCatchUp()
        {
            constexpr uint64_t s = 294912000u, ms = s / 1000u;
            int bad = 0;
            auto check = [&](const char *what, bool ok) {
                bad += ok ? 0 : 1;
                std::fprintf(stderr, "[selftest] %s iop clock: %s\n", ok ? "ok  " : "FAIL", what);
            };
            uint64_t given = 0;
            check("in step, no extra", ps2_iop_native::catchUpCycles(given, 4096, 4096, false) == 0 && given == 4096);
            given = 0;
            check("10 ms behind, all of it", ps2_iop_native::catchUpCycles(given, 10 * ms, 0, false) == 10 * ms);
            given = 0;
            uint64_t replayed = 0;
            for (int i = 0; i < 100; ++i)
                replayed += ps2_iop_native::catchUpCycles(given, 10 * s, 0, false);
            check("10 s behind: 50 ms a batch, 1 s in all",
                  replayed == s && ps2_iop_native::catchUpCycles(given = 0, 10 * s, 0, false) == 50 * ms);
            given = 0;
            const uint64_t afterResync = ps2_iop_native::catchUpCycles(given, 10 * s, 4096, true);
            check("10 s away, resync: nothing replayed", afterResync == 0 && given == 10 * s &&
                                                             ps2_iop_native::catchUpCycles(given, 10 * s, 4096, false) == 0);
            given = 20 * s;
            check("resync never moves the count back", ps2_iop_native::catchUpCycles(given, 10 * s, 0, true) == 0 &&
                                                          given == 20 * s);
            return bad;
        }

        int g_discFdFailures = 0; // checkDiscByFd's, counted in runSelfTest

        // The sound's catch-up after an output stall (ps2AudioCatchUpSkip; docs/ANDROID.md "Controls and sound"): one
        // skip of the excess after 0.5 s over target + 100 ms, nothing for a smaller or shorter excess
        int checkAudioCatchUp()
        {
            constexpr uint32_t ms = 48u, call = 1024u, target = 60u * ms;
            int bad = 0;
            auto check = [&](const char *what, bool ok) {
                bad += ok ? 0 : 1;
                std::fprintf(stderr, "[selftest] %s sound catch-up: %s\n", ok ? "ok  " : "FAIL", what);
            };
            auto run = [&](Ps2AudioCatchUp &s, uint32_t queued, uint32_t seconds10) { // tenths of a second of callbacks
                uint32_t skipped = 0;
                for (uint32_t played = 0; played < seconds10 * 4800u; played += call)
                    skipped += ps2AudioCatchUpSkip(s, queued, target, call);
                return skipped;
            };
            // the app in the background (ps2AudioAway): one clear per stay, discards while away, nothing on a PC
            Ps2AudioAway w;
            const Ps2AudioAwayStep pc = ps2AudioAway(w, 0, false);
            check("never in the background (a PC): nothing", !pc.clear && !pc.discard);
            const Ps2AudioAwayStep leave = ps2AudioAway(w, 1, true), again = ps2AudioAway(w, 1, true);
            check("a new stay: the queue cleared once, then sound discarded", leave.clear && leave.discard && !again.clear && again.discard);
            const Ps2AudioAwayStep back = ps2AudioAway(w, 1, false);
            check("back: kept again, no second clear", !back.clear && !back.discard);
            Ps2AudioAway quiet; // the game thread held at once and pushed nothing while away: the callback's turn clears
            const Ps2AudioAwayStep cbAway = ps2AudioAway(quiet, 1, true);
            const Ps2AudioAwayStep cbBack = ps2AudioAway(quiet, 1, false);
            check("a stay with no push: the callback clears it, once", cbAway.clear && !cbBack.clear);
            const Ps2AudioAwayStep late = ps2AudioAway(quiet, 2, false); // a whole stay between two calls (resumed already)
            check("a stay seen only after the return: still cleared (stale), not discarded", late.clear && !late.discard);
            Ps2AudioCatchUp a;
            check("50 ms over for 2 s: no skip", run(a, target + 50 * ms, 20) == 0);
            Ps2AudioCatchUp b;
            check("300 ms over for 0.4 s: not yet", run(b, target + 300 * ms, 4) == 0);
            uint32_t first = 0, calls = 0;
            while (!first && calls < 100)
            {
                first = ps2AudioCatchUpSkip(b, target + 300 * ms, target, call);
                ++calls;
            }
            // 0.5 s = 24,000 frames: the 24th callback of 1,024 (19 in the first 0.4 s, then 5)
            check("300 ms over: the excess skipped once at 0.5 s", first == 300 * ms && calls == 5);
            check("then the count starts again", b.overFrames == 0);
            Ps2AudioCatchUp c;
            run(c, target + 300 * ms, 3);
            ps2AudioCatchUpSkip(c, target + 20 * ms, target, call); // back near target: the count resets
            check("a short excess, then back: the count resets", c.overFrames == 0 && run(c, target + 300 * ms, 3) == 0);
            return bad;
        }

        // The touch pad's mapping from fingers to the PS2 pad (vcs::touch::update; docs/ANDROID.md
        // "Controls and sound") on a 2340 x 1080 screen, Size 100 %
        int checkTouchPad()
        {
            using namespace vcs::touch;
            int bad = 0;
            auto check = [&](const char *what, bool ok) {
                bad += ok ? 0 : 1;
                std::fprintf(stderr, "[selftest] %s touch pad: %s\n", ok ? "ok  " : "FAIL", what);
            };
            const Layout l = makeLayout(2340.0f, 1080.0f, 1.0f);
            const Control *cross = find(l, Kind::Button, kCross), *square = find(l, Kind::Button, kSquare);
            const Control *l3 = find(l, Kind::Button, kL3), *menu = find(l, Kind::Menu);
            if (!cross || !square || !l3 || !menu || !find(l, Kind::Trainer))
            {
                check("the layout has Cross, Square, L3 and both icons", false);
                return bad;
            }
            const float R = l.stickRadius;
            auto near = [](float a, float b) { return std::fabs(a - b) < 1e-4f; };
            State s;
            Finger f{1, cross->x, cross->y};
            check("nothing down: nothing", update(s, l, nullptr, 0).buttons == 0);
            check("a finger on Cross: Cross", update(s, l, &f, 1).buttons == kCross);
            f = {1, square->x, square->y};
            check("the same finger rolled onto Square: Square only", update(s, l, &f, 1).buttons == kSquare);
            update(s, l, nullptr, 0);
            f = {2, cross->x + cross->r * 1.2f, cross->y};
            check("just outside Cross's circle: still Cross", update(s, l, &f, 1).buttons == kCross);
            update(s, l, nullptr, 0);
            f = {3, cross->x, cross->y + cross->r * 1.4f};
            const Pad off = update(s, l, &f, 1);
            check("well outside Cross: not Cross", !(off.buttons & kCross));
            update(s, l, nullptr, 0);

            // the move stick: lands at (300, 700), full right, half down, past the edge, over L3, lifted
            Finger m{4, 300.0f, 700.0f};
            Pad p = update(s, l, &m, 1);
            check("a finger lands on the left: the move stick, centred", s.move.finger == 4 && p.lx == 0.0f && p.ly == 0.0f);
            m = {4, 300.0f + R, 700.0f};
            p = update(s, l, &m, 1);
            check("dragged a radius right: full right", near(p.lx, 1.0f) && near(p.ly, 0.0f));
            m = {4, 300.0f, 700.0f + R * 0.5f};
            p = update(s, l, &m, 1);
            check("half a radius down: half down", near(p.lx, 0.0f) && near(p.ly, 0.5f));
            m = {4, 300.0f + 3.0f * R, 700.0f};
            p = update(s, l, &m, 1);
            // anchored: the circle stays where the thumb landed, never dragged along
            check("past the edge: full, the centre stays", near(p.lx, 1.0f) && near(s.move.ox, 300.0f) && near(s.move.oy, 700.0f));
            m = {4, 300.0f - 0.5f * R, 700.0f};
            p = update(s, l, &m, 1);
            check("back past the centre: at once the other way", near(p.lx, -0.5f));
            m = {4, l3->x, l3->y};
            p = update(s, l, &m, 1);
            check("the stick's finger over L3: no L3", !(p.buttons & kL3));
            Finger two[2] = {m, {5, cross->x, cross->y}};
            p = update(s, l, two, 2);
            check("stick and Cross together", (p.buttons & kCross) && s.move.finger == 4);
            p = update(s, l, nullptr, 0);
            check("lifted: the stick back to rest", s.move.finger == -1 && p.lx == 0.0f && p.ly == 0.0f && !p.touched);

            // the camera stick on the right's empty part
            Finger c{6, 1500.0f, 300.0f};
            update(s, l, &c, 1);
            c = {6, 1500.0f - R, 300.0f};
            p = update(s, l, &c, 1);
            check("a finger on the right's empty part: the camera stick", s.look.finger == 6 && near(p.rx, -1.0f) && p.lx == 0.0f);
            update(s, l, nullptr, 0);

            // the settings icon: once, on landing, and nothing else while that finger stays
            Finger i{7, menu->x, menu->y};
            p = update(s, l, &i, 1);
            const bool first = p.menu && p.buttons == 0;
            i = {7, cross->x, cross->y};
            p = update(s, l, &i, 1);
            check("the settings icon: tapped once, its finger presses nothing after", first && !p.menu && p.buttons == 0);
            update(s, l, nullptr, 0);

            // a tap's press lasts at least kMinPressMs (the game reads the pad once a frame at 30 fps: a 16 ms press
            // could fall between two reads)
            Hold hold;
            check("a 16 ms tap: still down at 90 ms", stretch(hold, kStart, 0.0) == kStart && stretch(hold, 0, 16.0) == kStart &&
                                                          stretch(hold, 0, 90.0) == kStart);
            check("then up at the minimum", stretch(hold, 0, kMinPressMs + 1.0) == 0);
            check("a long press: up as soon as the finger lifts", stretch(hold, kCross, 200.0) == kCross &&
                                                                      stretch(hold, kCross, 500.0) == kCross &&
                                                                      stretch(hold, 0, 516.0) == 0);

            // a second finger on a half whose stick is held: no second stick, nothing pressed
            {
                State t;
                Finger two[2] = {{20, 300.0f, 700.0f}, {21, 420.0f, 760.0f}};
                update(t, l, two, 1);
                const Pad q = update(t, l, two, 2);
                check("a second finger on the held stick's half: nothing", t.move.finger == 20 && q.buttons == 0 && t.look.finger < 0);
            }

            // fingers down while a menu has the input press nothing until lifted; a new one does
            {
                State t;
                Finger held{30, cross->x, cross->y};
                update(t, l, &held, 1);
                ignoreAll(t, &held, 1);
                const bool ignored = update(t, l, &held, 1).buttons == 0;
                update(t, l, nullptr, 0);
                Finger fresh{31, cross->x, cross->y};
                check("a finger held through a menu: nothing until lifted, then a new one presses",
                      ignored && update(t, l, &fresh, 1).buttons == kCross);
            }

            // when the overlay shows (Off 0, Auto 1, Always 2)
            check("visibility: Always, Off",
                  shownFor(2, true, false, false, true) && !shownFor(0, false, true, true, false));
            check("visibility: Auto on a phone without a gamepad: from the start",
                  shownFor(1, false, false, true, false) && !shownFor(1, false, false, true, true));
            check("visibility: Auto on a PC: after a touch, hidden by another device",
                  !shownFor(1, false, false, false, false) && shownFor(1, false, true, false, false) &&
                      !shownFor(1, true, true, false, false));

            // no two hit circles overlap: 2340 x 1080, 4:3, 1080p, 720p at the Size range's ends and 100 %
            {
                const float screens[][2] = {{2340, 1080}, {1280, 960}, {1920, 1080}, {1280, 720}};
                const int sizes[] = {kMinSize, 100, kMaxSize};
                char first[160] = "";
                for (const auto &sc : screens)
                    for (int size : sizes)
                    {
                        const Layout k = makeLayout(sc[0], sc[1], size / 100.0f);
                        for (size_t i = 0; i < k.controls.size() && !first[0]; ++i)
                            for (size_t j = i + 1; j < k.controls.size() && !first[0]; ++j)
                            {
                                const Control &a = k.controls[i], &b = k.controls[j];
                                const float d = std::hypot(a.x - b.x, a.y - b.y);
                                if (d < (a.r + b.r) * kHitScale)
                                    std::snprintf(first, sizeof(first), "%s and %s overlap at %.0fx%.0f, %d%%", a.label, b.label,
                                                  sc[0], sc[1], size);
                            }
                    }
                check(first[0] ? first : "the layout: no hit circles overlap (4 screens, 3 sizes)", !first[0]);
            }

            // the trainer's list by touch (ui::trainerScroll): a page, a drag, the ends
            {
                int top = 0, sel = 0;
                ui::trainerScroll(top, sel, 6, 6, 20);
                check("trainer: the arrows turn a page (top 0 -> 6, the selection into view)", top == 6 && sel == 6);
                ui::trainerScroll(top, sel, 3, 6, 20);
                check("trainer: a drag back 3 rows keeps the selection in view", top == 3 && sel == 6);
                ui::trainerScroll(top, sel, 30, 6, 20);
                check("trainer: past the end: the last page", top == 14 && sel >= 14 && sel <= 19);
                ui::trainerScroll(top, sel, -5, 6, 20);
                check("trainer: before the start: the first page", top == 0 && sel <= 5);
                top = sel = 0;
                ui::trainerScroll(top, sel, 2, 6, 4);
                check("trainer: a list shorter than a page stays put", top == 0 && sel == 0);
            }

            // the platform's finger bookkeeping (platform::TouchTracker)
            {
                platform::TouchTracker tr;
                platform::TouchPoint out[4];
                tr.down(5, 10.0f, 10.0f);
                tr.up(5); // a tap between two frames
                const size_t once = tr.take(out, 4);
                check("a tap between two frames: delivered once, then gone", once == 1 && tr.take(out, 4) == 0);
                tr.down(7, 1.0f, 1.0f);
                tr.take(out, 4);
                const int64_t first7 = out[0].id;
                tr.up(7);
                tr.down(7, 50.0f, 50.0f); // Android reuses the id at once
                tr.move(7, 60.0f, 60.0f);
                const size_t both = tr.take(out, 4);
                const bool split = both == 2 && out[0].id == first7 && out[1].id != first7 && out[1].x == 60.0f;
                check("an id reused at once: the lifted finger once more, the new one a finger of its own",
                      split && tr.take(out, 4) == 1 && out[0].id != first7);
                tr.clear();
                check("cleared (the app went to the background): no finger", tr.take(out, 4) == 0);
            }
            return bad;
        }

        // The blend rule every backend shares (rhi::blendActive; docs/ANDROID.md "Vulkan on a phone"): off with a write
        // mask of 0
        int checkBlendRule()
        {
            rhi::BlendState b;
            b.enable = true;
            int bad = 0;
            const struct
            {
                bool enable;
                uint8_t mask;
                bool want;
            } cases[] = {{true, 0xF, true}, {true, 0x8, true}, {true, 0x0, false}, {true, 0x10, false}, {false, 0xF, false}};
            for (const auto &c : cases)
            {
                b.enable = c.enable;
                b.writeMask = c.mask;
                const bool ok = rhi::blendActive(b) == c.want;
                bad += ok ? 0 : 1;
                std::fprintf(stderr, "[selftest] %s blend enable %d mask 0x%x: %s\n", ok ? "ok  " : "FAIL", c.enable ? 1 : 0,
                             c.mask, c.want ? "on" : "off");
            }
            return bad;
        }

        // The native HUD layer's classifier (vcs::classifyHudPrimitive; docs/NATIVE_RENDERER.md "HUD layer"): a
        // full-width triangle goes into the layer only in a colour that a full-width HUD primitive of the frame had.
        int checkHudClassifier()
        {
            vcs::HudAnchors anchors;
            for (const auto &p : {std::pair<int, int>{0, 0}, {640, 0}, {640, 448}, {0, 448}}) // the fade: black, full screen
                anchors.positions[vcs::hudPositionKey(p.first, p.second)] = GSHwAnchorStretch;
            anchors.fullWidthColours.push_back(0x000000u);
            for (const auto &p : {std::pair<int, int>{10, 10}, {50, 10}, {50, 30}}) // a HUD element on the left
                anchors.positions[vcs::hudPositionKey(p.first, p.second)] = GSHwAnchorLeft;
            const float screen[] = {-0.5f, 447.5f, 639.5f, 447.5f, 639.5f, -0.5f}; // the GS's view: half a pixel up-left
            const float element[] = {9.5f, 9.5f, 49.5f, 9.5f, 49.5f, 29.5f};
            const float elsewhere[] = {99.5f, 9.5f, 149.5f, 9.5f, 149.5f, 29.5f};
            const uint8_t black[] = {0, 0, 0, 0, 0, 0, 0, 0, 0}, sky[] = {0x72, 0xac, 0xdd, 0x72, 0xac, 0xdd, 0x72, 0xac, 0xdd};
            const uint8_t mixed[] = {0, 0, 0, 0x72, 0xac, 0xdd, 0, 0, 0}, white[] = {255, 255, 255, 255, 255, 255, 255, 255, 255};
            int bad = 0;
            auto check = [&](const char *what, bool ok) {
                bad += ok ? 0 : 1;
                std::fprintf(stderr, "[selftest] %s hud classifier: %s\n", ok ? "ok  " : "FAIL", what);
            };
            check("the fade quad, full screen in its own colour: the layer, stretched",
                  vcs::classifyHudPrimitive(anchors, screen, black, 3) == GSHwAnchorStretch);
            check("the sky quad on the fade's corners: not the layer",
                  vcs::classifyHudPrimitive(anchors, screen, sky, 3) == GSHwAnchorNone);
            check("one vertex in another colour: not the layer", vcs::classifyHudPrimitive(anchors, screen, mixed, 3) == GSHwAnchorNone);
            check("a HUD element: its anchor, whatever its colour",
                  vcs::classifyHudPrimitive(anchors, element, white, 3) == GSHwAnchorLeft);
            check("positions no HUD primitive had: not the layer",
                  vcs::classifyHudPrimitive(anchors, elsewhere, white, 3) == GSHwAnchorNone);
            anchors.fullWidthColours.clear();
            check("no full-width HUD primitive in the frame: no full-width triangle in the layer",
                  vcs::classifyHudPrimitive(anchors, screen, black, 3) == GSHwAnchorNone);
            // a loading screen's picture: white in Im2D, 7f7f7f on the GS (RenderWare's textured 2D, 0x80 = 1.0)
            vcs::addHudFullWidthColour(anchors, 0xffffffu);
            const uint8_t halfWhite[] = {0x7f, 0x7f, 0x7f, 0x7f, 0x7f, 0x7f, 0x7f, 0x7f, 0x7f};
            check("a textured full-screen picture, its colour halved on the GS: the layer",
                  vcs::classifyHudPrimitive(anchors, screen, halfWhite, 3) == GSHwAnchorStretch);
            check("... and as drawn", vcs::classifyHudPrimitive(anchors, screen, white, 3) == GSHwAnchorStretch);
            check("... but not the sky", vcs::classifyHudPrimitive(anchors, screen, sky, 3) == GSHwAnchorNone);
            return bad;
        }

        // ---- the GS blend without dual-source blending (ps2gs::compatBlend; docs/ANDROID.md "Compat profile") -------
        // A GPU's blend into an 8-bit UNORM target as Vulkan specifies it: the source, the destination and the factors
        // clamped to 0..1, the result clamped and rounded to 8 bits; colour and alpha blended apart (the GS draws blend
        // the colour only: alpha One / Zero).
        struct BlendPx
        {
            float c[4]; // rgba 0..1
        };

        float clamp01(float x) { return x < 0.0f ? 0.0f : x > 1.0f ? 1.0f : x; }

        float blendFactorOf(rhi::BlendFactor f, const BlendPx &s, const BlendPx &d, float src1, float k)
        {
            using F = rhi::BlendFactor;
            switch (f)
            {
            case F::Zero: return 0.0f;
            case F::One: return 1.0f;
            case F::SrcAlpha: return clamp01(s.c[3]);
            case F::InvSrcAlpha: return 1.0f - clamp01(s.c[3]);
            case F::DstAlpha: return d.c[3];
            case F::InvDstAlpha: return 1.0f - d.c[3];
            case F::Src1Alpha: return clamp01(src1);
            case F::InvSrc1Alpha: return 1.0f - clamp01(src1);
            case F::Constant: return clamp01(k);
            case F::InvConstant: return 1.0f - clamp01(k);
            }
            return 1.0f;
        }

        // One draw's pixel: `dst` 8-bit rgba in, out; blend off: the source as it is.
        void blendInto(uint8_t dst[4], const BlendPx &src, float src1, float k, const rhi::BlendState &b)
        {
            BlendPx d;
            for (int i = 0; i < 4; ++i)
                d.c[i] = dst[i] / 255.0f;
            const bool on = rhi::blendActive(b);
            for (int i = 0; i < 4; ++i)
            {
                if (!((b.writeMask >> i) & 1u))
                    continue;
                const float s = clamp01(src.c[i]);
                float r = s;
                if (on)
                {
                    const bool alpha = i == 3;
                    const float fs = blendFactorOf(alpha ? b.srcAlpha : b.srcColor, src, d, src1, k);
                    const float fd = blendFactorOf(alpha ? b.dstAlpha : b.dstColor, src, d, src1, k);
                    const float x = s * fs, y = d.c[i] * fd;
                    switch (alpha ? b.alphaOp : b.colorOp)
                    {
                    case rhi::BlendOp::Add: r = x + y; break;
                    case rhi::BlendOp::Subtract: r = x - y; break;
                    case rhi::BlendOp::ReverseSubtract: r = y - x; break;
                    case rhi::BlendOp::Min: r = s < d.c[i] ? s : d.c[i]; break;
                    case rhi::BlendOp::Max: r = s > d.c[i] ? s : d.c[i]; break;
                    }
                }
                dst[i] = static_cast<uint8_t>(std::floor(clamp01(r) * 255.0f + 0.5f));
            }
        }

        // Every GS blend (A, B, D; C As / Ad / FIX) on chosen source / destination / FIX values and write masks: the
        // compat form (blend constant or SrcAlpha, the alpha-only second draw) writes what the dual-source form writes.
        // The shader's part as gs_draw.hlsl ps_main computes it (premultiply, cf, the outputs).
        // The post effects' reads of their own buffers through the hardware sampler on the compat profile (small GPUs;
        // docs/ANDROID.md "Speed and memory"), the GS's exact filter elsewhere; PS2X_HW_POST_SAMPLER overrides either
        // way
        int checkPostSampler()
        {
            int bad = 0;
            const struct
            {
                bool compat;
                const char *env;
                bool hw;
                const char *what;
            } cases[] = {{true, nullptr, true, "compat profile: the hardware sampler"},
                         {false, nullptr, false, "full path: the GS's exact filter"},
                         {true, "", true, "compat profile, empty switch: the hardware sampler"},
                         {true, "exact", false, "compat profile, PS2X_HW_POST_SAMPLER=exact: exact"},
                         {false, "hw", true, "full path, PS2X_HW_POST_SAMPLER=hw: the hardware sampler"},
                         {false, "nonsense", false, "full path, an unknown value: as chosen"}};
            for (const auto &c : cases)
            {
                const bool ok = ps2gs::postHwSampling(c.compat, c.env) == c.hw;
                bad += ok ? 0 : 1;
                std::fprintf(stderr, "[selftest] %s post sampler: %s\n", ok ? "ok  " : "FAIL", c.what);
            }
            return bad;
        }

        int checkCompatBlend()
        {
            const uint8_t colours[][3] = {{0, 0, 0}, {255, 255, 255}, {17, 128, 250}, {200, 100, 3}, {128, 64, 32}};
            const uint8_t alphas[] = {0, 1, 64, 127, 128, 129, 200, 255};
            const uint32_t fixes[] = {0, 1, 64, 127, 128, 129, 255};
            const uint8_t dstAlphas[] = {0, 128, 255};
            const uint8_t masks[] = {0x7, 0xF, 0x8, 0x5, 0x0};
            uint64_t cases = 0, dual = 0, alphaPasses = 0, differ = 0;
            for (int A = 0; A < 3; ++A)
                for (int B = 0; B < 3; ++B)
                    for (int D = 0; D < 3; ++D)
                    {
                        ps2gs::GsBlend g;
                        if (!ps2gs::gsBlend(true, A, B, D, g))
                            continue;
                        for (int bc = 0; bc < 3; ++bc)
                            for (uint32_t fix : fixes)
                                for (uint8_t as : alphas)
                                    for (const auto &cs : colours)
                                        for (const auto &cd : colours)
                                            for (uint8_t ad : dstAlphas)
                                                for (uint8_t mask : masks)
                                                {
                                                    // the shader (gs_draw.hlsl ps_main)
                                                    const float cf = bc == 0 ? as / 128.0f : bc == 2 ? fix / 128.0f : 1.0f;
                                                    BlendPx src;
                                                    for (int i = 0; i < 3; ++i)
                                                    {
                                                        float v = cs[i];
                                                        if (g.premul == 1)
                                                            v *= cf;
                                                        else if (g.premul == 2)
                                                            v *= 1.0f + cf;
                                                        src.c[i] = v / 255.0f;
                                                    }
                                                    src.c[3] = as / 255.0f;
                                                    const float src1 = cf < 1.0f ? cf : 1.0f;
                                                    rhi::BlendState rb;
                                                    rb.enable = g.enable;
                                                    rb.srcColor = g.src;
                                                    rb.dstColor = g.dst;
                                                    rb.colorOp = g.op;
                                                    rb.writeMask = mask;
                                                    uint8_t want[4] = {cd[0], cd[1], cd[2], ad};
                                                    blendInto(want, src, src1, 0.0f, rb);

                                                    const ps2gs::CompatBlend cb = ps2gs::compatBlend(g, bc, fix, mask);
                                                    BlendPx csrc = src;
                                                    if (cb.alphaIsFactor)
                                                        csrc.c[3] = src1;
                                                    rhi::BlendState rc = rb;
                                                    rc.srcColor = cb.blend.src;
                                                    rc.dstColor = cb.blend.dst;
                                                    rc.writeMask = cb.mask;
                                                    uint8_t got[4] = {cd[0], cd[1], cd[2], ad};
                                                    const bool src1Used = ps2gs::usesSrc1(rc.srcColor) || ps2gs::usesSrc1(rc.dstColor);
                                                    blendInto(got, csrc, src1Used ? -1.0f : 0.0f, cb.constantValue, rc);
                                                    if (cb.alphaPass) // blend off, the shader's own alpha
                                                    {
                                                        rhi::BlendState ra;
                                                        ra.writeMask = 0x8;
                                                        blendInto(got, src, 0.0f, 0.0f, ra);
                                                    }
                                                    ++cases;
                                                    dual += ps2gs::needsDualSource(g) ? 1 : 0;
                                                    alphaPasses += cb.alphaPass ? 1 : 0;
                                                    // never a Src1 factor left; the same 8-bit pixel
                                                    const bool ok = !src1Used && std::memcmp(want, got, 4) == 0;
                                                    if (!ok && ++differ <= 5)
                                                        std::fprintf(stderr,
                                                                     "[selftest] FAIL compat blend A%d B%d C%d D%d fix %u as %u mask 0x%x: "
                                                                     "%u %u %u %u, compat %u %u %u %u\n",
                                                                     A, B, bc, D, fix, as, mask, want[0], want[1], want[2], want[3], got[0],
                                                                     got[1], got[2], got[3]);
                                                }
                    }
            std::fprintf(stderr, "[selftest] %s compat blend: %llu cases (%llu need dual-source, %llu with the alpha draw), %llu differ\n",
                         differ ? "FAIL" : "ok  ", static_cast<unsigned long long>(cases), static_cast<unsigned long long>(dual),
                         static_cast<unsigned long long>(alphaPasses), static_cast<unsigned long long>(differ));
            return (differ || !dual || !alphaPasses) ? 1 : 0;
        }

        // The alpha draw's depth test (ps2gs::alphaPassZtst) on a one-pixel depth model: one or two
        // fragments of a draw over a depth already there, every GS ZTST (1 ALWAYS, 2 GEQUAL, 3 GREATER) with depth writes
        // on and off. The reference writes alpha with the colour; the compat profile's colour draw writes the depth, then
        // its alpha draw (no depth write) writes the alpha where its test passes. Exact everywhere except GREATER with
        // depth writes at an equal depth - those cases are counted and must be the only ones.
        int checkAlphaPassDepth()
        {
            auto pass = [](uint32_t ztst, int z, int d) { return ztst == 1u ? true : ztst == 2u ? z >= d : z > d; };
            const int depths[] = {1, 2, 3};
            uint64_t cases = 0, known = 0, unexpected = 0;
            for (uint32_t ztst = 1; ztst <= 3; ++ztst)
                for (int write = 0; write < 2; ++write)
                    for (int old : depths)
                        for (int n = 1; n <= 2; ++n)
                            for (int z0 : depths)
                                for (int z1 : depths)
                                {
                                    const int z[2] = {z0, z1};
                                    const int a[2] = {10, 20}; // the fragments' alpha; 99 the alpha already there
                                    int depth = old, want = 99;
                                    for (int i = 0; i < n; ++i)
                                        if (pass(ztst, z[i], depth))
                                        {
                                            want = a[i];
                                            if (write)
                                                depth = z[i];
                                        }
                                    depth = old;
                                    for (int i = 0; i < n; ++i) // the colour draw: only the depth matters here
                                        if (pass(ztst, z[i], depth) && write)
                                            depth = z[i];
                                    int got = 99;
                                    const uint32_t zt = ps2gs::alphaPassZtst(ztst, write != 0);
                                    for (int i = 0; i < n; ++i)
                                        if (pass(zt, z[i], depth))
                                            got = a[i];
                                    ++cases;
                                    if (got == want)
                                        continue;
                                    if (ztst == 3u && write)
                                        ++known;
                                    else if (++unexpected <= 5)
                                        std::fprintf(stderr, "[selftest] FAIL alpha draw depth: ztst %u write %d old %d z %d %d (%d): alpha %d, compat %d\n",
                                                     ztst, write, old, z0, z1, n, want, got);
                                }
            const bool ok = unexpected == 0 && known > 0;
            std::fprintf(stderr, "[selftest] %s alpha draw depth: %llu cases, %llu differ as known (GREATER with depth writes, an "
                                 "equal depth), %llu otherwise\n",
                         ok ? "ok  " : "FAIL", static_cast<unsigned long long>(cases), static_cast<unsigned long long>(known),
                         static_cast<unsigned long long>(unexpected));
            return ok ? 0 : 1;
        }

        // Thread placement on fast / slow cores (ps2x::choosePlacement; docs/ANDROID.md "Speed and memory") on the
        // phones' capacity tables (/sys/devices/system/cpu/cpuN/cpu_capacity) and the switch's forms
        int checkThreadPlacement()
        {
            using ps2x::CoreSet;
            using ps2x::ThreadRole;
            int bad = 0;
            auto check = [&](const char *what, bool ok) {
                bad += ok ? 0 : 1;
                std::fprintf(stderr, "[selftest] %s thread placement: %s\n", ok ? "ok  " : "FAIL", what);
            };
            auto roles = [](const ps2x::Placement &p) {
                std::string s;
                for (int r = 0; r < static_cast<int>(ThreadRole::Count); ++r)
                    s += p.role[r] == CoreSet::Fast ? 'F' : p.role[r] == CoreSet::Slow ? 'S' : '-';
                return s; // game, gs, worker, main
            };
            const std::vector<int> snapdragon = {369, 369, 897, 897, 897, 842, 842, 1024};
            const std::vector<int> helio = {435, 435, 435, 435, 435, 435, 1024, 1024};
            const std::vector<int> fourBig = {400, 400, 400, 400, 1024, 1024, 1024, 1024};
            const std::vector<int> oneBig = {500, 500, 500, 500, 500, 500, 500, 1024};
            const std::vector<int> alike = {1024, 1024, 1024, 1024};
            auto snapdragonP = ps2x::choosePlacement(snapdragon, "");
            check("1 + 3 + 2 + 2 cores (Snapdragon 8 Gen 3): cpu2-7 fast, no role placed (measured: no gain)", snapdragonP.fast == 0xFCu && snapdragonP.slow == 0x03u && roles(snapdragonP) == "----");
            auto helioP = ps2x::choosePlacement(helio, "");
            check("6 + 2 cores (Helio G90T): cpu6-7 fast, no role placed (measured: a mask gained nothing)",
                  helioP.fast == 0xC0u && helioP.slow == 0x3Fu && roles(helioP) == "----" && helioP.mask(ThreadRole::GsStage) == 0);
            check("4 + 4 cores (Exynos 9610): no role placed (measured: a mask gained nothing)", roles(ps2x::choosePlacement(fourBig, "")) == "----" && ps2x::choosePlacement(fourBig, "").fast == 0xF0u);
            check("one fast core: no placement", roles(ps2x::choosePlacement(oneBig, "")) == "----");
            auto none = ps2x::choosePlacement(alike, "");
            check("cores all alike (a PC): no placement", none.fast == 0 && roles(none) == "----" &&
                                                              none.mask(ThreadRole::Game) == 0);
            check("no capacities: no placement", ps2x::choosePlacement({}, "").fast == 0);
            check("off: no placement", roles(ps2x::choosePlacement(helio, "off")) == "----");
            auto spec = ps2x::choosePlacement(helio, "game:fast,main:slow,worker:any");
            check("a spec: those roles, the rest any", roles(spec) == "F--S" && spec.mask(ThreadRole::Game) == 0xC0u &&
                                                       spec.mask(ThreadRole::Main) == 0x3Fu);
            // Linux gives a new thread its creator's mask: under a spec a role left "any" must get every core, not keep
            // what it inherited (the first measurements held helpers on the creator's cores)
            check("a spec: a role left any gets every core", spec.spec && spec.mask(ThreadRole::GsStage) == 0xFFu &&
                                                                 spec.mask(ThreadRole::RenderWorker) == 0xFFu);
            check("no spec: a role is left as it is", !helioP.spec && helioP.mask(ThreadRole::GsStage) == 0);
            return bad;
        }

        // The movies' MPEG-2 stream for a one-picture-at-a-time decoder (vcs::mpeg; docs/ANDROID.md "Speed and memory")
        int checkMpegStream()
        {
            int bad = 0;
            auto check = [&](const char *what, bool ok) {
                bad += ok ? 0 : 1;
                std::fprintf(stderr, "[selftest] %s mpeg stream: %s\n", ok ? "ok  " : "FAIL", what);
            };
            // junk, sequence (512x448, 29.97), extension, GOP, picture 1 + slice, picture 2 + slice, sequence, picture 3
            // + slice, sequence end (the stream's shape; the sequence header is what is read from it)
            std::vector<uint8_t> s = {0xAA, 0xBB};
            auto code = [&](uint8_t c, std::initializer_list<uint8_t> body) {
                const size_t at = s.size();
                s.insert(s.end(), {0, 0, 1, c});
                s.insert(s.end(), body);
                return at;
            };
            code(0xB3, {0x20, 0x01, 0xC0, 0x14, 0xFF, 0xFF, 0xE0, 0x18});
            code(0xB5, {0x14, 0x8A});
            code(0xB8, {0x00, 0x08, 0x00, 0x00});
            code(0x00, {0x00, 0x0F, 0xFF, 0xF8});
            code(0x01, {0x11, 0x22});
            const size_t pic2 = code(0x00, {0x00, 0x57, 0xFF, 0xF8});
            code(0x01, {0x33});
            const size_t seq2 = code(0xB3, {0x20, 0x01, 0xC0, 0x14, 0xFF, 0xFF, 0xE0, 0x18});
            code(0x00, {0x00, 0x0F, 0xFF, 0xF8});
            code(0x01, {0x44});
            code(0xB7, {});
            vcs::mpeg::Sequence sq;
            check("the sequence header: 512x448, 29.97 fps", vcs::mpeg::readSequence(s.data(), s.size(), sq) && sq.width == 512 &&
                                                                 sq.height == 448 && sq.frameRate > 29.96 && sq.frameRate < 29.98);
            check("no sequence header: false", !vcs::mpeg::readSequence(s.data() + pic2, seq2 - pic2, sq));
            auto near = [](const uint8_t *p, int r, int g, int b) {
                return std::abs(p[0] - r) <= 1 && std::abs(p[1] - g) <= 1 && std::abs(p[2] - b) <= 1 && p[3] == 255;
            };
            uint8_t px[4];
            vcs::mpeg::yuvToRgba(16, 128, 128, px);
            check("YUV 16 128 128: black", px[0] == 0 && px[1] == 0 && px[2] == 0 && px[3] == 255);
            vcs::mpeg::yuvToRgba(235, 128, 128, px);
            check("YUV 235 128 128: white", px[0] == 255 && px[1] == 255 && px[2] == 255);
            vcs::mpeg::yuvToRgba(81, 90, 240, px);
            check("YUV 81 90 240: BT.601 red", near(px, 255, 0, 0));
            vcs::mpeg::yuvToRgba(145, 54, 34, px);
            check("YUV 145 54 34: BT.601 green", near(px, 0, 255, 0));
            // a 4x2 picture: left half red, right half white; planar and NV12 the same
            const uint8_t y[8] = {81, 81, 235, 235, 81, 81, 235, 235};
            const uint8_t u[2] = {90, 128}, v[2] = {240, 128}, uv[4] = {90, 240, 128, 128};
            uint8_t a[32], b[32];
            vcs::mpeg::i420ToRgba(y, 4, u, v, 2, 1, 4, 2, a);
            vcs::mpeg::i420ToRgba(y, 4, uv, uv + 1, 4, 2, 4, 2, b);
            check("4:2:0 planar: each 2x2 block takes its chroma", near(a, 255, 0, 0) && near(a + 4 * 4 + 4, 255, 0, 0) &&
                                                                     a[2 * 4] == 255 && a[2 * 4 + 1] == 255 && a[7 * 4 + 2] == 255);
            check("NV12 = planar", std::memcmp(a, b, sizeof(a)) == 0);
            return bad;
        }

        // The movies' feed loop (mpeg2/mpeg2_feed.h, what game/vcs_movie.cpp runs on Android) over fake decoders, on every
        // platform: pictures in order, the held-back one from the drain, a picture larger than the window, a picture
        // given without taking bytes, a decoder that takes nothing (the stream ends early, in a bounded number of calls).
        struct FakeMpeg2Decoder final : vcs::mpeg2::Decoder
        {
            // picture i is the bytes [starts[i], starts[i] + sizes[i]) of the stream at `base`; it is taken only whole
            // and only from its first byte, and comes out one call later (display order one behind, as with B pictures)
            const uint8_t *base = nullptr;
            std::vector<size_t> starts, sizes;
            size_t next = 0, calls = 0;
            int held = -1;
            bool refuseAll = false;
            bool lossy = false; // as libmpeg2 (16-byte windows): a cut picture is taken and lost, the rest of
                                // its bytes taken as junk, nothing given
            size_t lost = 0;
            size_t freeAfter = SIZE_MAX; // after taking this picture, the next call gives it without taking bytes
            bool givePending = false;

            void give(int i, vcs::mpeg2::Picture &out) const
            {
                out = vcs::mpeg2::Picture{};
                out.width = static_cast<uint32_t>(i) + 1u;
                out.height = 1;
            }
            size_t decode(const uint8_t *data, size_t bytes, vcs::mpeg2::Picture &out, bool &got) override
            {
                ++calls;
                got = false;
                if (givePending)
                {
                    givePending = false;
                    give(held, out);
                    got = true;
                    held = -1;
                    return 0;
                }
                const size_t at = static_cast<size_t>(data - base);
                if (lossy && !refuseAll && next < starts.size() && at >= starts[next] && (at != starts[next] || bytes < sizes[next]))
                {
                    const size_t end = starts[next] + sizes[next], take = std::min(bytes, end - at);
                    if (at == starts[next])
                        ++lost;
                    if (at + take >= end)
                        ++next; // that picture is gone
                    return take;
                }
                if (refuseAll || next >= starts.size() || data != base + starts[next] || bytes < sizes[next])
                    return 0;
                if (held >= 0)
                {
                    give(held, out);
                    got = true;
                }
                held = static_cast<int>(next);
                givePending = next == freeAfter;
                return sizes[next++];
            }
            bool drain(vcs::mpeg2::Picture &out) override
            {
                if (held < 0)
                    return false;
                give(held, out);
                held = -1;
                return true;
            }
        };

        int checkMpeg2Feed()
        {
            int bad = 0;
            auto check = [&](const char *what, bool ok) {
                bad += ok ? 0 : 1;
                std::fprintf(stderr, "[selftest] %s mpeg2 feed: %s\n", ok ? "ok  " : "FAIL", what);
            };
            // a stream of pictures of these sizes; the widths out, in order, and the feed's state at the end
            struct Run
            {
                std::vector<uint32_t> order;
                vcs::mpeg2::Feed feed;
                size_t calls = 0, size = 0, lost = 0;
            };
            auto run = [](std::vector<size_t> sizes, size_t baseWindow, bool refuseAll, size_t freeAfter, bool lossy = false) {
                FakeMpeg2Decoder d;
                size_t total = 0;
                for (size_t s : sizes)
                {
                    d.starts.push_back(total);
                    d.sizes.push_back(s);
                    total += s;
                }
                std::vector<uint8_t> es(total, 0);
                for (size_t s : d.starts) // each picture starts with a picture start code (00 00 01 00)
                    if (s + 4 <= total)
                        es[s + 2] = 1;
                d.base = es.data();
                d.refuseAll = refuseAll;
                d.lossy = lossy;
                d.freeAfter = freeAfter;
                Run r;
                r.feed.baseWindow = baseWindow;
                r.size = total;
                vcs::mpeg2::Picture p;
                for (int guard = 0; guard < 100000 && vcs::mpeg2::nextPicture(d, es.data(), es.size(), r.feed, p); ++guard)
                    r.order.push_back(p.width);
                r.calls = d.calls;
                r.lost = d.lost;
                return r;
            };
            auto inOrder = [](const Run &r, size_t n) {
                if (r.order.size() != n)
                    return false;
                for (size_t i = 0; i < n; ++i)
                    if (r.order[i] != i + 1)
                        return false;
                return true;
            };
            constexpr size_t W = vcs::mpeg2::Feed::kWindow;
            Run a = run(std::vector<size_t>(10, 100), W, false, SIZE_MAX);
            check("10 small pictures, in order, the held-back one from the drain", inOrder(a, 10) && a.feed.offset == a.size &&
                                                                                       !a.feed.endedEarly);
            // the window reaches the end of the next whole picture (libmpeg2 loses a picture cut by the window's end)
            const uint8_t seq[] = {0, 0, 1, 0xB3, 9, 9, 0, 0, 1, 0xB8, 9, 0, 0, 1, 0x00, 9, 9, 0, 0, 1, 0x01, 9, 0, 0, 1, 0x00, 9};
            check("pictureSpan: header, GOP and the first picture with its slice, up to the next picture",
                  vcs::mpeg2::pictureSpan(seq, sizeof(seq)) == 22);
            check("pictureSpan: from a picture's own start code", vcs::mpeg2::pictureSpan(seq + 11, sizeof(seq) - 11) == 11);
            const uint8_t last[] = {0, 0, 1, 0x00, 9, 0, 0, 1, 0x01, 9, 0, 0, 1, 0xB7};
            check("pictureSpan: a picture before the sequence's end", vcs::mpeg2::pictureSpan(last, sizeof(last)) == 10);
            check("pictureSpan: no start code: all of it", vcs::mpeg2::pictureSpan(seq + 4, 5) == 5);
            Run b = run({100, W + W / 2, 100}, W, false, SIZE_MAX);
            check("a picture larger than the window: the window takes it whole, every picture out",
                  inOrder(b, 3) && !b.feed.endedEarly);
            Run c = run(std::vector<size_t>(8, 100), 64, false, SIZE_MAX);
            check("every picture larger than a small window: all out", inOrder(c, 8) && !c.feed.endedEarly);
            Run d = run(std::vector<size_t>(6, 100), W, false, 2);
            check("a picture given without taking bytes: none skipped", inOrder(d, 6) && d.feed.offset == d.size);
            Run e = run({size_t(1) << 20}, W, true, SIZE_MAX);
            char what[120];
            std::snprintf(what, sizeof(what), "a decoder that takes nothing: the stream ends early, %zu calls (at most 100)",
                          e.calls);
            check(what, e.order.empty() && e.feed.endedEarly && e.feed.offset == e.size && e.calls <= 100);
            {
                // the lossy model itself: a 64-byte window over a 100-byte picture loses it
                FakeMpeg2Decoder m;
                std::vector<uint8_t> es(200, 0);
                m.base = es.data();
                m.starts = {0, 100};
                m.sizes = {100, 100};
                m.lossy = true;
                vcs::mpeg2::Picture p;
                bool got = true;
                const size_t took = m.decode(es.data(), 64, p, got);
                check("the lossy fake (libmpeg2's way): a cut picture taken, lost, nothing given", took == 64 && !got && m.lost == 1);
            }
            Run g = run(std::vector<size_t>(8, 100), 64, false, SIZE_MAX, true);
            check("a decoder that loses cut pictures, a 64-byte smallest window, 100-byte pictures: none cut, all out",
                  inOrder(g, 8) && g.lost == 0 && !g.feed.endedEarly);
            Run f = run({100, vcs::mpeg2::Feed::kMaxWindow + 100}, W, false, SIZE_MAX);
            check("a picture larger than the widest window: the stream ends early, the one before still out",
                  inOrder(f, 1) && f.feed.endedEarly);
            return bad;
        }

#if defined(__ANDROID__)
        // The movies' decoder on Android (libmpeg2 through vcs::mpeg2, src/mpeg2) on tiny made-up streams
        // (debug/mpeg2_test_stream.h) through the game's feed loop: every
        // picture out, the drain's too, the size, the colours where they are; 32x32 red, and 40x24 with blue in its
        // partial last macroblock column (neither side a multiple of 16); then the 32x32 one with a 16-byte smallest
        // window, shorter than any picture: the window must still reach each picture's end (libmpeg2 loses a cut
        // picture instead of waiting for the rest).
        int checkMpeg2Decoder()
        {
            int bad = 0;
            auto check = [&](const char *what, bool ok) {
                bad += ok ? 0 : 1;
                std::fprintf(stderr, "[selftest] %s mpeg2 decoder: %s\n", ok ? "ok  " : "FAIL", what);
            };
            struct Spot
            {
                uint32_t x, y;
                bool blue;
            };
            auto stream = [&](const char *name, const uint8_t *s, size_t n, uint32_t w, uint32_t h, std::vector<Spot> spots,
                              size_t baseWindow) {
                auto decoder = vcs::mpeg2::Decoder::create();
                char what[160];
                std::snprintf(what, sizeof(what), "%s: libmpeg2 set up", name);
                check(what, decoder != nullptr);
                if (!decoder)
                    return;
                vcs::mpeg2::Feed feed;
                feed.baseWindow = baseWindow;
                size_t pictures = 0;
                bool sizeOk = true, colours = true;
                vcs::mpeg2::Picture p;
                for (; pictures < 16 && vcs::mpeg2::nextPicture(*decoder, s, n, feed, p); ++pictures)
                {
                    sizeOk = sizeOk && p.width == w && p.height == h && p.yStride >= w && p.uvStride >= (w + 1) / 2;
                    for (const Spot &sp : spots)
                    {
                        uint8_t rgba[4];
                        vcs::mpeg::yuvToRgba(p.y[sp.y * p.yStride + sp.x], p.u[(sp.y / 2) * p.uvStride + sp.x / 2],
                                             p.v[(sp.y / 2) * p.uvStride + sp.x / 2], rgba);
                        colours = colours && (sp.blue ? rgba[2] >= 240 && rgba[0] <= 16 && rgba[1] <= 16
                                                      : rgba[0] >= 240 && rgba[1] <= 16 && rgba[2] <= 16);
                    }
                }
                std::snprintf(what, sizeof(what), "%s: 6 pictures out of I B P B I P, the drain's included (%zu)", name, pictures);
                check(what, pictures == 6 && !feed.endedEarly);
                std::snprintf(what, sizeof(what), "%s: %ux%u, strides at least the width", name, w, h);
                check(what, sizeOk);
                std::snprintf(what, sizeof(what), "%s: the colours where they are, every picture", name);
                check(what, colours);
            };
            const size_t W = vcs::mpeg2::Feed::kWindow;
            stream("32x32", kMpeg2TestStream, sizeof(kMpeg2TestStream), 32, 32, {{16, 16, false}, {31, 31, false}}, W);
            stream("40x24", kMpeg2TestStream40x24, sizeof(kMpeg2TestStream40x24), 40, 24,
                   {{8, 12, false}, {36, 12, true}, {8, 20, false}, {36, 20, true}, {39, 23, true}}, W);
            stream("32x32, smallest window 16 bytes", kMpeg2TestStream, sizeof(kMpeg2TestStream), 32, 32, {{16, 16, false}}, 16);
            return bad;
        }
#endif

        // What one clock read costs here (information, no verdict; docs/ANDROID.md "Speed and memory": a read can be a
        // system call)
        void reportClockCost()
        {
            constexpr int kReads = 200000;
            const auto t0 = ps2x::hostNow();
            int64_t sink = 0;
            for (int i = 0; i < kReads; ++i)
                sink += ps2x::hostNow().time_since_epoch().count() & 1;
            const double ns = std::chrono::duration<double, std::nano>(ps2x::hostNow() - t0).count() / kReads;
            std::fprintf(stderr, "[selftest] info clock read: %.0f ns each (%lld); hot paths read it %s\n", ns,
                         static_cast<long long>(sink & 1), ps2x::fewClockReads() ? "less often" : "every time");
        }

        // The window surface handshake's state (platform/surface_handshake.h; docs/ANDROID.md "Speed and memory"):
        // every platform, no timing - waits only on answers given before, or with no time at all
        int checkSurfaceHandshake()
        {
            int bad = 0;
            auto check = [&](const char *what, bool ok) {
                bad += ok ? 0 : 1;
                std::fprintf(stderr, "[selftest] %s surface handshake: %s\n", ok ? "ok  " : "FAIL", what);
            };
            platform::SurfaceHandshake h;
            check("at the start: no request, surfaces allowed", h.requests() == 0 && !h.away());
            const uint32_t first = h.going();
            check("the surface going: request 1, surfaces refused", first == 1 && h.requests() == 1 && h.away());
            check("no answer yet: the wait ends unanswered", !h.wait(first, std::chrono::milliseconds(0)));
            h.released(first);
            check("answered: the wait ends answered", h.wait(first, std::chrono::milliseconds(0)));
            h.back();
            check("the window back: surfaces allowed", !h.away());
            const uint32_t second = h.going();
            check("an older answer does not answer a newer request", second == 2 && !h.wait(second, std::chrono::milliseconds(0)));
            h.released(3);
            h.released(2);
            check("answers never go back", h.wait(3, std::chrono::milliseconds(0)));
            return bad;
        }

        // Where a precise clock read is expensive, hot paths read it less often (ps2x::fewClockReadsFor; docs/ANDROID.md
        // ~2.4 us on an Exynos 9610's Cortex-A73s); the coarse clock is on the precise one's time line, never ahead of it
        int checkClockReads()
        {
            int bad = 0;
            auto check = [&](const char *what, bool ok) {
                bad += ok ? 0 : 1;
                std::fprintf(stderr, "[selftest] %s clock reads: %s\n", ok ? "ok  " : "FAIL", what);
            };
            check("2400 ns a read (Cortex-A73 with the erratum guard): fewer", ps2x::fewClockReadsFor(2400.0, nullptr));
            check("4200 ns (its Cortex-A53s): fewer", ps2x::fewClockReadsFor(4200.0, nullptr));
            check("100 ns, 50, 20 (a PC): every read",
                  !ps2x::fewClockReadsFor(100.0, nullptr) && !ps2x::fewClockReadsFor(50.0, nullptr) &&
                      !ps2x::fewClockReadsFor(20.0, nullptr));
            check("400 ns: every read (more than 400 is slow)", !ps2x::fewClockReadsFor(400.0, nullptr));
            check("PS2X_CLOCK_READS=all on a slow clock: every read", !ps2x::fewClockReadsFor(2400.0, "all"));
            check("PS2X_CLOCK_READS=few on a fast clock: fewer", ps2x::fewClockReadsFor(50.0, "few"));
            check("anything else (auto, a typo, empty): the measurement decides",
                  ps2x::fewClockReadsFor(2400.0, "auto") && !ps2x::fewClockReadsFor(50.0, "auto") &&
                      ps2x::fewClockReadsFor(2400.0, "a") && !ps2x::fewClockReadsFor(50.0, "fe") &&
                      !ps2x::fewClockReadsFor(50.0, ""));
            // the IOP's catch-up reads the precise clock only when the coarse one has moved (ps2_iop_native::ClockGate):
            // stale by at most one tick at any batch rate
            ps2_iop_native::ClockGate gate;
            const bool first = gate.due(1000), same = gate.due(1000), moved = gate.due(5000), again = gate.due(5000);
            check("the clock gate: the first batch reads, the same tick does not, a new tick does",
                  first && !same && moved && !again);
            bool behind = true, steady = true;
            uint64_t last = 0;
            for (int i = 0; i < 1000; ++i)
            {
                const uint64_t c = ps2x::coarseNowNs();
                const uint64_t p = static_cast<uint64_t>(
                    std::chrono::duration_cast<std::chrono::nanoseconds>(ps2x::hostNow().time_since_epoch()).count());
                // no bound on how far behind: a preemption between the two reads would fail it on a busy phone, and the
                // failure count is a parity field - only what no timing can break
                behind = behind && c <= p;
                steady = steady && c >= last;
                last = c;
            }
            check("the coarse clock: never ahead of the precise one", behind);
            check("the coarse clock never goes back", steady);
            return bad;
        }

        // The RSL recordings' limit by the device's memory (vcs::rslworld::recordingBudgetFor; docs/ANDROID.md
        // "Speed and memory")
        int checkRecordingBudget()
        {
            int bad = 0;
            constexpr uint64_t GiB = 1ull << 30;
            const struct
            {
                uint64_t ram;
                const char *env;
                size_t mb;
                const char *what;
            } cases[] = {
                {11 * GiB, nullptr, 256, "11 GB: 256 MB"},
                {2961656ull * 1024, nullptr, 96, "3 GB: 96 MB"},
                {6 * GiB - 1, nullptr, 96, "just under 6 GB: 96 MB"},
                {6 * GiB, nullptr, 256, "6 GB: 256 MB"},
                {0, nullptr, 256, "unknown (a PC): 256 MB"},
                {3 * GiB, "64", 64, "VCS_RSL_RECORDINGS_MB=64 wins"},
                {3 * GiB, "0", 0, "VCS_RSL_RECORDINGS_MB=0: no limit"},
                {3 * GiB, "", 96, "an empty VCS_RSL_RECORDINGS_MB: by memory"},
            };
            for (const auto &c : cases)
            {
                const bool ok = vcs::rslworld::recordingBudgetFor(c.ram, c.env) == (c.mb << 20);
                bad += ok ? 0 : 1;
                std::fprintf(stderr, "[selftest] %s recordings limit: %s\n", ok ? "ok  " : "FAIL", c.what);
            }
            // after Android's low-memory signal: 48 MB below 6 GB, unchanged above or unknown
            const struct
            {
                uint64_t ram;
                size_t mb;
                const char *what;
            } low[] = {{2961656ull * 1024, 48, "low memory at 3 GB: 48 MB"},
                       {11 * GiB, 0, "low memory at 11 GB: unchanged"},
                       {0, 0, "low memory, size unknown (a PC): unchanged"}};
            for (const auto &c : low)
            {
                const bool ok = vcs::rslworld::lowMemoryBudgetFor(c.ram) == (c.mb << 20);
                bad += ok ? 0 : 1;
                std::fprintf(stderr, "[selftest] %s recordings limit: %s\n", ok ? "ok  " : "FAIL", c.what);
            }
            return bad;
        }

        int checkMmi()
        {
            struct Q
            {
                uint32_t w[4];
            };
            auto toVec = [](const Q &q) {
                __m128i v;
                std::memcpy(&v, q.w, sizeof(v));
                return v;
            };
            auto fromVec = [](__m128i v) {
                Q q;
                std::memcpy(q.w, &v, sizeof(q.w));
                return q;
            };
            auto half = [](const Q &q, int i) { return static_cast<uint16_t>(q.w[i / 2] >> ((i & 1) * 16)); };
            auto setHalf = [](Q &q, int i, uint16_t h) {
                const int s = (i & 1) * 16;
                q.w[i / 2] = (q.w[i / 2] & ~(0xFFFFu << s)) | (uint32_t(h) << s);
            };

            const char *names[] = {"PADDUH", "PSUBUH", "PABSW", "PABSH", "PSLLVW", "PSRLVW", "PSRAVW"};
            auto model = [&](int op, const Q &rs, const Q &rt) {
                Q r{};
                switch (op)
                {
                case 0:
                case 1:
                    for (int i = 0; i < 8; ++i)
                    {
                        const int a = half(rs, i), b = half(rt, i);
                        const int v = op == 0 ? (a + b > 0xFFFF ? 0xFFFF : a + b) : (a - b < 0 ? 0 : a - b);
                        setHalf(r, i, static_cast<uint16_t>(v));
                    }
                    break;
                case 2:
                    for (int i = 0; i < 4; ++i)
                    {
                        const int64_t x = static_cast<int32_t>(rt.w[i]);
                        const int64_t a = x < 0 ? -x : x;
                        r.w[i] = static_cast<uint32_t>(a > 0x7FFFFFFF ? 0x7FFFFFFF : a);
                    }
                    break;
                case 3:
                    for (int i = 0; i < 8; ++i)
                    {
                        const int x = static_cast<int16_t>(half(rt, i));
                        const int a = x < 0 ? -x : x;
                        setHalf(r, i, static_cast<uint16_t>(a > 0x7FFF ? 0x7FFF : a));
                    }
                    break;
                default:
                    for (int i = 0; i < 2; ++i)
                    {
                        const uint32_t v = rt.w[i * 2], n = rs.w[i * 2] & 31;
                        const uint32_t s = op == 4 ? v << n
                                         : op == 5 ? v >> n
                                                   : static_cast<uint32_t>(static_cast<int32_t>(v) >> n);
                        r.w[i * 2] = s;
                        r.w[i * 2 + 1] = (s & 0x80000000u) ? 0xFFFFFFFFu : 0u;
                    }
                    break;
                }
                return r;
            };
            auto run = [&](int op, const Q &rs, const Q &rt) {
                const __m128i s = toVec(rs), t = toVec(rt);
                switch (op)
                {
                case 0: return fromVec(PS2_PADDUH(s, t));
                case 1: return fromVec(PS2_PSUBUH(s, t));
                case 2: return fromVec(PS2_PABSW(t));
                case 3: return fromVec(PS2_PABSH(t));
                case 4: return fromVec(PS2_PSLLVW(t, s));
                case 5: return fromVec(PS2_PSRLVW(t, s));
                default: return fromVec(PS2_PSRAVW(t, s));
                }
            };

            // Inputs: the issue's PSLLVW example, then 63 pseudo-random pairs whose words are often edge values
            const uint32_t edges[] = {0, 1, 0x7FFF, 0x8000, 0xFFFF, 0x7FFFFFFF, 0x80000000u, 0xFFFFFFFFu, 0x80008000u,
                                      0x7FFF8000u, 0x0000FFFFu, 31, 32, 33};
            uint64_t seed = 0x9E3779B97F4A7C15ull;
            auto next = [&]() {
                seed = seed * 6364136223846793005ull + 1442695040888963407ull;
                const uint32_t r = static_cast<uint32_t>(seed >> 32);
                return (r & 3) == 0 ? edges[(r >> 8) % (sizeof(edges) / sizeof(edges[0]))] : r;
            };
            std::vector<std::pair<Q, Q>> inputs{{Q{{1, 0, 4, 0}}, Q{{0x40000000u, 0, 1, 0}}}};
            while (inputs.size() < 64)
            {
                Q rs, rt;
                for (uint32_t &w : rs.w)
                    w = next();
                for (uint32_t &w : rt.w)
                    w = next();
                inputs.push_back({rs, rt});
            }
            int failures = 0;
            for (int op = 0; op < 7; ++op)
            {
                int bad = 0;
                for (const auto &[rs, rt] : inputs)
                {
                    const Q want = model(op, rs, rt), got = run(op, rs, rt);
                    if (std::memcmp(want.w, got.w, sizeof(want.w)) != 0 && bad++ < 2)
                        std::fprintf(stderr,
                                     "[selftest] %s rs %08x %08x %08x %08x rt %08x %08x %08x %08x: got %08x %08x %08x "
                                     "%08x want %08x %08x %08x %08x\n",
                                     names[op], rs.w[0], rs.w[1], rs.w[2], rs.w[3], rt.w[0], rt.w[1], rt.w[2],
                                     rt.w[3], got.w[0], got.w[1], got.w[2], got.w[3], want.w[0], want.w[1], want.w[2],
                                     want.w[3]);
                }
                std::fprintf(stderr, "[selftest] %s mmi %s: %d of %zu inputs differ\n", bad ? "FAIL" : "ok  ", names[op],
                             bad, inputs.size());
                failures += bad ? 1 : 0;
            }
            return failures;
        }
    }

    namespace
    {
        // The disc at `path` opened as Android's picker gives it: through a file descriptor, closed again at once (the
        // image keeps its own copy: closing ours must not matter). `skip` bytes are read first, so the descriptor's
        // offset is not at the start.
        bool openDiscFd(IsoImage &image, const std::filesystem::path &path, int skip)
        {
#if defined(_WIN32)
            const int fd = _wopen(path.c_str(), _O_RDONLY | _O_BINARY);
#else
            const int fd = ::open(path.c_str(), O_RDONLY);
#endif
            if (fd < 0)
                return false;
            char scratch[64];
            bool opened = skip <= static_cast<int>(sizeof(scratch));
#if defined(_WIN32)
            opened = opened && (skip == 0 || _read(fd, scratch, static_cast<unsigned>(skip)) == skip);
            opened = opened && image.openFd(fd, "the disc by fd");
            _close(fd);
#else
            opened = opened && (skip == 0 || ::read(fd, scratch, static_cast<size_t>(skip)) == skip);
            opened = opened && image.openFd(fd, "the disc by fd");
            ::close(fd);
#endif
            return opened;
        }
    }

    bool compareDiscByFd(const IsoImage &byPath, const std::filesystem::path &path)
    {
        IsoImage byFd;
        if (!openDiscFd(byFd, path, 37))
        {
            std::printf("[disc] check: fd: cannot open: %s\n", byFd.error().c_str());
            return false;
        }
        const uint32_t total = byPath.totalSectors();
        if (byFd.totalSectors() != total || std::strcmp(byFd.kind(), byPath.kind()) != 0)
        {
            std::printf("[disc] check: fd: %s, %u sectors against %s, %u\n", byFd.kind(), byFd.totalSectors(),
                        byPath.kind(), total);
            return false;
        }
        constexpr uint32_t kChunk = 512;
        std::vector<uint8_t> a(size_t(kChunk) * IsoImage::kSectorSize), b(a.size());
        for (uint32_t lba = 0; lba < total; lba += kChunk)
        {
            const uint32_t count = std::min(kChunk, total - lba);
            const bool ra = byPath.readSectors(lba, count, a.data()), rb = byFd.readSectors(lba, count, b.data());
            if (!ra || !rb || std::memcmp(a.data(), b.data(), size_t(count) * IsoImage::kSectorSize) != 0)
            {
                std::printf("[disc] check: fd: sectors %u-%u differ\n", lba, lba + count - 1);
                return false;
            }
        }
        std::printf("[disc] check: fd = path, %u sectors\n", total);
        return true;
    }

    void checkDiscByFd(const IsoImage &byPath, const std::filesystem::path &path)
    {
        if (!std::getenv("VCS_SELFTEST"))
            return;
        IsoImage byFd;
        const bool opened = openDiscFd(byFd, path, 0);
        int differ = 0;
        const uint32_t total = byPath.totalSectors();
        const bool same = opened && byFd.totalSectors() == total && std::strcmp(byFd.kind(), byPath.kind()) == 0;
        if (same)
        {
            std::vector<uint8_t> a(IsoImage::kSectorSize), b(IsoImage::kSectorSize);
            for (uint32_t i = 0; i < 512; ++i)
            {
                // the first 32 sectors (volume descriptors, the root), then spread to the last one
                const uint32_t lba = i < 32 ? i : static_cast<uint32_t>(uint64_t(total - 1) * (i - 32) / 479);
                const bool ra = byPath.readSectors(lba, 1, a.data()), rb = byFd.readSectors(lba, 1, b.data());
                differ += (ra != rb || std::memcmp(a.data(), b.data(), a.size()) != 0) ? 1 : 0;
            }
        }
        const bool ok = same && differ == 0;
        g_discFdFailures += ok ? 0 : 1;
        std::fprintf(stderr, "[selftest] %s disc by fd: %s, %u sectors, 512 read, %d differ%s\n", ok ? "ok  " : "FAIL",
                     opened ? byFd.kind() : "not opened", opened ? byFd.totalSectors() : 0u, differ,
                     opened ? "" : (std::string(" (") + byFd.error() + ")").c_str());
    }

    bool runSelfTest(PS2Runtime &runtime)
    {
        if (!std::getenv("VCS_SELFTEST"))
            return true;
        struct Case
        {
            uint64_t a, b;
        };
        const Case cases[] = {
            {100, 7}, {65521ull * 3 + 5, 65521}, {0xFFFFFFFFull, 65521}, {0x123456789ABCDEFull, 65521},
            {0xFFFFFFFFFFFFFFFFull, 3}, {0x100000000ull, 0x10001}, {0x8000000000000000ull, 0xFFFFFFFFull},
            {12345678901234ull, 987654321ull},
        };
        int failures = 0;
        for (const Case &c : cases)
        {
            const uint64_t div = call2(runtime, FUN_00443c30_0x443c30, 0x00443C30u, c.a, c.b);
            const uint64_t mod = call2(runtime, FUN_00444200_0x444200, 0x00444200u, c.a, c.b);
            const uint64_t mul = call2(runtime, FUN_00443bc8_0x443bc8, 0x00443BC8u, c.a, c.b);
            const bool ok = div == c.a / c.b && mod == c.a % c.b && mul == c.a * c.b;
            failures += ok ? 0 : 1;
            std::fprintf(stderr, "[selftest] %s %llx,%llx: udiv %llx (%llx) umod %llx (%llx) mul %llx (%llx)\n",
                         ok ? "ok  " : "FAIL", (unsigned long long)c.a, (unsigned long long)c.b,
                         (unsigned long long)div, (unsigned long long)(c.a / c.b),
                         (unsigned long long)mod, (unsigned long long)(c.a % c.b),
                         (unsigned long long)mul, (unsigned long long)(c.a * c.b));
        }
        // RenderWare's clip-flag helper (0x32E508: VCLIPw.xyz on a clip-space vertex, the flags read back from vi18):
        // bit 0 x > +|w|, bit 1 x < -|w|, then y, z. The recompiler had + / - swapped and compared with w, not |w|, so
        // the Im3D line clipper cut lines at the wrong plane (the plane trails across the screen, game-internals.md 6k)
        {
            struct ClipCase
            {
                float v[4];
                uint32_t flags;
            };
            const ClipCase clipCases[] = {
                {{2, 0, 0, 1}, 0x01},     {{-2, 0, 0, 1}, 0x02},     {{0, 2, 0, 1}, 0x04},  {{0, -2, 0, 1}, 0x08},
                {{0, 0, 2, 1}, 0x10},     {{0, 0, -2, 1}, 0x20},     {{0.5f, 0, 0, 1}, 0},  {{0.5f, -0.5f, 0, -1}, 0},
                {{2, -3, 0.5f, -1}, 0x09}, {{-2, 3, -4, -1}, 0x26}, {{1, 0, 0, 0}, 0x01},  {{0, 0, 0, 0}, 0},
            };
            constexpr uint32_t kScratch = 0x01F80000u; // free before boot
            uint8_t *rdram = runtime.memory().getRDRAM();
            for (const ClipCase &c : clipCases)
            {
                std::memcpy(rdram + kScratch, c.v, sizeof(c.v));
                const uint32_t got = static_cast<uint32_t>(call2(runtime, FUN_0032e508_0x32e508, 0x0032E508u, kScratch, 0));
                const bool ok = got == c.flags;
                failures += ok ? 0 : 1;
                std::fprintf(stderr, "[selftest] %s vclip (%g, %g, %g, %g): flags %02x (%02x)\n", ok ? "ok  " : "FAIL", c.v[0],
                             c.v[1], c.v[2], c.v[3], got, c.flags);
            }
        }
        // GS host->local PSMT8 upload, then T8 reads must give back the linear input
        // (VCS_SELFTEST_XTX=<loading screen .XTX>: 512x512 indices at 0x4B0).
        if (const char *xtx = std::getenv("VCS_SELFTEST_XTX"))
        {
            std::vector<uint8_t> file;
            if (FILE *f = std::fopen(xtx, "rb"))
            {
                file.resize(263372);
                file.resize(std::fread(file.data(), 1, file.size(), f));
                std::fclose(f);
            }
            if (file.size() >= 0x4B0 + 512 * 512)
            {
                std::vector<uint8_t> vram(4u << 20u);
                GSCpuBackend gs;
                gs.Initialize(vram.data(), static_cast<uint32_t>(vram.size()));
                GSTransferCommand t{};
                t.bitbltbuf.dbp = 8960;
                t.bitbltbuf.dbw = 8;
                t.bitbltbuf.dpsm = GS_PSM_T8;
                t.trxreg.rrw = 512;
                t.trxreg.rrh = 512;
                t.direction = 0;
                gs.BeginTransfer(t);
                gs.UploadImage(file.data() + 0x4B0, 512 * 512);
                int bad = 0;
                for (uint32_t y = 0; y < 512; ++y)
                    for (uint32_t x = 0; x < 512; ++x)
                        if (gs.ReadVram(GS_PSM_T8, 8960, 8, x, y) != file[0x4B0 + y * 512 + x] && bad++ < 4)
                            std::fprintf(stderr, "[selftest] T8 mismatch at %u,%u: read %u want %u\n", x, y,
                                         gs.ReadVram(GS_PSM_T8, 8960, 8, x, y), file[0x4B0 + y * 512 + x]);
                std::fprintf(stderr, "[selftest] T8 upload/read round trip: %d mismatches\n", bad);
                failures += bad ? 1 : 0;
            }
        }
        failures += checkMmi();
        failures += checkIopCatchUp();
        failures += checkBlendRule();
        failures += checkHudClassifier();
        failures += checkCompatBlend();
        failures += checkPostSampler();
        failures += checkAlphaPassDepth();
        failures += checkThreadPlacement();
        failures += checkRecordingBudget();
        failures += checkMpegStream();
#if defined(__ANDROID__)
        failures += checkMpeg2Decoder();
#endif
        failures += checkMpeg2Feed();
        reportClockCost();
        failures += checkClockReads();
        failures += checkSurfaceHandshake();
        failures += checkAudioCatchUp();
        failures += checkTouchPad();
        failures += g_discFdFailures;
        std::fprintf(stderr, "[selftest] %d failure(s)\n", failures);
        return failures == 0;
    }
}
