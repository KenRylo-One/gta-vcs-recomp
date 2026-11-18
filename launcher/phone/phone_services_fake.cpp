// The phone launcher's services on the PC (docs/LAUNCHER.md "Android"): fixed answers, for --screenshot --screen
// phone:<page> [--demo nodisc|busy|error|done] and --self-test. Nothing here touches a phone or the disk.
#include "phone_services_fake.h"

namespace phone
{
    FakeServices::FakeServices(const std::string &demo) : m_demo(demo)
    {
        if (demo == "error")
        {
            m_pending = true;
            m_message = "The backup could not be written: no space left";
            m_error = true;
        }
        else if (demo == "done")
        {
            m_pending = true;
            m_message = "Backed up 3 saves";
        }
    }

    void FakeServices::refresh(State &s)
    {
        s.version = "0.3.0";
        s.device = "Test phone, Android 15";
        s.graphics = "Adreno (TM) 750, Vulkan 1.3";
        if (m_demo == "nodisc")
        {
            s.disc = {};
            s.saves = 0;
        }
        else
        {
            s.disc = {"Vice City Stories (USA).iso", 1680000000ull};
            s.saves = 3;
        }
        if (m_demo == "busy")
            s.busy = Action::Backup;
        if (!theme.empty())
            s.theme = theme;
        theme.clear();
    }

    void FakeServices::start(Action action)
    {
        started.push_back(action);
        m_pending = true;
        m_message = action == Action::Play ? "" : std::string("Done: ") + actionName(action);
        m_error = false;
    }

    bool FakeServices::finished(std::string &message, bool &error)
    {
        if (!m_pending || m_demo == "busy")
            return false;
        m_pending = false;
        message = m_message;
        error = m_error;
        return true;
    }

    std::vector<std::string> FakeServices::licences() { return {"SDL", "FreeType", "libchdr", "FFmpeg"}; }

    void FakeServices::saveSettings(const State &s) { savedTheme = s.theme; }

    void FakeServices::quit() { quitAsked = true; }
}
