// The Android pipeline's smoke test (android/hello/CMakeLists.txt): one logcat line, one answer on the game's control
// channel - the abstract Unix socket @vcs-control, as the game listens on Android (ps2_control.cpp; tools/android.py
// hello reaches it through adb forward tcp:47616 localabstract:vcs-control) - then back to SDL.
#include <SDL3/SDL.h>
#include <SDL3/SDL_main.h>

#include <android/log.h>
#include <poll.h>
#include <stddef.h>
#include <stdio.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/system_properties.h>
#include <sys/un.h>
#include <unistd.h>

#define CONTROL_SOCKET "vcs-control"

int main(int argc, char *argv[])
{
    (void)argc;
    (void)argv;
    char model[PROP_VALUE_MAX] = "?";
    __system_property_get("ro.product.model", model);
    const int v = SDL_GetVersion();
    __android_log_print(ANDROID_LOG_INFO, "VCS", "[hello] SDL_main on %s, SDL %d.%d.%d, env VCS_HELLO=%s", model,
                        SDL_VERSIONNUM_MAJOR(v), SDL_VERSIONNUM_MINOR(v), SDL_VERSIONNUM_MICRO(v),
                        SDL_getenv("VCS_HELLO") ? SDL_getenv("VCS_HELLO") : "(none)");

    // an abstract name: sun_path starts with a zero byte, the length counts the name only (no terminator)
    struct sockaddr_un addr;
    memset(&addr, 0, sizeof addr);
    addr.sun_family = AF_UNIX;
    const size_t name = strlen(CONTROL_SOCKET);
    memcpy(addr.sun_path + 1, CONTROL_SOCKET, name);
    const socklen_t length = (socklen_t)(offsetof(struct sockaddr_un, sun_path) + 1 + name);
    const int server = socket(AF_UNIX, SOCK_STREAM, 0);
    if (server < 0 || bind(server, (struct sockaddr *)&addr, length) != 0 || listen(server, 1) != 0)
    {
        __android_log_print(ANDROID_LOG_ERROR, "VCS", "[hello] cannot listen on @%s", CONTROL_SOCKET);
        return 1;
    }
    __android_log_print(ANDROID_LOG_INFO, "VCS", "[hello] listening on @%s", CONTROL_SOCKET);
    struct pollfd pfd = {server, POLLIN, 0};
    if (poll(&pfd, 1, 60000) == 1)
    {
        const int client = accept(server, NULL, NULL);
        char line[160];
        const int n = snprintf(line, sizeof line, "vcs-hello %s\n", model);
        if (client >= 0)
        {
            send(client, line, (size_t)n, 0);
            close(client);
        }
        __android_log_print(ANDROID_LOG_INFO, "VCS", "[hello] answered: %.*s", n - 1, line);
    }
    else
        __android_log_print(ANDROID_LOG_WARN, "VCS", "[hello] nobody asked within 60 s");
    close(server);
    return 0;
}
