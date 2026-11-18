// The Android platform layer's own part (platform_android.cpp; the phone launcher, docs/LAUNCHER.md "Android"): the
// NDK's android_native_app_glue drives it. Touch is the mouse (a press, a drag, a lift), Back is Escape.
#pragma once

struct android_app;
struct ANativeWindow;

namespace platform::android
{
    // the app's glue: its commands and input go through the platform layer from now on
    void attach(android_app *app);
    // the window: the hook runs inside the glue's commands - with the new window (APP_CMD_INIT_WINDOW), and with null
    // before the system takes the window away (APP_CMD_TERM_WINDOW: the renderer must let go of it there)
    void setWindowHook(void (*hook)(ANativeWindow *window));
    ANativeWindow *window();
    bool destroyRequested();
    // the display cutout from Java (LauncherActivity's insets listener), in pixels
    void cutout(int &left, int &top, int &right, int &bottom);
    void setCutout(int left, int top, int right, int bottom);
    float density(); // the screen's pixels per logical unit as Android sees it (dpi / 160)
}
