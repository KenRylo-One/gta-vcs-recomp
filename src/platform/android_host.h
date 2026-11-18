// What the game needs from Android itself (docs/ANDROID.md): its folders, its log, and a clean exit. Android only;
// main.cpp calls these under __ANDROID__.
#pragma once

#if defined(__ANDROID__)
#include <filesystem>
#include <string>

namespace vcs::android
{
    // stdout / stderr into logcat (tag "VCS"): the game's own log lines, as the console has them on a PC. First thing
    // in main: a pipe and a thread that reads it.
    void redirectStdioToLogcat();

    // The app's internal folder (/data/user/0/<package>/files): vcs.ini, the memory card, caches, screenshots.
    std::filesystem::path internalDirectory();

    // The app's external folder (/sdcard/Android/data/<package>/files): readable by the app without a permission,
    // writable by adb push - the disc goes there for test runs (tools/android.py push).
    std::filesystem::path externalDirectory();

    // Ends the activity and its task (Activity.finishAndRemoveTask) before the process exits, so Android does not
    // start the game again behind a vanished process.
    void finishActivity();

    // Everything written to stdout / stderr so far into logcat, the last unfinished line too (before an exit).
    void flushLog();

    // The player's disc (docs/ANDROID.md "Disc picker"): the saved choice, else Android's file picker
    // (VCSActivity.pickDisc) - the game's thread waits while it is shown. An fd the caller owns and the file's name, or
    // -1 when the player cancels. confirmDisc: the game checked the picked disc - keep the choice for the next starts.
    // rejectDisc: the picked or saved file was no Vice City Stories disc - the next pickDisc asks again, or (true)
    // opens the disc saved before the launcher's pick (DiscChoice.java).
    int pickDisc(std::string &name);
    void confirmDisc();
    bool rejectDisc();

    // A message the player must acknowledge (an Android dialog; the caller waits for OK).
    void showMessage(const char *title, const std::string &text);

    // The game's every exit on Android: the log flushed, the activity ended, the process gone with `code`. A plain
    // return from SDL_main would leave the process alive under a finished activity, and the next start would meet
    // SDLActivity's System.exit on a live process.
    [[noreturn]] void exitApp(int code);
}
#endif
