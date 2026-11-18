// The movies' feed loop over a vcs::mpeg2::Decoder (game/vcs_movie.cpp on Android; docs/ANDROID.md "Speed and memory"):
// the stream given to the decoder in windows, the pictures in display order, then the ones it held back. Header-only
// and free of libmpeg2, so VCS_SELFTEST checks it with fake decoders on every platform (checkMpeg2Feed) and with
// libmpeg2 itself on Android (checkMpeg2Decoder).
#pragma once

#include "mpeg2/mpeg2_decoder.h"

#include <algorithm>
#include <cstddef>
#include <cstdint>

namespace vcs::mpeg2
{
    struct Feed
    {
        // A window, not the whole rest: libmpeg2 copies what it is given into a buffer of its own at each call
        // (up to 2 MB, ~60 MB/s of copying at 30 pictures a second). A picture of the game's movies is tens of
        // KB. The window always reaches the end of the next whole picture (pictureSpan), up to kMaxWindow: libmpeg2 takes
        // a picture cut by the window's end and loses it (VCS_SELFTEST: 16-byte windows, no
        // picture out of six), it does not wait for the rest.
        static constexpr size_t kWindow = size_t(256) << 10;
        static constexpr size_t kMaxWindow = size_t(2) << 20;
        // Calls in a row that take nothing and give nothing before the stream ends early.
        static constexpr uint32_t kStuckLimit = 64;

        size_t offset = 0;
        size_t baseWindow = kWindow; // the smallest window (tests set a small one)
        uint32_t stuck = 0;
        bool endedEarly = false;     // the decoder kept taking nothing: the rest of the stream was skipped
    };

    // The bytes from `p` to the end of the first whole picture in p[0, n): to the start code that follows its data - the
    // next picture (00 00 01 00), a GOP (B8), a sequence header (B3) or the sequence's end (B7) - else n.
    inline size_t pictureSpan(const uint8_t *p, size_t n)
    {
        bool inPicture = false;
        for (size_t i = 0; i + 3 < n; ++i)
        {
            if (p[i] != 0 || p[i + 1] != 0 || p[i + 2] != 1)
                continue;
            const uint8_t code = p[i + 3];
            if (inPicture && (code == 0x00 || code == 0xB3 || code == 0xB7 || code == 0xB8))
                return i;
            if (code == 0x00)
                inPicture = true;
            i += 3;
        }
        return n;
    }

    // The next picture of the elementary stream es[0, size) into `out`; false at the end (all pictures given, the held-back
    // ones too).
    inline bool nextPicture(Decoder &decoder, const uint8_t *es, size_t size, Feed &f, Picture &out)
    {
        for (;;)
        {
            if (f.offset >= size)
                return decoder.drain(out);
            const size_t rest = size - f.offset;
            const size_t scan = std::min(rest, Feed::kMaxWindow);
            const size_t window = std::min(rest, std::max(f.baseWindow, pictureSpan(es + f.offset, scan)));
            bool got = false;
            const size_t used = std::min(decoder.decode(es + f.offset, window, out, got), window);
            f.offset += used;
            if (used || got)
            {
                // a picture given without taking bytes (one the decoder held back) leaves the offset alone
                f.stuck = 0;
                if (got)
                    return true;
                continue;
            }
            // nothing taken: past it by 4 bytes (libmpeg2's own fuzzer does so); a stream it keeps refusing (a size it
            // does not take) ends here instead of being stepped through 4 bytes at a time. A picture larger than kMaxWindow
            // is cut: libmpeg2 takes and loses it (none of the game's movies has one; a decoder that refuses it ends here).
            f.offset += std::min<size_t>(4u, rest);
            if (++f.stuck > Feed::kStuckLimit)
            {
                f.endedEarly = true;
                f.offset = size;
            }
        }
    }
}
