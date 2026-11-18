// The PC's stand-in for the phone (phone_services_fake.cpp): --screen phone:* and --self-test.
#pragma once

#include "phone_services.h"

namespace phone
{
    class FakeServices : public Services
    {
    public:
        explicit FakeServices(const std::string &demo = {});
        void refresh(State &s) override;
        void start(Action action) override;
        bool finished(std::string &message, bool &error) override;
        std::vector<std::string> licences() override;
        void saveSettings(const State &s) override;
        void quit() override;

        std::vector<Action> started; // what the screens asked for
        std::string savedTheme;
        bool quitAsked = false;
        std::string theme; // the first refresh's theme (--theme), then the screens' own choice

    private:
        std::string m_demo, m_message;
        bool m_pending = false, m_error = false;
    };
}
