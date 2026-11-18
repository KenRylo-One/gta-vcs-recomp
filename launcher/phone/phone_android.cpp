// The phone launcher's program (liblauncher.so; docs/LAUNCHER.md "Android", docs/ANDROID.md "Phone launcher"):
// android_main - the NDK glue's thread - draws the phone screens with the launcher's renderer and asks LauncherActivity
// (Java) for what only Java can do (phone::Services through JNI).
//
// The renderer lives only while the activity has a window: made at APP_CMD_INIT_WINDOW (on the next frame), dropped
// inside APP_CMD_TERM_WINDOW - so the launcher holds no GPU memory while the game plays.
#include "phone/phone_screens.h"
#include "phone/phone_services.h"
#include "platform/platform.h"
#include "platform/platform_android.h"
#include "render/draw.h"
#include "render/font.h"
#include "render/renderer.h"
#include "ui/theme.h"
#include "ui/ui.h"

#include "launcher_version.h"

#include <android/asset_manager.h>
#include <android/log.h>
#include <android/native_activity.h>
#include <android_native_app_glue.h>
#include <jni.h>

#include <algorithm>
#include <cstdio>
#include <fstream>
#include <mutex>
#include <sstream>
#include <string>
#include <vector>

#define LOGI(...) __android_log_print(ANDROID_LOG_INFO, "VCS", __VA_ARGS__)
#define LOGE(...) __android_log_print(ANDROID_LOG_ERROR, "VCS", __VA_ARGS__)

namespace
{
    android_app *g_app = nullptr;
    JNIEnv *g_env = nullptr; // the glue's thread, attached once

    // The GPU and graphics API of the last renderer ("Adreno (TM) 750, Vulkan 1.3"; "" before the first): Help shows
    // it, and the report's thread in Java reads it (nativeGraphics) - hence the lock.
    std::mutex g_graphicsLock;
    std::string g_graphics;

    std::string graphics()
    {
        std::lock_guard<std::mutex> lock(g_graphicsLock);
        return g_graphics;
    }

    std::string fromJava(jstring s)
    {
        if (!s)
            return {};
        const char *chars = g_env->GetStringUTFChars(s, nullptr);
        std::string out = chars ? chars : "";
        g_env->ReleaseStringUTFChars(s, chars);
        g_env->DeleteLocalRef(s);
        return out;
    }

    // a method of LauncherActivity returning a String (null: "")
    std::string callString(const char *name, bool &isNull)
    {
        jobject activity = g_app->activity->clazz;
        jclass type = g_env->GetObjectClass(activity);
        jmethodID id = g_env->GetMethodID(type, name, "()Ljava/lang/String;");
        g_env->DeleteLocalRef(type);
        isNull = true;
        if (!id)
        {
            g_env->ExceptionClear();
            return {};
        }
        auto s = static_cast<jstring>(g_env->CallObjectMethod(activity, id));
        if (g_env->ExceptionCheck())
        {
            g_env->ExceptionDescribe();
            g_env->ExceptionClear();
            return {};
        }
        isNull = s == nullptr;
        return fromJava(s);
    }

    std::vector<std::string> lines(const std::string &text)
    {
        std::vector<std::string> out;
        std::istringstream in(text);
        for (std::string line; std::getline(in, line);)
            out.push_back(line);
        return out;
    }

    std::string settingsPath() { return std::string(g_app->activity->internalDataPath) + "/launcher.ini"; }

    class AndroidServices : public phone::Services
    {
    public:
        void refresh(phone::State &s) override
        {
            bool isNull = false;
            const std::vector<std::string> l = lines(callString("state", isNull));
            // version, disc name, disc size, device, then the card's files
            s.version = l.size() > 0 && !l[0].empty() ? l[0] : VCS_VERSION_TEXT;
            s.disc.name = l.size() > 1 ? l[1] : "";
            s.disc.bytes = l.size() > 2 ? std::strtoull(l[2].c_str(), nullptr, 10) : 0;
            s.device = l.size() > 3 ? l[3] : "";
            s.saves = phone::countSaves(l.size() > 4 ? std::vector<std::string>(l.begin() + 4, l.end()) : std::vector<std::string>());
            s.graphics = graphics();
            if (!m_loaded)
            {
                m_loaded = true;
                std::ifstream in(settingsPath());
                for (std::string line; std::getline(in, line);)
                {
                    if (line.rfind("theme=", 0) == 0)
                        s.theme = line.substr(6);
                    else if (line.rfind("reduce_motion=", 0) == 0)
                        s.reduceMotion = line.substr(14) == "1";
                }
            }
        }

