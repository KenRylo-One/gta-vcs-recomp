// The phone launcher (docs/LAUNCHER.md "Android", docs/ANDROID.md "Phone launcher"): the app's entry. A NativeActivity
// of liblauncher.so - the PC launcher's own code (launcher/phone/) - in a process of its own (":launcher"), as the game
// ends with std::_Exit. Its native side asks this class for what only Java can do: the disc (DiscPicker, shared with
// the game), Android's "save as" / "open" pickers for the card's backups and the report, and starting the game.
//
// Calls from native code come on the launcher's own thread (android_main); a long action runs on a thread of its own,
// and its answer waits in mFinished until the native side asks (finished()).
package com.gothamor.vcsrecomp;

import android.app.ActivityManager;
import android.app.AlertDialog;
import android.app.NativeActivity;
import android.content.DialogInterface;
import android.content.pm.ApplicationInfo;
import android.content.Intent;
import android.content.pm.PackageInfo;
import android.graphics.Insets;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.ParcelFileDescriptor;
import android.util.Log;
import android.view.View;
import android.view.WindowInsets;
import android.view.WindowInsetsController;
import android.view.WindowManager;

import java.io.File;
import java.io.FileInputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.nio.charset.StandardCharsets;
import java.text.SimpleDateFormat;
import java.util.Date;
import java.util.List;
import java.util.Locale;
import java.util.zip.ZipEntry;
import java.util.zip.ZipOutputStream;

public class LauncherActivity extends NativeActivity {
    static {
        // loaded here first, so the JNI functions below are found in it (NativeActivity opens it again: the same one)
        System.loadLibrary("launcher");
    }

    private DiscPicker mPicker;
    private volatile String mFinished;   // "0\n<message>" or "1\n<message>" (an error), taken by finished()
    private volatile boolean mBusy;

