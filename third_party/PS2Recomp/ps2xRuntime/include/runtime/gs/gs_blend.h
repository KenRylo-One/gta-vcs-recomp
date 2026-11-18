// [gta-recomp] The GS alpha blend (A - B) * C / 128 + D as fixed-function blend state (the HW GS renderer, gs_hw.cpp),
// and its form for a device without dual-source blending (the Vulkan compat profile of older phone GPUs,
// docs/ANDROID.md "Compat profile"). Pure functions: VCS_SELFTEST checks the compat form against the dual-source one on
// a CPU model of the blend, every case (src/debug/selftest.cpp checkCompatBlend).
#pragma once

#include "rhi/rhi.h"

#include <cstdint>

namespace ps2gs
{
    // The shader (render/shaders/gs_draw.hlsl) puts C into the colour where it can (premul: 1 rgb *= C, 2 rgb *= 1 + C)
    // and gives it as a second output otherwise (Src1Alpha blending). C is cf = As / 128 (bc 0), FIX / 128 (bc 2) or 1
    // (bc 1: Ad, taken as 1); the second output holds min(cf, 1).
    struct GsBlend
    {
        bool enable = false;
        rhi::BlendFactor src = rhi::BlendFactor::One;
        rhi::BlendFactor dst = rhi::BlendFactor::Zero;
        rhi::BlendOp op = rhi::BlendOp::Add;
        int premul = 0; // 0: none, 1: rgb *= C, 2: rgb *= 1 + C
    };

    // abe off: no blend. False when the (A, B, D) combination is not expressible (drawn unblended).
    inline bool gsBlend(bool abe, int A, int B, int D, GsBlend &b)
    {
        using F = rhi::BlendFactor;
        using O = rhi::BlendOp;
        b = GsBlend{};
        if (!abe)
            return true;
        O op = O::Add;
        F src = F::One, dst = F::Zero;
        if (A == B)
        {
            // (X - X) * C + D = D
            if (D == 0) { src = F::One; dst = F::Zero; }
            else if (D == 1) { src = F::Zero; dst = F::One; }
            else { src = F::Zero; dst = F::Zero; }
        }
        else if (A == 0 && B == 1)
        {
            if (D == 1) { src = F::Src1Alpha; dst = F::InvSrc1Alpha; }                          // Cs*C + Cd*(1-C)
            else if (D == 0) { b.premul = 2; op = O::Subtract; src = F::One; dst = F::Src1Alpha; } // Cs*(1+C) - Cd*C
            else { src = F::Src1Alpha; dst = F::Src1Alpha; op = O::Subtract; }                 // (Cs - Cd)*C
        }
        else if (A == 0 && B == 2)
        {
            b.premul = 1; // Cs*C + D
            src = F::One;
            dst = (D == 1) ? F::One : F::Zero;
            if (D == 0) { b.premul = 2; src = F::One; dst = F::Zero; }
        }
        else if (A == 1 && B == 0)
        {
            if (D == 0) { src = F::InvSrc1Alpha; dst = F::Src1Alpha; } // Cs*(1-C) + Cd*C
            else return false;
        }
        else if (A == 2 && B == 0)
        {
            b.premul = 1; // D - Cs*C
            if (D == 1) { op = O::ReverseSubtract; src = F::One; dst = F::One; }
            else { src = F::Zero; dst = F::Zero; }
        }
        else if (A == 2 && B == 1)
        {
            if (D == 1) { src = F::Zero; dst = F::InvSrc1Alpha; }                         // Cd*(1-C)
            else if (D == 0) { op = O::ReverseSubtract; src = F::One; dst = F::Src1Alpha; } // Cs - Cd*C
            else return false;
        }
        else if (A == 1 && B == 2)
        {
            if (D == 0) { src = F::One; dst = F::Src1Alpha; }        // Cs + Cd*C
            else if (D == 2) { src = F::Zero; dst = F::Src1Alpha; }  // Cd*C
            else return false;
        }
        else
        {
            return false;
        }
        b.enable = true;
        b.src = src;
        b.dst = dst;
        b.op = op;
        return true;
    }

    constexpr bool usesSrc1(rhi::BlendFactor f)
    {
        return f == rhi::BlendFactor::Src1Alpha || f == rhi::BlendFactor::InvSrc1Alpha;
    }

