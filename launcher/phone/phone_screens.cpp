#include "phone_screens.h"

#include "platform/platform.h"
#include "render/draw.h"
#include "render/font.h"
#include "screens/backdrop.h"
#include "ui/theme.h"
#include "ui/ui.h"
#include "ui/widgets.h"

#include <algorithm>
#include <cmath>

namespace phone
{
    using namespace render;
    using core::Color;
    using core::Rect;
    using core::withAlpha;
    using ui::ButtonStyle;
    using ui::px;

    namespace
    {
        struct Shell
        {
            Services *services = nullptr;
            State state;
            Page page = Page::Home;
            double pageSince = 0;
            double clock = 0;
            double messageAt = -100;
            double refreshedAt = -100;
            float dark = 1;
            Rect play{};
        };
        Shell g;

        constexpr double kMessageSeconds = 4.0;

        void open(Page page)
        {
            if (g.page == page)
                return;
            g.page = page;
            g.pageSince = ui::state.time;
        }

        float reveal(int index)
        {
            if (ui::state.motion <= 0)
                return 1;
            const float t = float((ui::state.time - g.pageSince - index * 0.04) / 0.4);
            if (t < 1)
                ui::keepAnimating();
            return core::easeOutCubic(std::clamp(t, 0.0f, 1.0f));
        }
        void pushReveal(int index)
        {
            const float e = reveal(index);
            pushOpacity(e);
            pushOffset(0, std::round((1 - e) * px(12)));
        }
        void popReveal()
        {
            popOffset();
            popOpacity();
        }


        // ---- the rail ----------------------------------------------------------------------------------------------
        void rail(Rect r)
        {
            rect(r, withAlpha(theme::kSurface, 0.72f));
            rect({r.right() - ui::hairline(), r.y, ui::hairline(), r.h}, theme::ink(0.08f));
            struct Item
            {
                Page page;
                char32_t icon;
                const char *name;
            };
            static const Item items[] = {
                {Page::Home, theme::icon::kPlay, "Home"},       {Page::Disc, theme::icon::kDisc, "Disc"},
                {Page::Saves, theme::icon::kSave, "Saves"},     {Page::Settings, theme::icon::kSettings, "Settings"},
                {Page::Help, theme::icon::kHelp, "Help"},
            };
            const float itemH = std::min(px(64), r.h / 5);
            float y = r.y + (r.h - itemH * 5) / 2;
            for (const Item &item : items)
            {
                const Rect cell{r.x, y, r.w, itemH};
                const ui::Interaction in = ui::interact(ui::id(item.name), cell, true);
                const bool on = g.page == item.page;
                ui::Widget &w = *in.w;
                const Color ink = on ? theme::kPink : core::mix(theme::kDim, theme::kText, w.hover);
                if (on)
                    rect({cell.x + px(10), cell.y + px(6), cell.w - px(20), cell.h - px(12)}, withAlpha(theme::kPink, 0.12f), px(12));
                drawIcon(kFontIcons, px(18), cell.cx(), cell.y + cell.h * 0.40f, ink, item.icon);
                ui::label(kFontSemibold, px(11), {cell.x, cell.y + cell.h * 0.62f, cell.w, px(14)}, ink, item.name, ui::Align::Centre);
                if (in.clicked)
                    open(item.page);
                y += itemH;
            }
        }

        // a page's title over its content area; returns where the content starts
        float title(Rect r, const char *eyebrow, const char *text)
        {
            pushReveal(0);
            ui::eyebrow(r.x, r.y, theme::kPink, eyebrow);
            const float size = px(30);
            const FontMetrics m = metrics(kFontDisplay, size);
            drawText(kFontDisplay, size, r.x - px(1), r.y + px(18) + m.ascent, theme::kText, text);
            popReveal();
            return r.y + px(18) + m.ascent + m.descent + px(14);
        }

        void panel(Rect r)
        {
            shadow(r.offset(0, px(8)), theme::shade(0.4f), px(18), px(theme::kRadius));
            rectEx(r, withAlpha(theme::kSurface, 0.86f), withAlpha(theme::kSurface, 0.80f), px(theme::kRadius),
                   theme::ink(0.07f), ui::hairline());
        }

        bool busy() { return g.state.busy != Action::None; }

        struct PageName
        {
            Page page;
            const char *name;
        };
        constexpr PageName kPageNames[] = {
            {Page::Home, "home"}, {Page::Disc, "disc"}, {Page::Saves, "saves"}, {Page::Settings, "settings"}, {Page::Help, "help"}};

