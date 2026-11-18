// The game's activity: SDL's, with our library and what a game on a phone needs (docs/ANDROID.md).
package com.gothamor.vcsrecomp;

import android.content.Context;
import android.content.Intent;
import android.content.pm.ApplicationInfo;
import android.os.Bundle;
import android.system.ErrnoException;
import android.system.Os;
import android.util.Log;
import android.view.SurfaceHolder;
import android.view.WindowManager;

import org.libsdl.app.SDLActivity;
import org.libsdl.app.SDLSurface;

public class VCSActivity extends SDLActivity {

    // SDL3 is linked statically into libmain.so (src/platform/CMakeLists.txt): there is no libSDL3.so to load
    @Override
    protected String[] getLibraries() {
        return new String[] { "main" };
    }

    // ---- the window's surface (docs/ANDROID.md "Speed and memory") --------------------------------------------------
    // Android destroys the surface in the background, and the renderer's Vulkan swapchain must let go of it before
    // surfaceDestroyed returns: SDL waits so for an EGL surface only. A swapchain that outlived it kept the window
    // busy (a Mali driver: VK_ERROR_NATIVE_WINDOW_IN_USE_KHR after the return, once a lost device).
    @Override
    protected SDLSurface createSDLSurface(Context context) {
        return new VCSSurface(context);
    }

    static class VCSSurface extends SDLSurface {
        VCSSurface(Context context) {
            super(context);
        }

        @Override
        public void surfaceDestroyed(SurfaceHolder holder) {
            try {
                nativeSurfaceGoing(); // until the renderer released it (at most 1 s)
            } catch (UnsatisfiedLinkError e) {
                // a library without it (android/hello)
            }
            super.surfaceDestroyed(holder);
        }

        @Override
        public void surfaceChanged(SurfaceHolder holder, int format, int width, int height) {
            super.surfaceChanged(holder, format, width, height); // SDL takes the new window here
            try {
                nativeSurfaceBack();
            } catch (UnsatisfiedLinkError e) {
                // a library without it (android/hello)
            }
        }
    }

    // src/platform/platform_sdl3.cpp (the end)
    static native void nativeSurfaceGoing();
    static native void nativeSurfaceBack();

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        // Debug builds: intent extras "env.NAME" become environment variables of the game, before SDL_main runs
        // (tools/android.py start_args; the test tools' VCS_* / PS2X_* switches). Never in a release, and only the
        // game's own names: the activity is exported, so any app could send extras.
        boolean debuggable = (getApplicationInfo().flags & ApplicationInfo.FLAG_DEBUGGABLE) != 0;
        Bundle extras = getIntent() != null ? getIntent().getExtras() : null;
        if (debuggable && extras != null) {
            for (String key : extras.keySet()) {
                if (!key.startsWith("env.VCS_") && !key.startsWith("env.PS2X_") && !key.startsWith("env.SDL_")) {
                    continue;
                }
                try {
                    Os.setenv(key.substring(4), String.valueOf(extras.get(key)), true);
                } catch (ErrnoException e) {
                    Log.w("VCS", "setenv " + key + ": " + e);
                }
            }
        }
        super.onCreate(savedInstanceState);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
    }

    // ---- the disc (docs/ANDROID.md "Disc picker"; DiscPicker.java, shared with the launcher) ------------------------
    private final DiscPicker mPicker = new DiscPicker(this);

    // Called by the game's thread (src/platform/android_host.cpp), which waits here while the dialogs are shown: an
    // fd the caller owns, or -1 when the player cancels. The disc the launcher chose (or the game before) first.
    public int pickDisc() {
        return mPicker.pickDisc(true);
    }

    // The picked file's name, for the log and messages.
    public String discName() {
        return mPicker.discName();
    }

    // The game checked the picked disc (src/main.cpp checkGameDisc): keep the choice for the next starts.
    public void confirmDisc() {
        mPicker.confirmDisc();
    }

    // The game found no Vice City Stories disc in the chosen or saved file: it is let go. True when the disc saved
    // before the launcher's pick is back for the next try.
    public boolean rejectDisc() {
        return mPicker.rejectDisc();
    }

    // The activity going while the game's thread waits on a dialog or picker: the wait ends as a cancel, so pickDisc
    // returns -1 and the game exits.
    @Override
    protected void onDestroy() {
        mPicker.onDestroy();
        super.onDestroy();
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        if (mPicker.onActivityResult(requestCode, resultCode, data)) {
            return;
        }
        super.onActivityResult(requestCode, resultCode, data);
    }
}
