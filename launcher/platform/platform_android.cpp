// The platform layer on Android (the phone launcher, docs/LAUNCHER.md "Android"): android_native_app_glue's commands
// and input as platform.h's window and input. No cursor, no file dialogs (Java's pickers do that: LauncherActivity),
// no window of our own to open - the activity has it.
#include "platform/platform.h"
#include "platform/platform_android.h"
#include "platform/touch.h"

#include <android/configuration.h>
#include <android/input.h>
#include <android/keycodes.h>
#include <android/log.h>
#include <android/looper.h>
#include <android/native_window.h>
#include <android_native_app_glue.h>

#include <algorithm>
#include <atomic>
#include <cerrno>
#include <cmath>
#include <ctime>

namespace platform
{
    Input input;
    Window window;

    namespace
    {
        android_app *g_app = nullptr;
        ANativeWindow *g_window = nullptr;
        void (*g_windowHook)(ANativeWindow *) = nullptr;
        bool g_lift = false; // a finger lifted this frame: the "mouse" leaves at the frame's end (no hover stays)
        touch::State g_touch;  // the finger as the mouse (touch.h)
        int32_t g_finger = -1; // the pointer id it follows: other fingers do nothing (no pinch in the launcher)
        NativeSurface g_surface{NativeSurface::Android, nullptr, nullptr, 0};
        std::atomic<int> g_cutout[4] = {};
        std::atomic<bool> g_cutoutChanged{false}; // set by Java's thread (nativeInsets): a frame on the launcher's
        float g_density = 1;

        void readConfig()
        {
            if (!g_app || !g_app->config)
                return;
            const int dpi = AConfiguration_getDensity(g_app->config);
            g_density = dpi > 0 && dpi != ACONFIGURATION_DENSITY_ANY && dpi != ACONFIGURATION_DENSITY_NONE ? dpi / 160.0f : 1.0f;
            window.darkMode = AConfiguration_getUiModeNight(g_app->config) == ACONFIGURATION_UI_MODE_NIGHT_YES;
        }

        void readSize()
        {
            if (g_window)
            {
                window.width = ANativeWindow_getWidth(g_window);
                window.height = ANativeWindow_getHeight(g_window);
            }
        }

        void onCommand(android_app *app, int32_t cmd)
        {
            switch (cmd)
            {
            case APP_CMD_INIT_WINDOW:
                g_window = app->window;
                g_surface.surface = g_window;
                readSize();
                window.minimized = false;
                if (g_windowHook)
                    g_windowHook(g_window); // a new window: a renderer may be tried again on it
                break;
            case APP_CMD_TERM_WINDOW:
                // the glue gives the window back when this returns: whoever presents to it lets go now
                if (g_windowHook)
                    g_windowHook(nullptr);
                g_window = nullptr;
                g_surface.surface = nullptr;
                window.minimized = true;
                break;
            case APP_CMD_WINDOW_RESIZED:
            case APP_CMD_CONTENT_RECT_CHANGED:
                readSize();
                break;
            case APP_CMD_CONFIG_CHANGED:
                AConfiguration_fromAssetManager(app->config, app->activity->assetManager);
                readConfig();
                readSize();
                break;
            case APP_CMD_GAINED_FOCUS: window.focused = true; break;
            case APP_CMD_LOST_FOCUS:
                window.focused = false;
                releaseInput();
                touch::cancel(g_touch); // a dialog or the system took over: a landed finger presses nothing
                g_finger = -1;
                break;
            default: break;
            }
            window.needsRedraw = true;
        }

        void pointer(float x, float y)
        {
            input.mouseMoved = input.mouseMoved || x != input.mouseX || y != input.mouseY;
            input.mouseX = x;
            input.mouseY = y;
            input.mouseInside = true;
        }

