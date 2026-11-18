# The Android pipeline's smoke test (docs/ANDROID.md "Toolchain and APK"; python tools/android.py hello): a small
# SDL_main as libmain.so, SDL3 static inside it like the game's, through the same APK steps. It proves the NDK, SDL's
# Java glue, the APK layout, signing, install and the control port before the game's library goes the same way.
cmake_minimum_required(VERSION 3.21)
project(vcs_android_hello C CXX)  # SDL's static library has C++ parts (HIDAPI on Android): link with libc++

if(NOT ANDROID)
    message(FATAL_ERROR "android/hello is built by tools/android.py with the NDK")
endif()

include(FetchContent)
set(SDL_SHARED OFF CACHE BOOL "" FORCE)
set(SDL_STATIC ON CACHE BOOL "" FORCE)
set(SDL_TEST_LIBRARY OFF CACHE BOOL "" FORCE)
FetchContent_Declare(
    SDL3
    GIT_REPOSITORY "https://github.com/libsdl-org/SDL.git"
    GIT_TAG "release-3.4.18"   # the game's pin (src/platform/CMakeLists.txt)
    GIT_SHALLOW TRUE
)
FetchContent_MakeAvailable(SDL3)

add_library(main SHARED main.c)
target_link_libraries(main PRIVATE SDL3::SDL3-static log android)
set_target_properties(main PROPERTIES LIBRARY_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}" LINKER_LANGUAGE CXX)
# SDL's JNI_OnLoad lives in the static library: nothing references it, so the linker would drop it
# 16 KB pages: Android 15+ devices may use them (docs/ANDROID.md)
target_link_options(main PRIVATE "-Wl,--undefined=JNI_OnLoad" "-Wl,-z,max-page-size=16384")
