// The phone launcher's screens (docs/LAUNCHER.md "Android"): a rail of five pages on the left - Home, Disc, Saves,
// Settings, Help - laid out for a landscape phone (~800 x 380 logical units). They see only phone::State and
// phone::Services: the same code draws on the phone (liblauncher.so) and in the PC launcher's
// --screenshot --screen phone:<page>.
#pragma once

#include "core/math.h"
#include "phone_services.h"

#include <string>

namespace phone
{
    enum class Page
    {
        Home,
        Disc,
        Saves,
        Settings,
        Help,
    };
    bool parsePage(const std::string &name, Page &page); // "home", "disc", "saves", "settings", "help"

    struct Insets // the display cutout and the system bars, logical units
    {
        float left = 0, top = 0, right = 0, bottom = 0;
    };

    void init(Services &services, Page page, double clockOffset = 0);
    // the whole window, every frame (between ui::beginFrame and ui::endFrame); width / height in pixels
    void frame(float width, float height, const Insets &insets);
    void back();             // Android's Back: a page goes Home; Home leaves the app
    void act(Action action); // a button's action (busy until it ends)
    void poll();             // the background action's end, and a fresh read now and then (frame() calls it first)
    core::Color clearColor();
    const State &state();    // tests
    Page page();             // the page shown (the phone's log: launcher-check)
    const char *pageName(Page page);
    // Play's button on the last frame, pixels (w 0: not shown) - launcher-check taps it
    core::Rect playButton();
}