        int32_t onInput(android_app *, AInputEvent *event)
        {
            window.needsRedraw = true;
            if (AInputEvent_getType(event) == AINPUT_EVENT_TYPE_MOTION)
            {
                const int32_t raw = AMotionEvent_getAction(event);
                const int32_t action = raw & AMOTION_EVENT_ACTION_MASK;
                const size_t changed = size_t((raw & AMOTION_EVENT_ACTION_POINTER_INDEX_MASK) >> AMOTION_EVENT_ACTION_POINTER_INDEX_SHIFT);
                // the first finger only, by its id: a second one does nothing, and the pointer never jumps to it
                int index = -1;
                for (size_t i = 0; i < AMotionEvent_getPointerCount(event); ++i)
                    if (AMotionEvent_getPointerId(event, i) == g_finger)
                        index = int(i);
                switch (action)
                {
                case AMOTION_EVENT_ACTION_DOWN:
                    g_finger = AMotionEvent_getPointerId(event, 0);
                    pointer(AMotionEvent_getX(event, 0), AMotionEvent_getY(event, 0));
                    g_lift = false;
                    touch::down(g_touch);
                    break;
                case AMOTION_EVENT_ACTION_MOVE:
                    if (index >= 0)
                        pointer(AMotionEvent_getX(event, size_t(index)), AMotionEvent_getY(event, size_t(index)));
                    break;
                case AMOTION_EVENT_ACTION_POINTER_UP: // another finger lifted - or ours, with others still down
                    if (index < 0 || size_t(index) != changed)
                        break;
                    [[fallthrough]];
                case AMOTION_EVENT_ACTION_UP:
                    if (index >= 0)
                        pointer(AMotionEvent_getX(event, size_t(index)), AMotionEvent_getY(event, size_t(index)));
                    g_finger = -1;
                    if (touch::up(g_touch).release)
                    {
                        input.down[kMouseLeft] = false;
                        input.released[kMouseLeft] = true;
                        g_lift = true;
                    }
                    break;
                case AMOTION_EVENT_ACTION_CANCEL: // the system took the gesture (a swipe from the edge): no click
                    input.down[kMouseLeft] = false;
                    input.mouseX = input.mouseY = -1e6f;
                    input.mouseInside = false;
                    touch::cancel(g_touch);
                    g_finger = -1;
                    break;
                default: break; // POINTER_DOWN: a second finger, nothing
                }
                return 1;
            }
            if (AInputEvent_getType(event) == AINPUT_EVENT_TYPE_KEY)
            {
                const int32_t code = AKeyEvent_getKeyCode(event);
                if (code == AKEYCODE_BACK || code == AKEYCODE_BUTTON_B || code == AKEYCODE_ESCAPE)
                {
                    if (AKeyEvent_getAction(event) == AKEY_EVENT_ACTION_UP)
                        input.keyPressed[kKeyEscape] = true;
                    return 1; // ours: never the system's (it would finish the activity)
                }
                const bool down = AKeyEvent_getAction(event) == AKEY_EVENT_ACTION_DOWN;
                int vk = 0;
                switch (code)
                {
                case AKEYCODE_DPAD_UP: vk = kKeyUp; break;
                case AKEYCODE_DPAD_DOWN: vk = kKeyDown; break;
                case AKEYCODE_DPAD_LEFT: vk = kKeyLeft; break;
                case AKEYCODE_DPAD_RIGHT: vk = kKeyRight; break;
                case AKEYCODE_TAB: vk = kKeyTab; break;
                case AKEYCODE_ENTER:
                case AKEYCODE_DPAD_CENTER:
                case AKEYCODE_BUTTON_A: vk = kKeyEnter; break;
                default: return 0;
                }
                input.keyDown[vk] = down;
                if (down)
                    input.keyPressed[vk] = true;
                return 1;
            }
            return 0;
        }

        void process(int timeoutMs)
        {
            if (!g_app)
                return;
            if (g_cutoutChanged.exchange(false))
                window.needsRedraw = true;
            for (int timeout = timeoutMs;; timeout = 0)
            {
                android_poll_source *source = nullptr;
                const int r = ALooper_pollOnce(timeout, nullptr, nullptr, reinterpret_cast<void **>(&source));
                if (r == ALOOPER_POLL_CALLBACK)
                    continue;
                if (r < 0)
                    break; // timeout, woken or an error: nothing more now
                if (source)
                    source->process(g_app, source);
            }
            if (g_cutoutChanged.exchange(false))
                window.needsRedraw = true;
        }
    }

    namespace android
    {
        void attach(android_app *app)
        {
            // a new activity in the same process (the :launcher process stays cached after Back on Home): nothing of
            // the last one's may stay - its destroy, its window, a touch
            g_app = app;
            g_window = nullptr;
            g_surface.surface = nullptr;
            g_lift = false;
            g_touch = {};
            g_finger = -1;
            input = Input();
            platform::window = Window();
            app->onAppCmd = onCommand;
            app->onInputEvent = onInput;
            readConfig();
            platform::window.refreshHz = 60;
            platform::window.reducedMotion = false;
        }

