#include "phone_model.h"

#include <cstdio>

namespace phone
{
    const char *actionName(Action action)
    {
        switch (action)
        {
        case Action::None: return "";
        case Action::Disc: return "disc";
        case Action::Backup: return "backup";
        case Action::Restore: return "restore";
        case Action::Report: return "report";
        case Action::Play: return "play";
        }
        return "";
    }

    HomeView homeView(const State &s)
    {
        HomeView v;
        const bool idle = s.busy == Action::None;
        if (s.disc.name.empty())
        {
            v.action = Action::Disc;
            v.discLine = "Choose your GTA: Vice City Stories disc (.iso or .chd) to play.";
            return v;
        }
        v.action = Action::Play;
        v.canPlay = idle;
        v.discLine = s.disc.name + (s.disc.bytes ? "  \xC2\xB7  " + sizeText(s.disc.bytes) : std::string());
        return v;
    }

    int countSaves(const std::vector<std::string> &cardPaths)
    {
        int n = 0;
        for (const std::string &p : cardPaths)
        {
            const size_t slash = p.rfind('/');
            if (slash == std::string::npos || slash + 2 >= p.size())
                continue;
            const char first = p[slash + 1], second = p[slash + 2];
            if (first >= '0' && first <= '9' && second == ' ')
                ++n;
        }
        return n;
    }

    std::string sizeText(uint64_t bytes)
    {
        char text[32];
        if (bytes >= 1000000000ull)
            std::snprintf(text, sizeof(text), "%.1f GB", double(bytes) / 1e9);
        else
            std::snprintf(text, sizeof(text), "%.0f MB", double(bytes) / 1e6);
        return text;
    }

    std::string savesText(int saves)
    {
        if (saves < 0)
            return "";
        if (saves == 0)
            return "No saves yet";
        return std::to_string(saves) + (saves == 1 ? " save" : " saves");
    }

    bool darkTheme(const State &s) { return s.theme == "dark" || (s.theme != "light" && s.systemDark); }
}
