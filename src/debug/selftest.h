#pragma once

#include <filesystem>

class PS2Runtime;

namespace vcs
{
    class IsoImage;

    // VCS_SELFTEST=1: checks recompiled helper functions against native results.
    bool runSelfTest(PS2Runtime &runtime);

    // VCS_SELFTEST=1, before the runtime starts (main.cpp, once the disc is open): the disc opened again from a file
    // descriptor (as Android's file picker gives it, docs/ANDROID.md "Disc picker") reads what the path gave - its
    // kind, size and 512 sectors spread over it. Its failures count in runSelfTest's total.
    void checkDiscByFd(const IsoImage &byPath, const std::filesystem::path &path);

    // VCS_DISC_CHECK=1 (tools/tests/test_disc_backends.py, any disc, generated ones too): the disc opened again from a
    // file descriptor whose offset is not 0 (a provider's fd need not be at the start), every sector against the
    // path's. True when equal; one "[disc] check: fd ..." line either way.
    bool compareDiscByFd(const IsoImage &byPath, const std::filesystem::path &path);
}