        void start(phone::Action action) override
        {
            const std::string name = phone::actionName(action);
            jobject activity = g_app->activity->clazz;
            jclass type = g_env->GetObjectClass(activity);
            jmethodID id = g_env->GetMethodID(type, "start", "(Ljava/lang/String;)V");
            g_env->DeleteLocalRef(type);
            if (!id)
            {
                g_env->ExceptionClear();
                m_failed = "the app's Java side is missing (start)";
                return;
            }
            jstring a = g_env->NewStringUTF(name.c_str());
            g_env->CallVoidMethod(activity, id, a);
            g_env->DeleteLocalRef(a);
            if (g_env->ExceptionCheck())
            {
                g_env->ExceptionDescribe();
                g_env->ExceptionClear();
                m_failed = "could not start " + name;
            }
        }

        bool finished(std::string &message, bool &error) override
        {
            if (!m_failed.empty())
            {
                message = m_failed;
                error = true;
                m_failed.clear();
                return true;
            }
            bool isNull = false;
            const std::string answer = callString("finished", isNull);
            if (isNull)
                return false;
            error = answer.rfind("1\n", 0) == 0;
            message = answer.size() > 2 ? answer.substr(2) : "";
            return true;
        }

        std::vector<std::string> licences() override
        {
            if (m_licences.empty())
            {
                // assets/licenses/<name>.txt (tools/android.py APK_LICENSES): the libraries' names
                if (AAssetDir *dir = AAssetManager_openDir(g_app->activity->assetManager, "licenses"))
                {
                    std::vector<std::string> names;
                    while (const char *file = AAssetDir_getNextFileName(dir))
                    {
                        std::string name = file;
                        for (const char *cut : {"-LICENSE", "-NOTICE", "-hidapi", "-yuv2rgb", "-FTL", "-Apache-2.0", "-MIT", ".txt"})
                            if (const size_t at = name.find(cut); at != std::string::npos)
                                name.resize(at);
                        if (std::find(names.begin(), names.end(), name) == names.end())
                            names.push_back(name);
                    }
                    AAssetDir_close(dir);
                    std::sort(names.begin(), names.end());
                    m_licences = names;
                }
            }
            return m_licences;
        }

        void saveSettings(const phone::State &s) override
        {
            std::ofstream out(settingsPath(), std::ios::trunc);
            out << "theme=" << s.theme << "\nreduce_motion=" << (s.reduceMotion ? 1 : 0) << "\n";
        }

        void quit() override { ANativeActivity_finish(g_app->activity); }

    private:
        bool m_loaded = false;
        std::string m_failed;
        std::vector<std::string> m_licences;
    };

    AndroidServices g_services;

    bool g_rendering = false;   // a renderer on the window
    bool g_renderFailed = false; // it failed on this window: not tried again until the next one
    bool g_readyLogged = false;
    phone::Page g_loggedPage = phone::Page::Home;

    void dropRenderer(ANativeWindow *window)
    {
        if (window)
        {
            g_renderFailed = false; // a new window: worth a try
            return;
        }
        if (!g_rendering)
            return;
        render::fontsShutdown();
        render::rendererShutdown();
        g_rendering = false;
        LOGI("[launcher] the window went: renderer released");
    }

    // Java's fallback when the launcher cannot draw: a dialog that starts the game (the launcher is the app's only
    // entry - a phone where its Vulkan path fails must still reach the game)
    void tellNoRenderer(const std::string &error)
    {
        jobject activity = g_app->activity->clazz;
        jclass type = g_env->GetObjectClass(activity);
        jmethodID id = g_env->GetMethodID(type, "noRenderer", "(Ljava/lang/String;)V");
        g_env->DeleteLocalRef(type);
        if (!id)
        {
            g_env->ExceptionClear();
            return;
        }
        jstring text = g_env->NewStringUTF(error.c_str());
        g_env->CallVoidMethod(activity, id, text);
        g_env->DeleteLocalRef(text);
        if (g_env->ExceptionCheck())
        {
            g_env->ExceptionDescribe();
            g_env->ExceptionClear();
        }
    }

