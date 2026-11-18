// The touch pad (docs/ANDROID.md "Controls and sound", docs/CONTROLS.md "Touch"): an on-screen DualShock 2 that feeds
// the same PS2 pad as a gamepad and the keyboard (vcs_input's readPad). A floating move stick on the left, a floating
// camera stick on the right, the buttons where a DualShock has them, and two icons for the settings menu (F2) and the
// trainer (F5).
//
// The mapping from fingers to the pad is a pure function of the fingers, the layout and the state the sticks keep
// between frames - VCS_SELFTEST checks it (src/debug/selftest.cpp). The platform layer collects the fingers, the
// presenter's UI frame draws the layout (drawOverlay), and the game thread reads the result (current).
#pragma once

#include <cstddef>
#include <cstdint>
#include <vector>

namespace vcs::touch
{
    // the DualShock 2's buttons in the pad report's bits (as vcs_input's)
    enum : uint16_t
    {
        kSelect = 0x0001, kL3 = 0x0002, kR3 = 0x0004, kStart = 0x0008, kUp = 0x0010, kRight = 0x0020, kDown = 0x0040,
        kLeft = 0x0080, kL2 = 0x0100, kR2 = 0x0200, kL1 = 0x0400, kR1 = 0x0800, kTriangle = 0x1000, kCircle = 0x2000,
        kCross = 0x4000, kSquare = 0x8000,
    };

    enum class Kind : uint8_t
    {
        Button,  // a PS2 button (mask)
        Menu,    // the settings menu (F2)
        Trainer, // the trainer (F5)
    };

    struct Control
    {
        Kind kind = Kind::Button;
        uint16_t mask = 0;
        float x = 0.0f, y = 0.0f, r = 0.0f; // centre and radius, in window pixels
        const char *label = "";
    };

    struct Layout
    {
        float width = 0.0f, height = 0.0f;
        float stickRadius = 0.0f;           // a full deflection: the finger this far from where it landed
        float moveX = 0.0f, moveY = 0.0f;   // where the sticks are drawn while no finger holds them
        float lookX = 0.0f, lookY = 0.0f;
        std::vector<Control> controls;
    };
    // `scale`: the Size setting (1 = 100 %). Positions follow the window's height, so a wide phone keeps the controls in
    // its side bands beside a 4:3 picture.
    Layout makeLayout(float width, float height, float scale);
    const Control *find(const Layout &layout, Kind kind, uint16_t mask = 0);
    constexpr float kHitScale = 1.25f; // a button counts a little outside its drawn circle

    struct Finger
    {
        int64_t id = 0;
        float x = 0.0f, y = 0.0f; // window pixels
    };

    struct Stick
    {
        int64_t finger = -1;              // the finger that holds it, -1: none
        float ox = 0.0f, oy = 0.0f;       // where it is centred: the finger's landing point, fixed while held
        float x = 0.0f, y = 0.0f;         // the finger now
    };

    struct State
    {
        Stick move, look;
        std::vector<int64_t> known; // the fingers of the last frame (a finger not in it has just landed)
        std::vector<int64_t> icons; // fingers that landed on an icon: they press nothing else until lifted
    };

    struct Pad
    {
        uint16_t buttons = 0;
        float lx = 0.0f, ly = 0.0f, rx = 0.0f, ry = 0.0f; // -1..1, y down as a gamepad's
        bool menu = false, trainer = false;               // an icon was tapped this frame
        bool touched = false;                             // a finger is down
    };

    // One host frame: the fingers down now -> the pad. A finger that lands on a button presses whatever button it is
    // over while it stays down (a thumb rolls from Cross to Square); one that lands elsewhere on the left half holds the
    // move stick, on the right half the camera stick, until it is lifted.
    Pad update(State &state, const Layout &layout, const Finger *fingers, size_t count);

    // Fingers that are down while a menu has the input (or while the overlay is not shown yet) press nothing until they
    // are lifted: a tap that closes a menu over Cross must not press Cross, a stick held through a menu must not steer.
    void ignoreAll(State &state, const Finger *fingers, size_t count);

    // Is the overlay shown: the Touch controls setting (0 Off, 1 Auto, 2 Always), a gamepad / the keyboard used after
    // the last touch, a touch seen at all, a phone (Auto shows it from the start there unless a gamepad is connected).
    bool shownFor(int mode, bool otherLast, bool touchedEver, bool phone, bool gamepad);

    // Size's range: up to kMaxSize % no two hit circles overlap on the target screens (the self-test checks it)
    constexpr int kMinSize = 50, kMaxSize = 120;

    // A touched button stays down at least kMinPressMs from its press (a tap lasts one host frame; the game reads the
    // pad once per game frame at 30 fps and looks for changes between frames). `nowMs`: the host's clock.
    constexpr double kMinPressMs = 100.0;
    struct Hold
    {
        double pressedAt[16] = {};
        uint16_t held = 0; // the buttons stretch last returned
    };
    uint16_t stretch(Hold &hold, uint16_t buttons, double nowMs);

    // ---- the game's side (vcs_touch.cpp) ----
    void registerSettings();
    // main thread, once per host frame: the fingers from the platform layer, the pad for the game thread, the icons'
    // actions (F2 / F5) and the overlay drawn into the UI frame; `blocked`: a menu has the input (no pad, no overlay)
    void onHostFrame(bool blocked);
    Pad current();      // game thread: the pad of the last host frame (nothing while hidden or blocked)
    bool visible();     // the overlay is shown (touch used last, the setting not Off)
    bool logOn();       // VCS_TOUCH_LOG=1: the fingers' pad and what the game reads of it, twice a second
    void noteOtherDevice(); // a gamepad or the keyboard was used: Auto hides the overlay until the next touch
}
