// The movies' MPEG-2 video decoder on Android (game/vcs_movie.cpp; docs/ANDROID.md "Speed and memory"): libmpeg2,
// Ittiam's, the one AOSP ships (Apache-2.0, external/libmpeg2) - built into the game because phones need not have an
// MPEG-2 decoder of their own (Samsung's leave it out; the PC and the Mac use FFmpeg). Its own library
// (src/mpeg2/CMakeLists.txt): libmpeg2's headers reach this wrapper only.
#pragma once

#include <cstddef>
#include <cstdint>
#include <memory>

namespace vcs::mpeg2
{
    // A decoded picture in display order: 4:2:0 planes owned by the decoder, valid until its next call.
    struct Picture
    {
        const uint8_t *y = nullptr, *u = nullptr, *v = nullptr;
        uint32_t yStride = 0, uvStride = 0, width = 0, height = 0;
    };

    class Decoder
    {
    public:
        // Null if libmpeg2 could not be set up (logged).
        static std::unique_ptr<Decoder> create();
        virtual ~Decoder() = default;
        // One decode call on the stream at `data`: the bytes it used (0: nothing more it can use there), and a picture if
        // one came out (`got`).
        virtual size_t decode(const uint8_t *data, size_t bytes, Picture &out, bool &got) = 0;
        // After the stream's end: the pictures still held back, one per call; false when there are none left.
        virtual bool drain(Picture &out) = 0;
    };
}