        void setWindowHook(void (*hook)(ANativeWindow *)) { g_windowHook = hook; }
        ANativeWindow *window() { return g_window; }
        bool destroyRequested() { return g_app && g_app->destroyRequested; } // the glue's own, per activity

        void cutout(int &left, int &top, int &right, int &bottom)
        {
            left = g_cutout[0];
            top = g_cutout[1];
            right = g_cutout[2];
            bottom = g_cutout[3];
        }

        void setCutout(int left, int top, int right, int bottom)
        {
            g_cutout[0] = left;
            g_cutout[1] = top;
            g_cutout[2] = right;
            g_cutout[3] = bottom;
            g_cutoutChanged = true; // the launcher's thread turns it into a frame (needsRedraw is that thread's)
            wake();
        }

        float density() { return g_density; }
    }

    bool init(const char *, int, int, int, int, std::string &) { return true; }
    void show() {}
    void shutdown() {}
    void *nativeHandle() { return g_window ? &g_surface : nullptr; }
    void setChrome(const Chrome &) {}

    void errorBox(const std::string &text) { __android_log_print(ANDROID_LOG_ERROR, "VCS", "[launcher] %s", text.c_str()); }

    void pumpEvents() { process(0); }

    void waitForEvents(double timeoutSeconds)
    {
        const int ms = timeoutSeconds < 0 ? -1 : int(std::min(timeoutSeconds * 1000.0 + 1.0, 3600000.0));
        process(ms);
    }

    void wake()
    {
        if (g_app && g_app->looper)
            ALooper_wake(g_app->looper);
    }

    void endFrame()
    {
        for (int i = 0; i < 3; ++i)
            input.pressed[i] = input.released[i] = false;
        input.clicks = 0;
        input.wheel = 0;
        input.mouseMoved = false;
        std::fill(std::begin(input.keyPressed), std::end(input.keyPressed), false);
        input.text.clear();
        input.dropped.clear();
        if (g_lift)
        {
            g_lift = false;
            input.mouseX = input.mouseY = -1e6f;
            input.mouseInside = false;
            window.needsRedraw = true; // the hover goes with the finger
        }
        // the touch's next step, for the next frame
        const touch::Step next = touch::frameEnd(g_touch);
        if (next.press)
        {
            input.down[kMouseLeft] = input.pressed[kMouseLeft] = true;
            input.clicks = 1;
        }
        if (next.release)
        {
            input.down[kMouseLeft] = false;
            input.released[kMouseLeft] = true;
            g_lift = true;
        }
        if (next.press || next.release || touch::pending(g_touch))
            window.needsRedraw = true;
    }

    void setModalFrame(void (*)()) {}
    void setCursor(Cursor) {}
    void minimize() {}
    void toggleMaximize() {}
    void restoreAndRaise() {}
    void setDarkFrame(bool) {}

    void releaseInput()
    {
        for (int i = 0; i < 3; ++i)
            input.down[i] = false;
        std::fill(std::begin(input.keyDown), std::end(input.keyDown), false);
        window.needsRedraw = true;
    }

    double now()
    {
        static timespec start{};
        timespec t{};
        clock_gettime(CLOCK_MONOTONIC, &t);
        if (start.tv_sec == 0 && start.tv_nsec == 0)
            start = t;
        return double(t.tv_sec - start.tv_sec) + double(t.tv_nsec - start.tv_nsec) * 1e-9;
    }

    void sleepFor(double seconds)
    {
        if (seconds <= 0)
            return;
        timespec t{time_t(seconds), long((seconds - std::floor(seconds)) * 1e9)};
        while (nanosleep(&t, &t) != 0 && errno == EINTR)
        {
        }
    }

    // Java's pickers do this on a phone (LauncherActivity)
    bool openFileDialog(std::filesystem::path &, const char *, const std::vector<FileType> &) { return false; }
    bool saveFileDialog(std::filesystem::path &, const char *, const std::filesystem::path &, const std::vector<FileType> &,
                        const char *)
    {
        return false;
    }
    bool openFolderDialog(std::filesystem::path &, const char *, const std::filesystem::path &) { return false; }
}
