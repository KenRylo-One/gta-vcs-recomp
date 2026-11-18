// Android host pieces (android_host.h), in the platform library: it sees SDL, the game target does not.
// redirectStdioToLogcat follows upstream PS2Recomp's (ps2xRuntime/src/main.cpp, not built here).
#include "android_host.h"

#if defined(__ANDROID__)
#include <SDL3/SDL.h>
#include <SDL3/SDL_system.h>

#include <android/log.h>
#include <fcntl.h>
#include <jni.h>
#include <unistd.h>

#include <cstdio>
#include <cstdlib>
#include <string>
#include <thread>

namespace vcs::android
{
    namespace
    {
        std::thread g_logReader; // joined by flushLog, so nothing written before the exit is lost
    }

    void redirectStdioToLogcat()
    {
        static bool done = false;
        if (done)
            return;
        done = true;
        int fds[2];
        if (pipe(fds) != 0)
            return;
        std::setvbuf(stdout, nullptr, _IOLBF, 0); // a line at a time, as on a console
        std::setvbuf(stderr, nullptr, _IONBF, 0);
        dup2(fds[1], STDOUT_FILENO);
        dup2(fds[1], STDERR_FILENO);
        close(fds[1]);
        const int readEnd = fds[0];
        g_logReader = std::thread([readEnd] {
            char buffer[4096];
            std::string line;
            for (;;)
            {
                const ssize_t n = read(readEnd, buffer, sizeof(buffer));
                if (n <= 0)
                    break;
                for (ssize_t i = 0; i < n; ++i)
                {
                    if (buffer[i] == '\n')
                    {
                        __android_log_write(ANDROID_LOG_INFO, "VCS", line.c_str());
                        line.clear();
                    }
                    else if (line.size() < 4000) // logcat's line limit is ~4 KB
                        line.push_back(buffer[i]);
                }
            }
            if (!line.empty()) // a last line without its newline
                __android_log_write(ANDROID_LOG_INFO, "VCS", line.c_str());
            close(readEnd);
        });
    }

    void flushLog()
    {
        if (!g_logReader.joinable())
            return;
        std::fflush(stdout);
        std::fflush(stderr);
        // the pipe's write end is fds 1 and 2: pointed elsewhere, the reader sees the end after what is buffered
        const int null = open("/dev/null", O_WRONLY);
        if (null >= 0)
        {
            dup2(null, STDOUT_FILENO);
            dup2(null, STDERR_FILENO);
            close(null);
            g_logReader.join();
        }
    }

    [[noreturn]] void exitApp(int code)
    {
        flushLog();
        finishActivity();
        std::_Exit(code);
    }

    std::filesystem::path internalDirectory()
    {
        const char *path = SDL_GetAndroidInternalStoragePath();
        return path ? std::filesystem::path(path) : std::filesystem::path("/data/local/tmp");
    }

    std::filesystem::path externalDirectory()
    {
        const char *path = SDL_GetAndroidExternalStoragePath();
        return path ? std::filesystem::path(path) : std::filesystem::path();
    }

    namespace
    {
        // f(env, activity, its class) with VCSActivity, then a Java exception (a bug in VCSActivity, a method not found
        // - not the player's cancel) described into logcat and cleared. False when there is no activity, or f threw.
        template <typename F>
        bool withActivity(F &&f)
        {
            auto *env = static_cast<JNIEnv *>(SDL_GetAndroidJNIEnv());
            auto activity = static_cast<jobject>(SDL_GetAndroidActivity());
            if (!env || !activity)
                return false;
            jclass type = env->GetObjectClass(activity);
            f(env, activity, type);
            const bool threw = env->ExceptionCheck();
            if (threw)
            {
                env->ExceptionDescribe();
                env->ExceptionClear();
            }
            env->DeleteLocalRef(type);
            env->DeleteLocalRef(activity); // SDL_GetAndroidActivity hands out a local reference
            return !threw;
        }

        // a method without arguments: "()V" / "()Z" (false when it fails)
        void callVoid(const char *method)
        {
            withActivity([&](JNIEnv *env, jobject activity, jclass type) {
                if (jmethodID id = env->GetMethodID(type, method, "()V"))
                    env->CallVoidMethod(activity, id);
            });
        }

        bool callBool(const char *method)
        {
            bool result = false;
            const bool ok = withActivity([&](JNIEnv *env, jobject activity, jclass type) {
                if (jmethodID id = env->GetMethodID(type, method, "()Z"))
                    result = env->CallBooleanMethod(activity, id) == JNI_TRUE;
            });
            return ok && result;
        }
    }

    int pickDisc(std::string &name)
    {
        int fd = -1;
        if (!withActivity([&](JNIEnv *env, jobject activity, jclass type) {
                if (jmethodID pick = env->GetMethodID(type, "pickDisc", "()I"))
                    fd = env->CallIntMethod(activity, pick);
            }))
            return -1;
        withActivity([&](JNIEnv *env, jobject activity, jclass type) {
            if (jmethodID getName = env->GetMethodID(type, "discName", "()Ljava/lang/String;"))
                if (auto text = static_cast<jstring>(env->CallObjectMethod(activity, getName)))
                {
                    if (const char *chars = env->GetStringUTFChars(text, nullptr))
                    {
                        name = chars;
                        env->ReleaseStringUTFChars(text, chars);
                    }
                    env->DeleteLocalRef(text);
                }
        });
        return fd;
    }

    void showMessage(const char *title, const std::string &text)
    {
        SDL_ShowSimpleMessageBox(SDL_MESSAGEBOX_WARNING, title, text.c_str(), nullptr);
    }

    bool rejectDisc() { return callBool("rejectDisc"); }

    void confirmDisc() { callVoid("confirmDisc"); }

    void finishActivity() { callVoid("finishAndRemoveTask"); }
}
#endif
