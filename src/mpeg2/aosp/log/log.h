// AOSP's log/log.h, as libmpeg2 uses it (src/mpeg2/CMakeLists.txt): only android_errorWriteLog, a security event
// log of the platform - nothing to log in the game.
#pragma once
#define android_errorWriteLog(tag, subTag) ((void)0)