    // the renderer on the current window; false while there is none, or after it failed on this window (said once)
    bool ensureRenderer()
    {
        if (g_rendering)
            return true;
        if (!platform::nativeHandle() || g_renderFailed)
            return false;
        std::string error;
        if (!render::rendererInit(platform::nativeHandle(), platform::window.width, platform::window.height, error) ||
            !render::fontsInit(error))
        {
            LOGE("[launcher] no renderer: %s", error.c_str());
            render::fontsShutdown(); // FreeType may have started before the failure
            render::rendererShutdown();
            g_renderFailed = true;
            tellNoRenderer(error);
            return false;
        }
        g_rendering = true;
        g_readyLogged = false; // a new window: the ready line again
        {
            std::lock_guard<std::mutex> lock(g_graphicsLock);
            g_graphics = render::rendererStats.adapter + ", " + render::rendererStats.api;
        }
        LOGI("[launcher] renderer: %s (%s), %s, %dx%d", render::rendererStats.api.c_str(), render::rendererStats.adapter.c_str(),
             render::fontRasterizer(), platform::window.width, platform::window.height);
        return true;
    }

    // pixels per logical unit: Android's density, smaller when the screen is too small for the phone layout's ~800 x 380
    float scaleFor(int width, int height)
    {
        const float fit = std::min(width / 760.0f, height / 360.0f);
        return std::max(1.0f, std::min(platform::android::density(), fit));
    }
}

phone::Services &phone::services() { return g_services; }

extern "C" JNIEXPORT void JNICALL Java_com_gothamor_vcsrecomp_LauncherActivity_nativeInsets(JNIEnv *, jclass, jint left,
                                                                                           jint top, jint right, jint bottom)
{
    platform::android::setCutout(left, top, right, bottom);
}

// The report's GPU line (LauncherActivity.writeReport, on its own thread)
extern "C" JNIEXPORT jstring JNICALL Java_com_gothamor_vcsrecomp_LauncherActivity_nativeGraphics(JNIEnv *env, jclass)
{
    return env->NewStringUTF(graphics().c_str());
}

void android_main(android_app *app)
{
    g_app = app;
    app->activity->vm->AttachCurrentThread(&g_env, nullptr);
    platform::android::attach(app);
    platform::android::setWindowHook(dropRenderer);
    LOGI("[launcher] start, version %s", VCS_VERSION_TEXT);

    phone::init(g_services, phone::Page::Home);
    double last = platform::now();
    int settle = 1;
    while (!platform::android::destroyRequested())
    {
        // sleep until something wants a frame: input, a window change, an animation, a timer (ui::wakeAt)
        const double t = platform::now();
        const bool want = platform::window.needsRedraw || settle > 0 || ui::state.animating ||
                          (ui::state.wakeAt > 0 && t >= ui::state.wakeAt);
        if (!want || !platform::nativeHandle() || g_renderFailed)
        {
            double timeout = -1;
            if (ui::state.wakeAt > 0)
                timeout = std::max(ui::state.wakeAt - t, 0.0);
            platform::waitForEvents(platform::nativeHandle() && !g_renderFailed ? timeout : -1);
            continue;
        }
        platform::pumpEvents();
        if (platform::android::destroyRequested() || !ensureRenderer())
            continue;

        const double start = platform::now();
        const float dt = float(std::min(start - last, 0.1));
        last = start;
        settle = platform::window.needsRedraw ? 1 : std::max(settle - 1, 0);
        platform::window.needsRedraw = false;
        ui::state.scale = scaleFor(platform::window.width, platform::window.height);
        int l = 0, top = 0, r = 0, b = 0;
        platform::android::cutout(l, top, r, b);
        const float s = ui::state.scale;
        const phone::Insets insets{l / s, top / s, r / s, b / s};

        render::rendererWaitForFrame();
        render::fontsBeginFrame();
        render::beginFrame(float(platform::window.width), float(platform::window.height));
        ui::beginFrame(dt, start);
        phone::frame(float(platform::window.width), float(platform::window.height), insets);
        ui::endFrame();
        platform::endFrame();
        render::endFrame();
        render::rendererRender(phone::clearColor(), platform::window.width, platform::window.height);
        render::rendererPresent(true);
        // for launcher-check (tools/android.py): the window, the scale, the cutout and Play's button; the page shown
        if (!g_readyLogged)
        {
            g_readyLogged = true;
            const core::Rect p = phone::playButton();
            char play[96] = "";
            if (p.w > 0)
                std::snprintf(play, sizeof(play), ", play %.1f,%.1f,%.1f,%.1f", double(p.x), double(p.y), double(p.w), double(p.h));
            LOGI("[launcher] ready: %dx%d, scale %.2f, cutout %d,%d,%d,%d%s", platform::window.width, platform::window.height,
                 double(s), l, top, r, b, play);
        }
        if (phone::page() != g_loggedPage)
        {
            g_loggedPage = phone::page();
            LOGI("[launcher] page %s", phone::pageName(g_loggedPage));
        }
    }
    dropRenderer(nullptr);
    LOGI("[launcher] end");
    app->activity->vm->DetachCurrentThread();
}
