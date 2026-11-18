// The saved disc choice (the "vcs" preferences; DiscPicker's): the disc the game starts with, the folder the player
// chose, and - while a pick of the launcher's is not checked yet - the disc from before. The launcher cannot check a disc
// (CHD is the game's); the game checks it when it starts: confirm keeps it, reject goes back to the disc from before.
//
// Read permissions: a single file picked with Android's file picker has one of its own; a disc from the folder's list is
// a document inside the folder's tree, read through the folder's permission. A permission is given back only when no
// saved disc and no saved folder needs it any more (holds), so the disc from before stays readable until the game
// accepted the new one - also after the player chose another folder. Plain Java, so the PC's JDK tests it
// (tools/tests/test_disc_choice.py).
package com.gothamor.vcsrecomp;

import java.util.ArrayList;
import java.util.List;

final class DiscChoice {
    static final String KEY = "disc", KEY_BEFORE = "disc-before", KEY_FOLDER = "folder";

    interface Store {
        String get(String key);

        void set(String key, String value); // null removes it

        void dropPermission(String uri); // the app no longer reads it (Android keeps a limited number of permissions)
    }

    private final Store mStore;

    DiscChoice(Store store) {
        mStore = store;
    }

    String saved() {
        return mStore.get(KEY);
    }

    String folder() {
        return mStore.get(KEY_FOLDER);
    }

    // The folder's tree of a document picked from its list ("content://<provider>/tree/<id>/document/<id>"), null for a
    // file picked on its own.
    static String folderOf(String uri) {
        int document = uri.indexOf("/document/");
        return document > 0 && uri.lastIndexOf("/tree/", document) >= 0 ? uri.substring(0, document) : null;
    }

    // The choice still reads `uri`: a saved disc, the saved folder, or the folder a saved disc is in.
    boolean holds(String uri) {
        for (String key : new String[] { KEY, KEY_BEFORE, KEY_FOLDER }) {
            String v = mStore.get(key);
            if (v != null && (v.equals(uri) || (!key.equals(KEY_FOLDER) && uri.equals(folderOf(v))))) {
                return true;
            }
        }
        return false;
    }

    // The folder the player chose with Android's folder picker. The one before is given back unless a saved disc is
    // in it.
    void chooseFolder(String tree) {
        String old = mStore.get(KEY_FOLDER);
        if (tree.equals(old)) {
            return;
        }
        mStore.set(KEY_FOLDER, tree);
        List<String> drop = new ArrayList<>();
        if (old != null) {
            drop.add(old);
        }
        release(drop);
    }

    // The launcher's pick: saved at once, not checked. A disc from before that the game had accepted stays as the
    // fallback; an unchecked one in between is let go.
    void chooseUnchecked(String picked) {
        String old = mStore.get(KEY), before = mStore.get(KEY_BEFORE);
        if (picked.equals(old)) {
            return;
        }
        List<String> drop = new ArrayList<>();
        mStore.set(KEY, picked);
        if (before == null) {
            if (old != null) {
                mStore.set(KEY_BEFORE, old);
            }
        } else {
            if (old != null && !old.equals(before)) {
                drop.add(old);
            }
            if (before.equals(picked)) {
                mStore.set(KEY_BEFORE, null);
            }
        }
        release(drop);
    }

    // The game checked the disc: `picked` is the file it picked itself (null: the saved one). It is kept; the disc
    // from before is no longer needed.
    void confirm(String picked) {
        List<String> drop = new ArrayList<>();
        String kept = mStore.get(KEY);
        if (picked != null && !picked.equals(kept)) {
            mStore.set(KEY, picked);
            if (kept != null) {
                drop.add(kept);
            }
        }
        String before = mStore.get(KEY_BEFORE);
        if (before != null) {
            mStore.set(KEY_BEFORE, null);
            drop.add(before);
        }
        release(drop);
    }

    // The game found no Vice City Stories disc in `picked` (the file it picked itself; null: the saved one). True when
    // a saved disc remains for the next try - the disc from before, back in place of a refused one.
    boolean reject(String picked) {
        List<String> drop = new ArrayList<>();
        String saved = mStore.get(KEY);
        if (picked != null && !picked.equals(saved)) {
            drop.add(picked);
        } else if (saved != null) {
            drop.add(saved);
            mStore.set(KEY, null);
        }
        String before = mStore.get(KEY_BEFORE);
        if (before != null && mStore.get(KEY) == null) {
            mStore.set(KEY, before);
            mStore.set(KEY_BEFORE, null);
        }
        release(drop);
        return mStore.get(KEY) != null;
    }

    // After the choice changed: the permissions of `uris` (and of the folders they were read through) that it no longer
    // holds, given back once each.
    private void release(List<String> uris) {
        List<String> done = new ArrayList<>();
        for (String uri : uris) {
            for (String u : new String[] { uri, folderOf(uri) }) {
                if (u != null && !done.contains(u) && !holds(u)) {
                    done.add(u);
                    mStore.dropPermission(u);
                }
            }
        }
    }
}