        // ---- the pages ---------------------------------------------------------------------------------------------
        void home(Rect r)
        {
            const HomeView v = homeView(g.state);
            float y = r.y + std::max(px(24), r.h * 0.14f);
            const float left = r.x + px(36);
            pushReveal(0);
            ui::eyebrow(left, y, theme::kPink, "GRAND THEFT AUTO");
            popReveal();
            y += px(20);
            pushReveal(1);
            {
                const float size = fontFound(kFontBrand) ? px(52) : px(44);
                const FontMetrics m = metrics(kFontBrand, size);
                shadow({left, y + m.ascent * 0.35f, measure(kFontBrand, size, "Vice City Stories"), m.ascent * 0.6f},
                       withAlpha(theme::kPink, 0.16f), px(22), px(10));
                drawText(kFontBrand, size, left - px(2), y + m.ascent, theme::kText, "Vice City Stories");
                y += m.ascent + m.descent + px(18);
            }
            popReveal();
            pushReveal(2);
            const Rect big{left, y, px(200), px(52)};
            if (v.action == Action::Play)
            {
                g.play = big;
                const bool starting = g.state.busy == Action::Play;
                if (ui::button(starting ? "Starting..." : "Play", big, ButtonStyle::Primary, theme::icon::kPlay, v.canPlay, px(18)))
                    act(Action::Play);
            }
            else if (ui::button("Choose disc", big, ButtonStyle::Primary, theme::icon::kDisc, !busy(), px(18)))
                act(Action::Disc);
            y += big.h + px(12);
            ui::label(kFontBody, px(theme::kSmall), {left, y, r.w * 0.6f, px(20)}, theme::kDim, v.discLine);
            popReveal();
            pushReveal(3);
            const std::string saves = savesText(g.state.saves);
            ui::label(kFontBody, px(theme::kSmall), {left, r.bottom() - px(34), r.w * 0.6f, px(18)}, theme::kFaint,
                      "Version " + g.state.version + (saves.empty() ? "" : "  \xC2\xB7  " + saves));
            popReveal();
        }

        void disc(Rect r)
        {
            float y = title(r, "YOUR DISC", "Disc");
            pushReveal(1);
            const Rect box{r.x, y, std::min(r.w, px(520)), px(132)};
            panel(box);
            const bool none = g.state.disc.name.empty();
            drawIcon(kFontIcons, px(22), box.x + px(36), box.y + px(40), none ? theme::kAmber : theme::kTeal, theme::icon::kDisc);
            ui::label(kFontSemibold, px(theme::kBody), {box.x + px(66), box.y + px(24), box.w - px(86), px(22)}, theme::kText,
                      none ? "No disc chosen" : g.state.disc.name);
            ui::label(kFontBody, px(theme::kSmall), {box.x + px(66), box.y + px(46), box.w - px(86), px(18)}, theme::kDim,
                      none ? "An .iso or .chd of your own GTA: Vice City Stories (USA)" : sizeText(g.state.disc.bytes));
            const char *label = none ? "Choose disc" : "Choose another disc";
            if (ui::button(label, {box.x + px(20), box.bottom() - px(52), ui::buttonWidth(label, theme::icon::kOpenFile), px(36)},
                           none ? ButtonStyle::Primary : ButtonStyle::Secondary, theme::icon::kOpenFile, !busy()))
                act(Action::Disc);
            popReveal();
            pushReveal(2);
            ui::paragraph(kFontBody, px(theme::kSmall), {r.x, box.bottom() + px(16), std::min(r.w, px(520)), 0}, theme::kFaint,
                          "The game checks the disc when it starts. If it is not the right one, the game goes back to "
                          "the disc you had before. The disc stays where it is: the app only reads it.");
            popReveal();
        }

        void saves(Rect r)
        {
            float y = title(r, "MEMORY CARD", "Saves");
            pushReveal(1);
            const Rect box{r.x, y, std::min(r.w, px(520)), px(150)};
            panel(box);
            const std::string count = savesText(g.state.saves);
            ui::label(kFontSemibold, px(theme::kBody), {box.x + px(22), box.y + px(18), box.w - px(44), px(22)}, theme::kText,
                      count.empty() ? "Memory card" : count);
            ui::paragraph(kFontBody, px(theme::kSmall), {box.x + px(22), box.y + px(44), box.w - px(44), 0}, theme::kDim,
                          "A backup is a .zip of the whole card, which you can keep anywhere. Restoring one replaces the "
                          "card: the current card is backed up first.");
            float bx = box.x + px(20);
            const float by = box.bottom() - px(52);
            const float w1 = ui::buttonWidth("Back up", theme::icon::kSave);
            if (ui::button("Back up", {bx, by, w1, px(36)}, ButtonStyle::Primary, theme::icon::kSave, !busy()))
                act(Action::Backup);
            bx += w1 + px(10);
            if (ui::button("Restore", {bx, by, ui::buttonWidth("Restore", theme::icon::kUndo), px(36)}, ButtonStyle::Secondary,
                           theme::icon::kUndo, !busy()))
                act(Action::Restore);
            popReveal();
        }

