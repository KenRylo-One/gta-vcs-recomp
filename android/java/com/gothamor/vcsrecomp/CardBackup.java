// The memory card as a backup zip and back (the phone launcher's Saves, docs/LAUNCHER.md "Android"): the same format as
// tools/backup.py - a backup.json manifest (path, dir, ctime, mtime of every entry under mc0 / mc1, in time order),
// then the folders and files - so a backup made on the phone restores on the PC and the other way round.
//
// The game sorts the card by its entries' birth times (MemoryCard.cpp: statx btime, else mtime; game-internals.md 10c).
// Here the order is the modification time (entryTime: Android's Java has no birth time); a restore writes the entries
// in the manifest's order, folders before their files, and each save folder's .ps2x-order file - the order where
// times tie or cannot be set - comes back with it. The "ctime" written here is that modification time.
//
// Plain Java (no Android class): tools/tests/test_card_backup.py runs it on the PC's JDK against backup.py.
package com.gothamor.vcsrecomp;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.nio.charset.StandardCharsets;
import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.Collections;
import java.util.Comparator;
import java.util.Date;
import java.util.HashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.zip.ZipEntry;
import java.util.zip.ZipInputStream;
import java.util.zip.ZipOutputStream;

final class CardBackup {
    static final String[] CARDS = { "mc0", "mc1" };
    static final String MANIFEST = "backup.json";
    private static final long MAX_ENTRY = 64L << 20; // a card file is at most 8 MB: anything larger is not a backup

    static final class Entry {
        final String path;
        final boolean dir;
        final double ctime, mtime;

        Entry(String path, boolean dir, double ctime, double mtime) {
            this.path = path;
            this.dir = dir;
            this.ctime = ctime;
            this.mtime = mtime;
        }
    }

    // A result for the launcher: the saves counted, or why not.
    static final class Result {
        final boolean ok;
        final String message;
        final int saves;

        Result(boolean ok, String message, int saves) {
            this.ok = ok;
            this.message = message;
            this.saves = saves;
        }
    }

    private static double seconds(long millis) {
        return millis / 1000.0;
    }

    // An entry's time for the order: its modification time, on every platform. Android's Java has no birth time (its
    // java.nio answers with the modification time), and a restore cannot set one: so the same rule everywhere, which
    // the PC's JDK test checks as it runs on the phone. A restore puts the modification times back,
    // so a card restored and backed up again keeps its order. The game's own order travels in each save folder's
    // .ps2x-order file (game-internals.md 10c), whatever the times.
    private static double entryTime(File f) {
        return seconds(f.lastModified());
    }

    // Everything on the cards, in the card's order (backup.py card_entries: time, then depth, then path).
    static List<Entry> cardEntries(File root) {
        List<Entry> entries = new ArrayList<>();
        for (String card : CARDS) {
            File base = new File(root, card);
            if (!base.isDirectory()) {
                continue;
            }
            double first = walk(base, card, entries);
            entries.add(new Entry(card, true, Math.min(entryTime(base), first), seconds(base.lastModified())));
        }
        Collections.sort(entries, new Comparator<Entry>() {
            @Override
            public int compare(Entry a, Entry b) {
                if (a.ctime != b.ctime) {
                    return a.ctime < b.ctime ? -1 : 1;
                }
                int da = depth(a.path), db = depth(b.path);
                if (da != db) {
                    return da < db ? -1 : 1;
                }
                return a.path.compareTo(b.path);
            }
        });
        return entries;
    }

    private static int depth(String path) {
        int n = 0;
        for (int i = 0; i < path.length(); ++i) {
            n += path.charAt(i) == '/' ? 1 : 0;
        }
        return n;
    }

    // dir's entries into out; returns the earliest time under it. Android's java.nio has no birth time: it answers with
    // the modification time, and a folder's changes with every file written into it - so a folder takes its earliest
    // child's time when that is earlier, and stays before its files (android.py backup_zip_from_tar does the same).
    private static double walk(File dir, String rel, List<Entry> out) {
        double first = Double.MAX_VALUE;
        File[] children = dir.listFiles();
        if (children == null) {
            return first;
        }
        for (File c : children) {
            String path = rel + "/" + c.getName();
            double t = entryTime(c);
            if (c.isDirectory()) {
                t = Math.min(t, walk(c, path, out));
            }
            out.add(new Entry(path, c.isDirectory(), t, seconds(c.lastModified())));
            first = Math.min(first, t);
        }
        return first;
    }

