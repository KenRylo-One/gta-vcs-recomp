// [gta-recomp] Host audio output for the emulated SPU2 (48 kHz stereo). PS2X_AUDIO=0 disables it.
#pragma once

#include <cstdint>

void ps2AudioInit();     // after platform::init (main thread)
void ps2AudioPush(const int16_t *stereo, uint32_t frames); // any thread
void ps2AudioShutdown(); // before platform::shutdown
float ps2AudioQueuedMs();          // audio waiting to be played (perf overlay)

// [gta-recomp] Catching up after an output stall (the device played less for a moment - Android, a hitch): the ±0.5 %
// resampling needs ~30 s to take 150 ms back, the sound late meanwhile. When the buffer stays over its target by more
// than 100 ms for 0.5 s, the excess is skipped once (one short jump instead of a long lag). A pure rule, so the
// self-test checks it: called once per audio callback with the fill and target in frames (48 kHz) and the callback's
// length; returns the frames to skip now.
struct Ps2AudioCatchUp
{
    uint32_t overFrames = 0; // how long the buffer has been over target + 100 ms, in played frames
};
uint32_t ps2AudioCatchUpSkip(Ps2AudioCatchUp &state, uint32_t queued, uint32_t target, uint32_t frames);

// [gta-recomp] The app in the background (Android): SDL pauses the output at the pump that sets appInBackground, while
// the game thread runs on to its next frame (up to ~1 s on a slow phone - it waits there on a render pipeline stopped with
// the main thread). What the queue holds then is 10+ s stale at the return, and what is made meanwhile is never heard
// in time: at each new stay (platform::appBackgroundCount changed) the queue is cleared once and starts unprimed, and
// while away (appInBackground) new sound is discarded - counted as "discarded away", not as dropped (docs/ANDROID.md
// "Speed and memory"). A pure rule, checked by VCS_SELFTEST; called under the queue's lock by both the push and the callback.
struct Ps2AudioAway
{
    uint32_t seenBackgrounds = 0;
};
struct Ps2AudioAwayStep
{
    bool clear = false;   // clear the queue now (a new stay in the background)
    bool discard = false; // drop what is being pushed (still away)
};
Ps2AudioAwayStep ps2AudioAway(Ps2AudioAway &state, uint32_t backgrounds, bool away);
uint64_t ps2AudioUnderrunCount();  // underruns since start

// [gta-recomp] The player's audio settings (any thread, applied from the next audio callback): gains 0..1 for the
// whole output and for movie sound, the output mode (0 stereo, 1 mono, 2 left and right swapped), and a mute that
// keeps everything running (the window in the background).
void ps2AudioSetVolume(float master, float movies);
void ps2AudioSetOutputMode(int mode);
void ps2AudioSetMuted(bool muted);

// [gta-recomp] Movie sound (a game's movies played natively): 48 kHz stereo frames mixed into the output 1:1, on top of
// the SPU2. ps2AudioMovieActive: false when there is no audio output (muted / hidden runs) - the player keeps time
// itself then. Push returns the frames taken (the ring holds 1 s); Played counts the frames mixed since the last
// Reset, which also drops what is queued.
bool ps2AudioMovieActive();
uint32_t ps2AudioMoviePush(const int16_t *stereo, uint32_t frames);
uint64_t ps2AudioMoviePlayed();
uint32_t ps2AudioMovieQueued();
void ps2AudioMovieReset();
