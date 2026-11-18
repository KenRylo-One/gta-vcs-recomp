// The disc and the dialogs that choose it, shared by the game (VCSActivity, docs/ANDROID.md "Disc picker") and the
// launcher (LauncherActivity). The two run in different processes: the choice lives in the "vcs" preferences, written
// at once (commit) and read again on every use (MODE_MULTI_PROCESS), so each sees what the other kept.
package com.gothamor.vcsrecomp;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.ContentResolver;
import android.content.Context;
import android.content.DialogInterface;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.UriPermission;
import android.database.Cursor;
import android.net.Uri;
import android.os.ParcelFileDescriptor;
import android.provider.DocumentsContract;
import android.provider.OpenableColumns;
import android.util.Log;

import java.util.ArrayList;
import java.util.Collections;
import java.util.Comparator;
import java.util.List;
import java.util.Locale;
import java.util.concurrent.CountDownLatch;

final class DiscPicker {
    static final int REQUEST_FILE = 0x5643, REQUEST_FOLDER = 0x5644; // "VC", "VD": the system pickers' results
    static final int REQUEST_OTHER = 0x5645;                         // a picker of the caller's own (startForResult)
    private static final String PREFS = "vcs"; // its keys: DiscChoice's

    private final Activity mActivity;
    private volatile CountDownLatch mWait; // the calling thread waits on it while a dialog or picker is shown
    private volatile Uri mResultUri;       // a picker's answer
    private volatile int mRequest;         // the picker waited for
    private volatile int mChoice;          // a dialog's answer
    private volatile String mDiscName = "";
    private volatile Uri mPending;         // the disc picked now, not saved yet
    private volatile boolean mDestroyed;   // the activity is going: every dialog answers "cancel"
    private final DiscChoice mSaved;       // the saved choice, in the preferences

    DiscPicker(Activity activity) {
        mActivity = activity;
        mSaved = new DiscChoice(new DiscChoice.Store() {
            @Override
            public String get(String key) {
                return prefs().getString(key, null);
            }

            @Override
            public void set(String key, String value) {
                SharedPreferences.Editor e = prefs().edit();
                if (value == null) {
                    e.remove(key);
                } else {
                    e.putString(key, value);
                }
                e.commit();
            }

            @Override
            public void dropPermission(String uri) {
                DiscPicker.this.dropPermission(Uri.parse(uri));
            }
        });
    }

    @SuppressWarnings("deprecation")
    private SharedPreferences prefs() {
        return mActivity.getSharedPreferences(PREFS, Context.MODE_MULTI_PROCESS);
    }

    // ---- the disc ------------------------------------------------------------------------------------------------
    // The player chooses the folder with their PS2 discs once (Android's folder picker: no storage permission, any
    // folder or SD card; the app keeps the read permission), then their .iso / .chd from our list of that folder - an
    // emulator's way. The game gets a file descriptor (src/main.cpp, IsoImage::openFd)
    // and checks the disc; only then is the choice kept (confirmDisc). A single file can be picked instead.