    // backup.py count_saves: save slot files ("1 In the beginning")
    static int countSaves(List<String> paths) {
        int n = 0;
        for (String p : paths) {
            int slash = p.lastIndexOf('/');
            if (slash < 0 || slash + 2 >= p.length()) {
                continue;
            }
            char first = p.charAt(slash + 1), second = p.charAt(slash + 2);
            if (first >= '0' && first <= '9' && second == ' ') {
                ++n;
            }
        }
        return n;
    }

    static List<String> filePaths(List<Entry> entries) {
        List<String> files = new ArrayList<>();
        for (Entry e : entries) {
            if (!e.dir) {
                files.add(e.path);
            }
        }
        return files;
    }

    // The cards under root into out (a zip). Fails when there is no card yet.
    static Result backup(File root, OutputStream out) throws IOException {
        List<Entry> entries = cardEntries(root);
        if (entries.isEmpty()) {
            return new Result(false, "No memory card yet: the game has not saved", 0);
        }
        try (ZipOutputStream z = new ZipOutputStream(out)) {
            z.putNextEntry(new ZipEntry(MANIFEST));
            z.write(manifest(entries).getBytes(StandardCharsets.UTF_8));
            z.closeEntry();
            byte[] buffer = new byte[65536];
            for (Entry e : entries) {
                if (e.dir) {
                    z.putNextEntry(new ZipEntry(e.path + "/"));
                    z.closeEntry();
                    continue;
                }
                z.putNextEntry(new ZipEntry(e.path));
                try (InputStream in = new FileInputStream(new File(root, e.path))) {
                    for (int n; (n = in.read(buffer)) > 0;) {
                        z.write(buffer, 0, n);
                    }
                }
                z.closeEntry();
            }
        }
        int saves = countSaves(filePaths(entries));
        return new Result(true, "Backed up " + saves + (saves == 1 ? " save" : " saves"), saves);
    }

    // backup.json: {"created", "source", "entries": [{"path", "dir", "ctime", "mtime"}]}
    static String manifest(List<Entry> entries) {
        StringBuilder b = new StringBuilder();
        b.append("{\n \"created\": ").append(System.currentTimeMillis() / 1000).append(",\n \"source\": \"android\",\n \"entries\": [");
        for (int k = 0; k < entries.size(); ++k) {
            Entry e = entries.get(k);
            b.append(k == 0 ? "\n  " : ",\n  ");
            b.append("{\"path\": ").append(MiniJson.quote(e.path)).append(", \"dir\": ").append(e.dir)
             .append(", \"ctime\": ").append(e.ctime).append(", \"mtime\": ").append(e.mtime).append('}');
        }
        return b.append("\n ]\n}\n").toString();
    }

    // A backup's manifest and files, read whole (a card is a few MB) and checked before anything is touched.
    static final class Backup {
        final List<Entry> entries = new ArrayList<>();
        final Map<String, byte[]> files = new HashMap<>();
    }

    static Backup read(InputStream in) throws IOException {
        Backup b = new Backup();
        byte[] manifest = null;
        try (ZipInputStream z = new ZipInputStream(in)) {
            byte[] buffer = new byte[65536];
            for (ZipEntry e; (e = z.getNextEntry()) != null;) {
                if (e.isDirectory()) {
                    continue;
                }
                ByteArrayOutputStream data = new ByteArrayOutputStream();
                long total = 0;
                for (int n; (n = z.read(buffer)) > 0;) {
                    total += n;
                    if (total > MAX_ENTRY) {
                        throw new IOException(e.getName() + " is too large for a memory card file");
                    }
                    data.write(buffer, 0, n);
                }
                if (e.getName().equals(MANIFEST)) {
                    manifest = data.toByteArray();
                } else {
                    b.files.put(e.getName(), data.toByteArray());
                }
            }
        }
        if (manifest == null) {
            throw new IOException("not a memory card backup (no " + MANIFEST + ")");
        }
        try {
            Object root = MiniJson.parse(new String(manifest, StandardCharsets.UTF_8));
            Object list = root instanceof Map ? ((Map<?, ?>) root).get("entries") : null;
            if (!(list instanceof List)) {
                throw new IOException("not a memory card backup (no entries)");
            }
            for (Object item : (List<?>) list) {
                Map<?, ?> o = (Map<?, ?>) item;
                String path = (String) o.get("path");
                if (path == null || !safePath(path)) {
                    continue; // never outside the cards (backup.py: never outside the data folder)
                }
                b.entries.add(new Entry(path, Boolean.TRUE.equals(o.get("dir")), number(o.get("ctime")), number(o.get("mtime"))));
            }
        } catch (IllegalArgumentException | ClassCastException e) {
            throw new IOException("not a memory card backup (" + e.getMessage() + ")");
        }
        return b;
    }

