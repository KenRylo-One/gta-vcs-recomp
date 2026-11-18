// The phone launcher's state (docs/LAUNCHER.md "Android", docs/ANDROID.md "Phone launcher"): what the screens show, and
// the pure functions behind it - checked by the PC launcher's --self-test on fixtures. The services that fill it (the
// disc, the card, Android's pickers) are phone_services.h.
#pragma once

#include <cstdint>
#include <string>
#include <vector>

namespace phone
{
    // A longer action in the background (Android's pickers show over the launcher meanwhile)
    enum class Action
    {
        None,
        Disc, // choose the disc
        Backup,
        Restore,
        Report,
        Play, // start the game
    };
    const char *actionName(Action action); // what LauncherActivity.start takes: "disc", "backup", ... ("" for None)

    struct Disc
    {
        std::string name; // "" none chosen yet
        uint64_t bytes = 0;
    };

    struct State
    {
        std::string version;     // VERSION
        Disc disc;
        int saves = -1;          // save slots on the memory card (-1: not counted yet)
        std::string device;      // "<maker> <model>, Android <version>"
        std::string graphics;    // the launcher's renderer: "Adreno (TM) 750, Vulkan 1.3"
        Action busy = Action::None; // the action running in the background
        std::string message;     // the last action's result (a toast)
        bool messageError = false;
        std::string theme = "system"; // system, light, dark
        bool reduceMotion = false;
        bool systemDark = true;  // the phone's own dark mode
    };

    // what Home shows and offers
    struct HomeView
    {
        bool canPlay = false;    // a disc is chosen and nothing runs
        std::string discLine;    // under the button
        Action action = Action::Disc; // the big button: Play or Choose disc
    };
    HomeView homeView(const State &s);

    // save slot files ("1 In the beginning") in the card's paths, as tools/backup.py count_saves
    int countSaves(const std::vector<std::string> &cardPaths);

    std::string sizeText(uint64_t bytes);  // "1.6 GB", "640 MB"
    std::string savesText(int saves);      // "No saves yet", "1 save", "12 saves", "" (not counted)
    bool darkTheme(const State &s);        // the player's choice, else the phone's mode
}