    // Waits while the dialogs are shown (never call it on the UI thread): an fd the caller owns, or -1 when the player
    // cancels. useSaved: the disc kept before, when it opens (the game); false: always ask (the launcher's "Choose").
    int pickDisc(boolean useSaved) {
        mPending = null;
        String saved = useSaved ? mSaved.saved() : null;
        while (saved != null) {
            int fd = openDisc(Uri.parse(saved));
            if (fd >= 0) {
                return fd;
            }
            // the SD card may be out for this start only: the choice stays unless the player makes another
            Log.w("VCS", "[disc] the saved disc cannot be opened");
            int b = askButtons("Your disc cannot be opened", mDiscName + " cannot be opened. Is the SD card in?",
                               "Try again", "Choose another", "Cancel");
            if (b == DialogInterface.BUTTON_NEUTRAL) {
                rejectDisc();
                break;
            }
            if (b != DialogInterface.BUTTON_POSITIVE) {
                return -1;
            }
        }
        boolean otherFolder = false; // "Choose another folder..." was tapped: straight to Android's folder picker
        for (int round = 0; round < 20 && !mDestroyed; ++round) {
            Uri folder = savedFolder();
            if (folder == null || otherFolder) {
                if (!otherFolder) {
                    int b = askButtons("Your Vice City Stories disc",
                            "Choose the folder with your PS2 discs, for example Roms/PS2 (Android does not allow the top "
                            + "of the phone's storage or SD card). The app lists the .iso and .chd files in it - pick "
                            + "GTA: Vice City Stories (USA). It asks once and remembers your choice.",
                            "Choose folder", "Pick a file", "Cancel");
                    if (b == DialogInterface.BUTTON_NEUTRAL) {
                        int fd = pickSingleFile();
                        if (fd >= 0) {
                            return fd;
                        }
                        continue; // backed out or not readable: the question again
                    }
                    if (b != DialogInterface.BUTTON_POSITIVE) {
                        return -1;
                    }
                }
                otherFolder = false;
                Intent intent = new Intent(Intent.ACTION_OPEN_DOCUMENT_TREE);
                intent.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION | Intent.FLAG_GRANT_PERSISTABLE_URI_PERMISSION);
                intent.putExtra(Intent.EXTRA_LOCAL_ONLY, true);
                if (folder != null) { // start where the player was
                    intent.putExtra(DocumentsContract.EXTRA_INITIAL_URI,
                            DocumentsContract.buildDocumentUriUsingTree(folder, DocumentsContract.getTreeDocumentId(folder)));
                }
                Uri tree = startForResult(intent, REQUEST_FOLDER);
                if (tree == null) {
                    continue; // cancelled: the old folder's list again, or the question when there is none
                }
                keepPermission(tree);
                mSaved.chooseFolder(tree.toString()); // the old folder stays while a saved disc is read through it
                folder = tree;
            }
            List<Disc> discs = listDiscs(folder);
            List<String> items = new ArrayList<>();
            if (discs != null) {
                for (Disc d : discs) {
                    items.add(d.name + "  (" + String.format(Locale.US, "%.1f GB", d.size / 1e9) + ")");
                }
            }
            int count = items.size();
            items.add("Choose another folder...");
            items.add("Pick a single file instead...");
            String title = discs == null ? "That folder cannot be read (is the SD card in?)"
                         : discs.isEmpty() ? "No .iso or .chd in that folder" : "Choose your Vice City Stories disc";
            int i = askList(title, items.toArray(new String[0]));
            if (i < 0) {
                return -1;
            }
            if (i == count) {
                otherFolder = true;
                continue;
            }
            if (i == count + 1) {
                int fd = pickSingleFile();
                if (fd >= 0) {
                    return fd;
                }
                continue; // backed out or not readable: the list again
            }
            Uri doc = discs.get(i).uri; // read through the folder's kept permission
            int fd = openDisc(doc);
            if (fd < 0) {
                tellCannotOpen();
                continue;
            }
            mPending = doc;
            return fd;
        }
        return -1;
    }

    // The picked file's name, for the log and messages.
    String discName() {
        return mDiscName;
    }

    // The launcher's pick: saved now, checked by the game when it starts (DiscChoice: the disc from before stays until
    // then).
    void chooseDisc() {
        Uri pending = mPending;
        mPending = null;
        if (pending != null) {
            mSaved.chooseUnchecked(pending.toString());
        }
    }

    // The game checked the disc it opened (the picked one, else the saved one): kept for the next starts.
    void confirmDisc() {
        Uri pending = mPending;
        mPending = null;
        mSaved.confirm(pending != null ? pending.toString() : null);
    }

    // The game found no Vice City Stories disc in the picked or saved file: it is let go (the folder stays; the next
    // pickDisc shows its list again). True when a saved disc remains - the one from before the launcher's pick.
    boolean rejectDisc() {
        Uri pending = mPending;
        mPending = null;
        return mSaved.reject(pending != null ? pending.toString() : null);
    }

    // The kept disc's name and size for the launcher ({"", "0"} when none): the provider's answer, else the name from
    // the document id (the SD card may be out).
    String[] savedDisc() {
        String saved = mSaved.saved();
        if (saved == null) {
            return new String[] { "", "0" };
        }
        Uri uri = Uri.parse(saved);
        String id = uri.getLastPathSegment() != null ? uri.getLastPathSegment() : saved;
        String name = id.substring(id.lastIndexOf('/') + 1);
        long size = 0;
        try (Cursor c = mActivity.getContentResolver().query(uri, new String[] { OpenableColumns.DISPLAY_NAME, OpenableColumns.SIZE },
                                                              null, null, null)) {
            if (c != null && c.moveToFirst()) {
                name = c.getString(0);
                size = c.isNull(1) ? 0 : c.getLong(1);
            }
        } catch (Exception e) {
            // gone for now: the name only
        }
        return new String[] { name, Long.toString(size) };
    }

    private void tellCannotOpen() {
        askButtons("The disc cannot be opened", mDiscName + " cannot be read from there. Copy it to the phone's storage "
                   + "or SD card and pick it again.", "OK", null, null);
    }

    private static final class Disc {
        final String name;
        final long size;
        final Uri uri;

        Disc(String name, long size, Uri uri) {
            this.name = name;
            this.size = size;
            this.uri = uri;
        }
    }

    // The .iso / .chd files in the folder and its subfolders (three levels: Roms/PS2/... picked one level too high
    // still works), "Vice City Stories" ones first; null when the folder cannot be read.
    private List<Disc> listDiscs(Uri tree) {
        List<Disc> found = new ArrayList<>();
        List<String> dirs = new ArrayList<>();
        List<Integer> depths = new ArrayList<>();
        dirs.add(DocumentsContract.getTreeDocumentId(tree));
        depths.add(0);
        ContentResolver resolver = mActivity.getContentResolver();
        String[] columns = { DocumentsContract.Document.COLUMN_DOCUMENT_ID, DocumentsContract.Document.COLUMN_DISPLAY_NAME,
                             DocumentsContract.Document.COLUMN_MIME_TYPE, DocumentsContract.Document.COLUMN_SIZE };
        int scanned = 0;
        for (int k = 0; k < dirs.size() && scanned < 5000; ++k) {
            Uri children = DocumentsContract.buildChildDocumentsUriUsingTree(tree, dirs.get(k));
            try (Cursor c = resolver.query(children, columns, null, null, null)) {
                while (c != null && c.moveToNext()) {
                    ++scanned;
                    String id = c.getString(0), name = c.getString(1), mime = c.getString(2);
                    if (DocumentsContract.Document.MIME_TYPE_DIR.equals(mime)) {
                        if (depths.get(k) < 3 && name != null && !name.startsWith(".")) {
                            dirs.add(id);
                            depths.add(depths.get(k) + 1);
                        }
                        continue;
                    }
                    String lower = name != null ? name.toLowerCase(Locale.US) : "";
                    if (lower.endsWith(".iso") || lower.endsWith(".chd")) {
                        found.add(new Disc(name, c.isNull(3) ? 0 : c.getLong(3), DocumentsContract.buildDocumentUriUsingTree(tree, id)));
                    }
                }
            } catch (Exception e) {
                Log.w("VCS", "[disc] cannot list a folder: " + e.getClass().getSimpleName());
                if (k == 0) {
                    return null; // the chosen folder itself: gone, or its SD card out
                }
            }
        }
        Collections.sort(found, new Comparator<Disc>() {
            @Override
            public int compare(Disc a, Disc b) {
                boolean va = a.name.toLowerCase(Locale.US).contains("vice city stories");
                boolean vb = b.name.toLowerCase(Locale.US).contains("vice city stories");
                return va != vb ? (va ? -1 : 1) : a.name.compareToIgnoreCase(b.name);
            }
        });
        return found;
    }

    // The folder chosen before, if its permission is still kept (the player may have revoked it, or the SD card gone).
    // The discs in its list are documents of its tree (buildDocumentUriUsingTree): their addresses start with the
    // folder's, which is how DiscChoice knows that a saved disc is read through it.
    private Uri savedFolder() {
        String saved = mSaved.folder();
        if (saved == null) {
            return null;
        }
        for (UriPermission p : mActivity.getContentResolver().getPersistedUriPermissions()) {
            if (p.isReadPermission() && p.getUri().toString().equals(saved)) {
                return p.getUri();
            }
        }
        prefs().edit().remove(DiscChoice.KEY_FOLDER).commit();
        return null;
    }

    // Android's file picker: an fd (the choice kept once confirmed), or -1 when the player backs out or the file
    // cannot be opened (after a message).
    private int pickSingleFile() {
        Intent intent = new Intent(Intent.ACTION_OPEN_DOCUMENT);
        intent.addCategory(Intent.CATEGORY_OPENABLE);
        intent.setType("*/*"); // .iso / .chd have no MIME type of their own
        intent.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION | Intent.FLAG_GRANT_PERSISTABLE_URI_PERMISSION);
        intent.putExtra(Intent.EXTRA_LOCAL_ONLY, true); // a cloud provider's fd cannot be mapped
        Uri uri = startForResult(intent, REQUEST_FILE);
        if (uri == null) {
            return -1;
        }
        keepPermission(uri);
        int fd = openDisc(uri);
        if (fd < 0) {
            if (!mSaved.holds(uri.toString())) {
                dropPermission(uri); // not a disc the choice still reads (the saved one, or the one from before)
            }
            tellCannotOpen();
            return -1;
        }
        mPending = uri;
        return fd;
    }

    private void keepPermission(Uri uri) {
        try {
            mActivity.getContentResolver().takePersistableUriPermission(uri, Intent.FLAG_GRANT_READ_URI_PERMISSION);
        } catch (SecurityException e) {
            Log.w("VCS", "[disc] the permission cannot be kept (asked again next start): " + e.getClass().getSimpleName());
        }
    }

    // A kept permission given back (Android allows an app a limited number of them).
    private void dropPermission(Uri uri) {
        try {
            mActivity.getContentResolver().releasePersistableUriPermission(uri, Intent.FLAG_GRANT_READ_URI_PERMISSION);
        } catch (SecurityException e) {
            // none was kept for it (a file inside the kept folder): nothing to give back
        }
    }

    private int openDisc(Uri uri) {
        // the file's name for messages: the provider's display name, else the document id's last part (an id is
        // "primary:Roms/PS2/x.chd"; the display name cannot be asked for a file that is gone)
        String id = uri.getLastPathSegment() != null ? uri.getLastPathSegment() : uri.toString();
        mDiscName = id.substring(id.lastIndexOf('/') + 1);
        try (Cursor c = mActivity.getContentResolver().query(uri, new String[] { OpenableColumns.DISPLAY_NAME }, null, null, null)) {
            if (c != null && c.moveToFirst()) {
                mDiscName = c.getString(0);
            }
        } catch (Exception e) {
            // the name is only for the log
        }
        try {
            ParcelFileDescriptor pfd = mActivity.getContentResolver().openFileDescriptor(uri, "r");
            return pfd != null ? pfd.detachFd() : -1;
        } catch (Exception e) {
            Log.w("VCS", "[disc] cannot open " + mDiscName + ": " + e.getClass().getSimpleName()); // no URI: reports
            return -1;
        }
    }

    // ---- dialogs and pickers for a waiting thread (each waits until the player answers) ----------------------------
    // Anonymous classes, not lambdas: javac against android.jar has no LambdaMetafactory (tools/android.py).

    // A message with up to three buttons: DialogInterface.BUTTON_POSITIVE / NEUTRAL / NEGATIVE.
    int askButtons(final String title, final String message, final String positive, final String neutral,
                   final String negative) {
        mWait = new CountDownLatch(1);
        mChoice = DialogInterface.BUTTON_NEGATIVE;
        if (mDestroyed) {
            return mChoice;
        }
        mActivity.runOnUiThread(new Runnable() {
            @Override
            public void run() {
                if (mActivity.isFinishing() || mActivity.isDestroyed()) {
                    mWait.countDown(); // no window to show it in: cancel
                    return;
                }
                DialogInterface.OnClickListener answer = new DialogInterface.OnClickListener() {
                    @Override
                    public void onClick(DialogInterface dialog, int which) {
                        mChoice = which;
                        mWait.countDown();
                    }
                };
                AlertDialog.Builder b = new AlertDialog.Builder(mActivity).setTitle(title).setMessage(message)
                        .setPositiveButton(positive, answer).setCancelable(false);
                if (neutral != null) {
                    b.setNeutralButton(neutral, answer);
                }
                if (negative != null) {
                    b.setNegativeButton(negative, answer);
                }
                b.show();
            }
        });
        await();
        return mChoice;
    }

    // A list: the index tapped, or -1 for Cancel.
    private int askList(final String title, final String[] items) {
        mWait = new CountDownLatch(1);
        mChoice = -1;
        if (mDestroyed) {
            return mChoice;
        }
        mActivity.runOnUiThread(new Runnable() {
            @Override
            public void run() {
                if (mActivity.isFinishing() || mActivity.isDestroyed()) {
                    mWait.countDown();
                    return;
                }
                new AlertDialog.Builder(mActivity).setTitle(title)
                        .setItems(items, new DialogInterface.OnClickListener() {
                            @Override
                            public void onClick(DialogInterface dialog, int which) {
                                mChoice = which;
                                mWait.countDown();
                            }
                        })
                        .setNegativeButton("Cancel", new DialogInterface.OnClickListener() {
                            @Override
                            public void onClick(DialogInterface dialog, int which) {
                                mChoice = -1;
                                mWait.countDown();
                            }
                        })
                        .setCancelable(false).show();
            }
        });
        await();
        return mChoice;
    }

    // A system picker: its chosen URI, or null when the player backs out.
    Uri startForResult(final Intent intent, final int request) {
        mWait = new CountDownLatch(1);
        mResultUri = null;
        mRequest = request;
        if (mDestroyed) {
            return null;
        }
        mActivity.runOnUiThread(new Runnable() {
            @Override
            public void run() {
                if (mActivity.isFinishing() || mActivity.isDestroyed()) {
                    mWait.countDown();
                    return;
                }
                try {
                    mActivity.startActivityForResult(intent, request);
                } catch (Exception e) {
                    Log.e("VCS", "[disc] no picker: " + e);
                    mWait.countDown();
                }
            }
        });
        await();
        return mResultUri;
    }

    private void await() {
        try {
            mWait.await();
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
        }
    }

    // The activity going while a thread waits on a dialog or picker ("Don't keep activities", a finish by the
    // system): the wait ends as a cancel. The activity calls it first thing in onDestroy.
    void onDestroy() {
        mDestroyed = true;
        CountDownLatch wait = mWait;
        if (wait != null) {
            wait.countDown();
        }
    }

    // The activity's onActivityResult: true when it was this picker's answer.
    boolean onActivityResult(int requestCode, int resultCode, Intent data) {
        if (requestCode != REQUEST_FILE && requestCode != REQUEST_FOLDER && requestCode != REQUEST_OTHER) {
            return false;
        }
        if (requestCode == mRequest) {
            mResultUri = resultCode == Activity.RESULT_OK && data != null ? data.getData() : null;
        }
        CountDownLatch wait = mWait;
        if (wait != null) {
            wait.countDown();
        }
        return true;
    }
}