    private static double number(Object v) {
        return v instanceof Double ? (Double) v : 0;
    }

    // a path inside mc0 / mc1, no ".." or absolute part
    static boolean safePath(String path) {
        if (path.isEmpty() || path.startsWith("/") || path.contains("\\") || path.contains(":")) {
            return false;
        }
        String[] parts = path.split("/", -1);
        boolean card = false;
        for (String c : CARDS) {
            card |= parts[0].equals(c);
        }
        if (!card) {
            return false;
        }
        for (String p : parts) {
            if (p.isEmpty() || p.equals("..") || p.equals(".")) {
                return false;
            }
        }
        return true;
    }

    // The cards under root replaced by the backup. The cards as they are go into safety first (a zip in safetyDir); the
    // backup is written into root/restore-tmp, and only when every file is there do the old cards go and the new ones
    // move into place (a rename keeps the files' birth times) - a full disk mid-way leaves the old card as it was.
    static Result restore(File root, Backup b, File safetyDir) throws IOException {
        if (b.entries.isEmpty()) {
            return new Result(false, "The backup holds no memory card", 0);
        }
        List<String> files = new ArrayList<>();
        for (Entry e : b.entries) {
            if (!e.dir) {
                if (!b.files.containsKey(e.path)) {
                    return new Result(false, "The backup is damaged: " + e.path + " is missing", 0);
                }
                files.add(e.path);
            }
        }
        String kept = null;
        if (!cardEntries(root).isEmpty()) {
            if (!safetyDir.isDirectory() && !safetyDir.mkdirs()) {
                return new Result(false, "Cannot keep the current card: no backups folder", 0);
            }
            kept = "before-restore-" + new SimpleDateFormat("yyyyMMdd-HHmmss", Locale.US).format(new Date()) + ".zip";
            try (OutputStream out = new FileOutputStream(new File(safetyDir, kept))) {
                backup(root, out);
            }
        }
        File temp = new File(root, "restore-tmp");
        deleteTree(temp);
        try {
            for (Entry e : b.entries) { // the manifest's order: folders and files come back in the card's order
                File target = new File(temp, e.path);
                if (e.dir) {
                    if (!target.isDirectory() && !target.mkdirs()) {
                        throw new IOException("cannot make " + e.path);
                    }
                    continue;
                }
                File parent = target.getParentFile();
                if (!parent.isDirectory() && !parent.mkdirs()) {
                    throw new IOException("cannot make " + parent.getName());
                }
                try (OutputStream out = new FileOutputStream(target)) {
                    out.write(b.files.get(e.path));
                }
            }
            for (int k = b.entries.size() - 1; k >= 0; --k) { // times last, deepest first
                Entry e = b.entries.get(k);
                File target = new File(temp, e.path);
                if (target.exists() && e.mtime > 0) {
                    target.setLastModified((long) (e.mtime * 1000));
                }
            }
            for (String card : CARDS) { // every card the backup has: an empty one too
                File made = new File(temp, card);
                if (!made.isDirectory() && !made.mkdirs()) {
                    throw new IOException("cannot make " + card);
                }
            }
        } catch (IOException e) {
            deleteTree(temp);
            return new Result(false, "The card was left as it was: " + e.getMessage(), 0);
        }
        for (String card : CARDS) {
            deleteTree(new File(root, card));
        }
        for (String card : CARDS) {
            if (!new File(temp, card).renameTo(new File(root, card))) {
                // the old card is gone already: say where it was kept
                return new Result(false, "The card could not be put in place" + (kept != null ? "; the old one is " + kept : ""), 0);
            }
        }
        deleteTree(temp);
        int saves = countSaves(files);
        return new Result(true, "Restored " + saves + (saves == 1 ? " save" : " saves"), saves);
    }

    static void deleteTree(File f) {
        File[] children = f.listFiles();
        if (children != null) {
            for (File c : children) {
                deleteTree(c);
            }
        }
        if (f.exists() && !f.delete()) {
            System.err.println("[launcher] cannot delete " + f);
        }
    }
}