        void settings(Rect r)
        {
            float y = title(r, "THIS LAUNCHER", "Settings");
            pushReveal(1);
            const float w = std::min(r.w, px(520));
            const Rect box{r.x, y, w, px(124)};
            panel(box);
            ui::label(kFontSemibold, px(theme::kBody), {box.x + px(22), box.y + px(16), px(160), px(36)}, theme::kText, "Theme");
            static const std::vector<std::string> themes = {"System", "Light", "Dark"};
            int selected = g.state.theme == "light" ? 1 : g.state.theme == "dark" ? 2 : 0;
            if (ui::segmented("#theme", {box.right() - px(262), box.y + px(16), px(240), px(36)}, themes, selected))
            {
                g.state.theme = selected == 1 ? "light" : selected == 2 ? "dark" : "system";
                g.services->saveSettings(g.state);
            }
            ui::label(kFontSemibold, px(theme::kBody), {box.x + px(22), box.y + px(70), px(200), px(36)}, theme::kText, "Reduce motion");
            if (ui::toggle("#motion", {box.right() - px(70), box.y + px(76), px(48), px(26)}, g.state.reduceMotion))
                g.services->saveSettings(g.state);
            popReveal();
            pushReveal(2);
            ui::paragraph(kFontBody, px(theme::kSmall), {r.x, box.bottom() + px(14), w, 0}, theme::kFaint,
                          "The game's own settings (graphics, controls, sound) are in the game: tap MENU at the top of the screen.");
            popReveal();
        }

        void help(Rect r)
        {
            float y = title(r, "WHEN SOMETHING GOES WRONG", "Help");
            const float w = std::min(r.w, px(560));
            pushReveal(1);
            const Rect box{r.x, y, w, px(118)};
            panel(box);
            ui::paragraph(kFontBody, px(theme::kSmall), {box.x + px(22), box.y + px(16), box.w - px(44), 0}, theme::kDim,
                          "A report is a .zip with the app's log, its settings and this phone's model, GPU and Android "
                          "version - no saves, no disc image. Attach it to an issue on GitHub.");
            if (ui::button("Save a report", {box.x + px(20), box.bottom() - px(50), ui::buttonWidth("Save a report", theme::icon::kBug), px(36)},
                           ButtonStyle::Primary, theme::icon::kBug, !busy()))
                act(Action::Report);
            popReveal();
            pushReveal(2);
            float ly = box.bottom() + px(14);
            ui::label(kFontBody, px(theme::kSmall), {r.x, ly, w, px(18)}, theme::kFaint,
                      "Version " + g.state.version + "  \xC2\xB7  " + g.state.device);
            ly += px(20);
            ui::label(kFontBody, px(theme::kSmall), {r.x, ly, w, px(18)}, theme::kFaint, g.state.graphics);
            ly += px(20);
            std::string licences;
            for (const std::string &l : g.services->licences())
                licences += (licences.empty() ? "" : ", ") + l;
            if (!licences.empty())
                ly += ui::paragraph(kFontBody, px(theme::kSmall), {r.x, ly, w, 0}, theme::kFaint, "Open-source licences in the app: " + licences);
            // the FreeType License's credit (the launcher's text is drawn with FreeType on the phone)
            ui::paragraph(kFontBody, px(theme::kSmall), {r.x, ly, w, 0}, theme::kFaint,
                          "Portions of this software are copyright \xC2\xA9 The FreeType Project (www.freetype.org). All rights reserved.");
            popReveal();
        }

