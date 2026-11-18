// What the phone launcher asks of the phone (docs/LAUNCHER.md "Android"): the disc, the memory card, Android's pickers,
// starting the game. phone_android.cpp answers through JNI (LauncherActivity's Java); the PC launcher has a fake one
// (phone_services_fake.cpp) for --screen phone:* and --self-test.
#pragma once

#include "phone_model.h"

#include <string>
#include <vector>

namespace phone
{
    class Services
    {
    public:
        virtual ~Services() = default;
        // the disc chosen, the card's saves, the device - quick reads on the UI thread
        virtual void refresh(State &s) = 0;
        virtual void start(Action action) = 0; // in the background; its end comes through finished()
        // the background action ended: its message (an error or not); false while it runs or when none ran
        virtual bool finished(std::string &message, bool &error) = 0;
        virtual std::vector<std::string> licences() = 0; // the APK's licence files' names
        virtual void saveSettings(const State &s) = 0;   // the launcher's theme and reduce motion
        virtual void quit() = 0;                         // leave the app (Back on Home)
    };

    Services &services();
}