    // The blend needs the shader's second output.
    constexpr bool needsDualSource(const GsBlend &b) { return b.enable && (usesSrc1(b.src) || usesSrc1(b.dst)); }

    // The blend without the second output (no dual-source blending):
    // - C per draw (FIX, or Ad taken as 1): the blend constant holds min(C, 1) - the same factor, exactly.
    // - C = As: the shader outputs min(C, 1) as its alpha (blendCPremul.z = 1) and SrcAlpha / InvSrcAlpha read it - the
    //   same factor; the alpha written would then be C, so this draw leaves alpha alone and, if the draw writes alpha, a
    //   second draw writes it alone (blend off, the shader's own alpha), on the pixels the first one drew (alphaPass).
    struct CompatBlend
    {
        GsBlend blend;            // Src1 factors replaced
        bool constant = false;    // the blend constant is used
        float constantValue = 0;  // ... and its value (rgb; alpha the same)
        bool alphaIsFactor = false; // the shader's alpha output is min(C, 1) (gs_draw.hlsl blendCPremul.z)
        uint8_t mask = 0xF;       // the colour draw's write mask
        bool alphaPass = false;   // a second draw writes the alpha (mask 0x8, blend off)
    };

    // The alpha draw's depth test (GS ZTST: 1 ALWAYS, 2 GEQUAL, 3 GREATER): the colour draw's, except GREATER after the
    // colour draw wrote the depth - GEQUAL then, so the pixels it drew pass again. Not exact for GREATER with depth writes
    // where a fragment's depth equals the depth already there (left by an earlier draw, or by an earlier triangle of this
    // one): the colour draw failed there, the alpha draw passes and writes the alpha. Exact for every
    // other combination; VCS_SELFTEST's depth model (checkAlphaPassDepth) lists the cases.
    constexpr uint32_t alphaPassZtst(uint32_t ztst, bool depthWrite) { return (depthWrite && ztst == 3u) ? 2u : ztst; }

    // bc: the GS's C (0 As, 1 Ad, 2 FIX); fix: the FIX register; mask: the draw's RGBA write mask.
    inline CompatBlend compatBlend(const GsBlend &b, int bc, uint32_t fix, uint8_t mask)
    {
        using F = rhi::BlendFactor;
        CompatBlend out;
        out.blend = b;
        out.mask = mask;
        if (!needsDualSource(b))
            return out;
        auto replace = [&](F f, F plain, F inverse) {
            return f == F::Src1Alpha ? plain : f == F::InvSrc1Alpha ? inverse : f;
        };
        if (bc != 0)
        {
            const float cf = bc == 2 ? static_cast<float>(fix) / 128.0f : 1.0f;
            out.constant = true;
            out.constantValue = cf < 1.0f ? cf : 1.0f;
            out.blend.src = replace(b.src, F::Constant, F::InvConstant);
            out.blend.dst = replace(b.dst, F::Constant, F::InvConstant);
            return out;
        }
        out.alphaIsFactor = true;
        out.blend.src = replace(b.src, F::SrcAlpha, F::InvSrcAlpha);
        out.blend.dst = replace(b.dst, F::SrcAlpha, F::InvSrcAlpha);
        out.alphaPass = (mask & 0x8u) != 0;
        out.mask = static_cast<uint8_t>(mask & 0x7u);
        return out;
    }

    // Do the post effects (the trails' strips and tint, the bloom's add; the bloom's taps are point-sampled) read their own
    // native buffers through the hardware's bilinear sampler instead of the GS's four loads? The same texel centres and
    // wrap; only the filter weights' precision differs (8 sub-texel bits on Mali and Adreno: at most about one step of
    // 255 per read, before the effects' blend factors; Vulkan itself promises only 4). The four loads are a large
    // share of a small GPU's frame (docs/ANDROID.md "Speed and memory"). Default: on the compat profile (the small
    // GPUs), exact elsewhere; env (PS2X_HW_POST_SAMPLER): "exact" or "hw" overrides, anything else leaves the default.
    inline bool postHwSampling(bool compatShaders, const char *env)
    {
        if (env && env[0] == 'e')
            return false;
        if (env && env[0] == 'h')
            return true;
        return compatShaders;
    }
}