        void message(Rect r)
        {
            const double age = ui::state.wall - g.messageAt;
            if (g.state.message.empty() || age > kMessageSeconds)
                return;
            ui::wakeAt(g.messageAt + kMessageSeconds);
            const float e = ui::state.motion > 0 ? core::easeOutCubic(std::clamp(float(age / 0.25), 0.0f, 1.0f)) *
                                                       std::clamp(float((kMessageSeconds - age) / 0.3), 0.0f, 1.0f)
                                                 : 1.0f;
            if (e < 1)
                ui::keepAnimating();
            const float w = std::min(r.w - px(32), measure(kFontSemibold, px(theme::kBody), g.state.message) + px(64));
            const Rect box{r.cx() - w / 2, r.bottom() - px(64) + (1 - e) * px(16), w, px(44)};
            pushOpacity(e);
            shadow(box.offset(0, px(6)), theme::shade(0.4f), px(14), px(22));
            rect(box, theme::kSurfaceTop, px(22));
            const Color c = g.state.messageError ? theme::kRed : theme::kTeal;
            circle(box.x + px(24), box.cy(), px(4), c);
            ui::label(kFontSemibold, px(theme::kBody), {box.x + px(38), box.y, box.w - px(52), box.h}, theme::kText, g.state.message);
            popOpacity();
        }
    }

    bool parsePage(const std::string &name, Page &page)
    {
        for (const PageName &p : kPageNames)
            if (name == p.name)
            {
                page = p.page;
                return true;
            }
        return false;
    }

    void init(Services &services, Page page, double clockOffset)
    {
        g = Shell();
        g.services = &services;
        g.page = page;
        g.clock = clockOffset;
        g.state.systemDark = platform::window.darkMode;
        services.refresh(g.state);
        g.dark = darkTheme(g.state) ? 1.0f : 0.0f;
        theme::apply(g.dark);
    }

    void frame(float width, float height, const Insets &insets)
    {
        poll();
        g.state.systemDark = platform::window.darkMode;
        ui::state.motion = g.state.reduceMotion || platform::window.reducedMotion ? 0.0f : 1.0f;
        ui::animate(g.dark, darkTheme(g.state) ? 1.0f : 0.0f, 8.0f);
        theme::apply(g.dark);

        if (platform::input.key(platform::kKeyEscape))
            back();

        g.play = {};
        const Rect window{0, 0, width, height};
        screens::drawBackdrop(window, g.page == Page::Home ? 1.0f : 0.35f, true, g.clock);
        if (g.page != Page::Home)
            rect(window, withAlpha(theme::kNight, 0.45f));
        const Rect safe{window.x + px(insets.left), window.y + px(insets.top), window.w - px(insets.left + insets.right),
                        window.h - px(insets.top + insets.bottom)};
        const float railW = px(84);
        rail({safe.x, safe.y, railW, safe.h});
        const Rect content{safe.x + railW + px(28), safe.y + px(24), safe.w - railW - px(56), safe.h - px(36)};
        ui::pushId(int(g.page));
        switch (g.page)
        {
        case Page::Home: home({safe.x + railW, safe.y, safe.w - railW, safe.h}); break;
        case Page::Disc: disc(content); break;
        case Page::Saves: saves(content); break;
        case Page::Settings: settings(content); break;
        case Page::Help: help(content); break;
        }
        ui::popId();
        message(safe);
        if (busy() && g.state.busy != Action::Play)
            ui::spinner(safe.right() - px(28), safe.y + px(28), px(8), theme::kPink, px(2));
    }

    void act(Action action)
    {
        if (busy() || action == Action::None)
            return; // one at a time (the buttons are disabled meanwhile)
        g.state.busy = action;
        g.state.message.clear();
        g.services->start(action);
    }

    void poll()
    {
        Services &s = *g.services;
        // the background action's end, and a fresh read of the disc / card now and then (the game may have saved)
        std::string text;
        bool error = false;
        if (s.finished(text, error))
        {
            g.state.busy = Action::None;
            g.state.message = text;
            g.state.messageError = error;
            g.messageAt = ui::state.wall;
            s.refresh(g.state);
            g.refreshedAt = ui::state.wall;
        }
        if (!busy() && ui::state.wall - g.refreshedAt > 5)
        {
            s.refresh(g.state);
            g.refreshedAt = ui::state.wall;
        }
        if (busy())
            ui::wakeAt(ui::state.wall + 0.25); // the answer comes from Java: look again soon
    }

    void back()
    {
        if (g.page != Page::Home)
            open(Page::Home);
        else if (g.services)
            g.services->quit();
    }

    core::Color clearColor() { return theme::kNight; }

    const State &state() { return g.state; }

    Page page() { return g.page; }

    const char *pageName(Page page)
    {
        for (const PageName &p : kPageNames)
            if (p.page == page)
                return p.name;
        return "?";
    }

    core::Rect playButton() { return g.play; }
}
