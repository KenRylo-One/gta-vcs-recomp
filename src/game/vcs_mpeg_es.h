// The MPEG-2 video of the game's movies (game/vcs_movie.cpp) for the Android decoder (libmpeg2, src/mpeg2;
// docs/ANDROID.md "Speed and memory"): the sequence header's size and rate, and 4:2:0 YUV to RGBA (BT.601, limited
// range, 16-bit fixed point - swscale's coefficients; not checked bit for bit against swscale). Pure: VCS_SELFTEST.
#pragma once

#include <algorithm>
#include <cstddef>
#include <cstdint>
#include <vector>

namespace vcs::mpeg
{
    // A start code 00 00 01 xx at `i`.
    inline bool startCodeAt(const uint8_t *p, size_t n, size_t i) { return i + 4 <= n && p[i] == 0 && p[i + 1] == 0 && p[i + 2] == 1; }

    struct Sequence
    {
        uint32_t width = 0, height = 0;
        double frameRate = 0.0; // 0: unknown code
    };

    // The first sequence header (00 00 01 B3: 12 bits width, 12 bits height, 4 bits aspect, 4 bits frame rate code).
    inline bool readSequence(const uint8_t *p, size_t n, Sequence &out)
    {
        static const double kRates[] = {0.0, 24000.0 / 1001.0, 24.0, 25.0, 30000.0 / 1001.0, 30.0, 50.0, 60000.0 / 1001.0, 60.0};
        for (size_t i = 0; i + 8 <= n; ++i)
            if (startCodeAt(p, n, i) && p[i + 3] == 0xB3)
            {
                out.width = (uint32_t(p[i + 4]) << 4) | (p[i + 5] >> 4);
                out.height = (uint32_t(p[i + 5] & 0x0F) << 8) | p[i + 6];
                const uint32_t code = p[i + 7] & 0x0F;
                out.frameRate = code < 9 ? kRates[code] : 0.0;
                return out.width && out.height;
            }
        return false;
    }

    // One pixel from limited-range BT.601 YUV, in 16-bit fixed point.
    inline void yuvToRgba(int y, int u, int v, uint8_t *rgba)
    {
        const int c = (y - 16) * 76309;                 // 1.164 * 65536
        const int d = u - 128, e = v - 128;
        const int r = (c + 104597 * e + 32768) >> 16;   // 1.596
        const int g = (c - 25675 * d - 53279 * e + 32768) >> 16; // 0.392, 0.813
        const int b = (c + 132201 * d + 32768) >> 16;   // 2.017
        rgba[0] = static_cast<uint8_t>(std::clamp(r, 0, 255));
        rgba[1] = static_cast<uint8_t>(std::clamp(g, 0, 255));
        rgba[2] = static_cast<uint8_t>(std::clamp(b, 0, 255));
        rgba[3] = 255;
    }

    // A 4:2:0 picture to RGBA (rows top-down, width * 4 bytes each). Planar (I420: U and V planes) or semi-planar (NV12:
    // one UV plane, `uvInterleaved`); `uvStride` the chroma rows' bytes, `uStep` 1 (planar) or 2 (NV12).
    inline void i420ToRgba(const uint8_t *y, size_t yStride, const uint8_t *u, const uint8_t *v, size_t uvStride, size_t uvStep,
                           uint32_t width, uint32_t height, uint8_t *rgba)
    {
        for (uint32_t row = 0; row < height; ++row)
        {
            const uint8_t *yr = y + row * yStride;
            const uint8_t *ur = u + (row / 2) * uvStride;
            const uint8_t *vr = v + (row / 2) * uvStride;
            uint8_t *out = rgba + size_t(row) * width * 4u;
            for (uint32_t x = 0; x < width; ++x)
                yuvToRgba(yr[x], ur[(x / 2) * uvStep], vr[(x / 2) * uvStep], out + x * 4u);
        }
    }
}
