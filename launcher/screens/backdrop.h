// Home's scene behind everything (backdrop.cpp): the PC launcher's and the phone launcher's (docs/LAUNCHER.md). Uses only
// ui/ and render/ - no model - so the phone build (liblauncher.so) has it too.
#pragma once

#include "core/math.h"

namespace screens
{
    // hero: 0..1, the scene of Home; alive: it moves (a frame asked for at 30 fps); clockOffset: seconds added to the
    // scene's clock (--clock: a still of a given moment)
    void drawBackdrop(core::Rect r, float hero, bool alive = false, double clockOffset = 0);
}