    // launcher/phone/phone_android.cpp
    static native void nativeInsets(int left, int top, int right, int bottom);
    static native String nativeGraphics(); // the launcher's GPU and graphics API ("" before its first renderer)

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        mPicker = new DiscPicker(this);
        super.onCreate(savedInstanceState);
        // the whole screen, around the camera's cutout; the system bars come back with a swipe
        getWindow().getAttributes().layoutInDisplayCutoutMode = WindowManager.LayoutParams.LAYOUT_IN_DISPLAY_CUTOUT_MODE_ALWAYS;
        getWindow().setDecorFitsSystemWindows(false);
        WindowInsetsController c = getWindow().getInsetsController();
        if (c != null) {
            c.hide(WindowInsets.Type.systemBars());
            c.setSystemBarsBehavior(WindowInsetsController.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE);
        }
        getWindow().getDecorView().setOnApplyWindowInsetsListener(new View.OnApplyWindowInsetsListener() {
            @Override
            public WindowInsets onApplyWindowInsets(View v, WindowInsets insets) {
                Insets i = insets.getInsetsIgnoringVisibility(WindowInsets.Type.displayCutout());
                nativeInsets(i.left, i.top, i.right, i.bottom);
                return insets;
            }
        });
    }

    @Override
    protected void onDestroy() {
        mPicker.onDestroy();
        super.onDestroy();
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        if (!mPicker.onActivityResult(requestCode, resultCode, data)) {
            super.onActivityResult(requestCode, resultCode, data);
        }
    }

    // ---- for the native side (phone_android.cpp) -------------------------------------------------------------------

    // What the screens show, one item a line: the version, the disc's name and size, the device, then the card's
    // file paths (the native side counts the saves: phone::countSaves).
    public String state() {
        StringBuilder s = new StringBuilder();
        String version = "";
        try {
            PackageInfo p = getPackageManager().getPackageInfo(getPackageName(), 0);
            version = p.versionName;
        } catch (Exception e) {
            // none
        }
        String[] disc = mPicker.savedDisc();
        s.append(version).append('\n').append(disc[0]).append('\n').append(disc[1]).append('\n');
        s.append(Build.MANUFACTURER).append(' ').append(Build.MODEL).append(", Android ").append(Build.VERSION.RELEASE).append('\n');
        for (String path : CardBackup.filePaths(CardBackup.cardEntries(getFilesDir()))) {
            s.append(path).append('\n');
        }
        return s.toString();
    }

    // A longer action: "disc", "backup", "restore", "report", "play". Its answer comes through finished().
    public void start(final String action) {
        if (mBusy) {
            return;
        }
        mBusy = true;
        new Thread(new Runnable() {
            @Override
            public void run() {
                String answer;
                try {
                    answer = perform(action);
                } catch (Throwable t) {
                    answer = "1\n" + plain(t.getMessage() != null ? t.getMessage() : t.getClass().getSimpleName());
                    Log.e("VCS", "[launcher] " + action + ": " + t.getClass().getSimpleName());
                }
                Log.i("VCS", "[launcher] " + action + " -> " + plain(answer.replace('\n', ' ')));
                mBusy = false; // before the answer: the native side may start the next action as soon as it has it
                mFinished = answer;
            }
        }, "launcher-" + action).start();
    }

    // A message without the documents' addresses (content://..., primary:Folder/...): the log goes into reports, and a
    // folder's name can be personal.
    static String plain(String text) {
        return text.replaceAll("content://\\S+", "<document>").replaceAll("primary:\\S+", "<document>");
    }

    // The launcher cannot draw on this phone (phone_android.cpp): the game is still one tap away.
    public void noRenderer(final String error) {
        runOnUiThread(new Runnable() {
            @Override
            public void run() {
                if (isFinishing() || isDestroyed()) {
                    return;
                }
                new AlertDialog.Builder(LauncherActivity.this).setTitle("The launcher cannot draw on this phone")
                        .setMessage(error + "\n\nThe game itself may still run.")
                        .setPositiveButton("Play", new DialogInterface.OnClickListener() {
                            @Override
                            public void onClick(DialogInterface dialog, int which) {
                                startActivity(gameIntent());
                            }
                        })
                        .setNegativeButton("Close", new DialogInterface.OnClickListener() {
                            @Override
                            public void onClick(DialogInterface dialog, int which) {
                                finish();
                            }
                        })
                        .setCancelable(false).show();
            }
        });
    }

    // The game's start. Debug builds pass the launcher's own "env.VCS_*" / "env.PS2X_*" extras on (tools/android.py
    // launcher-check: VCS_EXIT_AT_FRAME, so the game quits by itself and the return is checked); VCSActivity takes them
    // in debug builds only, too.
    private Intent gameIntent() {
        Intent intent = new Intent(this, VCSActivity.class);
        boolean debuggable = (getApplicationInfo().flags & ApplicationInfo.FLAG_DEBUGGABLE) != 0;
        Bundle extras = getIntent() != null ? getIntent().getExtras() : null;
        if (debuggable && extras != null) {
            for (String key : extras.keySet()) {
                if (key.startsWith("env.VCS_") || key.startsWith("env.PS2X_")) {
                    intent.putExtra(key, String.valueOf(extras.get(key)));
                }
            }
        }
        return intent;
    }

    // The last action's answer, once; null while it runs or when none ran.
    public String finished() {
        String f = mFinished;
        mFinished = null;
        return f;
    }

    // ---- the actions (on their own thread: the pickers wait for the player) ----------------------------------------

    private String perform(String action) throws Exception {
        switch (action) {
        case "disc": {
            if (gameRunning()) { // it may be checking the saved disc: its confirm would keep this unchecked pick
                return "1\nQuit the game first: it is using the disc";
            }
            int fd = mPicker.pickDisc(false);
            if (fd < 0) {
                return "0\n"; // backed out: nothing to say
            }
            ParcelFileDescriptor.adoptFd(fd).close(); // the game opens it again when it starts, and checks it then
            mPicker.chooseDisc();
            return "0\nYour disc: " + mPicker.discName();
        }
        case "play": {
            startActivity(gameIntent());
            return "0\n";
        }
        case "backup": {
            if (gameRunning()) { // it may be writing the card: a backup could catch half a save
                return "1\nQuit the game first: it keeps the memory card open";
            }
            if (CardBackup.cardEntries(getFilesDir()).isEmpty()) {
                return "1\nNo memory card yet: the game has not saved";
            }
            Intent intent = new Intent(Intent.ACTION_CREATE_DOCUMENT);
            intent.addCategory(Intent.CATEGORY_OPENABLE);
            intent.setType("application/zip");
            intent.putExtra(Intent.EXTRA_TITLE, "vcs-saves-" + stamp() + ".zip");
            Uri uri = mPicker.startForResult(intent, DiscPicker.REQUEST_OTHER);
            if (uri == null) {
                return "0\n";
            }
            try (OutputStream out = getContentResolver().openOutputStream(uri, "wt")) {
                CardBackup.Result r = CardBackup.backup(getFilesDir(), out);
                return (r.ok ? "0\n" : "1\n") + r.message;
            }
        }
        case "restore": {
            if (gameRunning()) {
                return "1\nQuit the game first: it keeps the memory card open";
            }
            Intent intent = new Intent(Intent.ACTION_OPEN_DOCUMENT);
            intent.addCategory(Intent.CATEGORY_OPENABLE);
            intent.setType("*/*");
            intent.putExtra(Intent.EXTRA_MIME_TYPES, new String[] { "application/zip", "application/x-zip-compressed",
                                                                   "application/octet-stream" });
            Uri uri = mPicker.startForResult(intent, DiscPicker.REQUEST_OTHER);
            if (uri == null) {
                return "0\n";
            }
            CardBackup.Backup b;
            try (InputStream in = getContentResolver().openInputStream(uri)) {
                b = CardBackup.read(in);
            }
            int saves = CardBackup.countSaves(CardBackup.filePaths(b.entries));
            int answer = mPicker.askButtons("Replace the memory card?",
                    "The backup holds " + saves + (saves == 1 ? " save" : " saves") + ". The card as it is now is kept in "
                    + "the app's own backups first.", "Replace", null, "Cancel");
            if (answer != android.content.DialogInterface.BUTTON_POSITIVE) {
                return "0\n";
            }
            if (gameRunning()) {
                return "1\nQuit the game first: it keeps the memory card open";
            }
            CardBackup.Result r = CardBackup.restore(getFilesDir(), b, new File(getFilesDir(), "backups"));
            return (r.ok ? "0\n" : "1\n") + r.message;
        }
        case "report": {
            Intent intent = new Intent(Intent.ACTION_CREATE_DOCUMENT);
            intent.addCategory(Intent.CATEGORY_OPENABLE);
            intent.setType("application/zip");
            intent.putExtra(Intent.EXTRA_TITLE, "vcs-report-" + stamp() + ".zip");
            Uri uri = mPicker.startForResult(intent, DiscPicker.REQUEST_OTHER);
            if (uri == null) {
                return "0\n";
            }
            try (OutputStream out = getContentResolver().openOutputStream(uri, "wt")) {
                writeReport(out);
            }
            return "0\nReport saved";
        }
        default:
            return "1\nUnknown action " + action;
        }
    }

    private static String stamp() {
        return new SimpleDateFormat("yyyyMMdd-HHmmss", Locale.US).format(new Date());
    }

    // The game's process (the app's main one; the launcher is ":launcher") is alive.
    private boolean gameRunning() {
        ActivityManager am = (ActivityManager) getSystemService(ACTIVITY_SERVICE);
        List<ActivityManager.RunningAppProcessInfo> processes = am != null ? am.getRunningAppProcesses() : null;
        if (processes != null) {
            for (ActivityManager.RunningAppProcessInfo p : processes) {
                if (getPackageName().equals(p.processName)) {
                    return true;
                }
            }
        }
        return false;
    }

    // The report (tools/report.py's on the PC): the app's log (logcat -d: this app's lines only, the game's process
    // included - the same user id), vcs.ini, and the device - model, SoC, GPU, Android. No saves, no disc, no names.
    private void writeReport(OutputStream out) throws Exception {
        try (ZipOutputStream z = new ZipOutputStream(out)) {
            z.putNextEntry(new ZipEntry("device.txt"));
            StringBuilder d = new StringBuilder();
            d.append("model: ").append(Build.MANUFACTURER).append(' ').append(Build.MODEL).append('\n');
            d.append("android: ").append(Build.VERSION.RELEASE).append(" (API ").append(Build.VERSION.SDK_INT).append(")\n");
            if (Build.VERSION.SDK_INT >= 31) {
                d.append("soc: ").append(Build.SOC_MANUFACTURER).append(' ').append(Build.SOC_MODEL).append('\n');
            }
            String gpu = nativeGraphics();
            d.append("gpu: ").append(gpu.isEmpty() ? "unknown (the launcher could not draw)" : gpu).append('\n');
            d.append("abi: ").append(Build.SUPPORTED_ABIS.length > 0 ? Build.SUPPORTED_ABIS[0] : "").append('\n');
            try {
                d.append("version: ").append(getPackageManager().getPackageInfo(getPackageName(), 0).versionName).append('\n');
            } catch (Exception e) {
                // none
            }
            z.write(d.toString().getBytes(StandardCharsets.UTF_8));
            z.closeEntry();
            File ini = new File(getFilesDir(), "vcs.ini");
            if (ini.isFile()) {
                z.putNextEntry(new ZipEntry("vcs.ini"));
                copy(new FileInputStream(ini), z);
                z.closeEntry();
            }
            z.putNextEntry(new ZipEntry("logcat.txt"));
            Process p = new ProcessBuilder("logcat", "-d", "-v", "threadtime").redirectErrorStream(true).start();
            copy(p.getInputStream(), z);
            p.waitFor();
            z.closeEntry();
        }
    }

    private static void copy(InputStream in, OutputStream out) throws Exception {
        try (InputStream i = in) {
            byte[] buffer = new byte[65536];
            for (int n; (n = i.read(buffer)) > 0;) {
                out.write(buffer, 0, n);
            }
        }
    }
}
