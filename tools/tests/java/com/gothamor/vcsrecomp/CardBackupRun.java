// tools/tests/test_card_backup.py's driver: the phone launcher's CardBackup (android/java) on the PC's JDK.
//   backup ROOT OUT.zip            the cards under ROOT into OUT.zip
//   restore ROOT IN.zip SAFETY     IN.zip onto the cards under ROOT (the old card into SAFETY)
//   safe PATH...                   CardBackup.safePath for each
// Prints "ok <message>" or "fail <message>" (one line per path for safe).
package com.gothamor.vcsrecomp;

import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.io.OutputStream;

public final class CardBackupRun {
    public static void main(String[] args) throws Exception {
        switch (args[0]) {
        case "backup": {
            CardBackup.Result r;
            try (OutputStream out = new FileOutputStream(args[2])) {
                r = CardBackup.backup(new File(args[1]), out);
            }
            System.out.println((r.ok ? "ok " : "fail ") + r.message);
            break;
        }
        case "restore": {
            CardBackup.Backup b;
            try (InputStream in = new FileInputStream(args[2])) {
                b = CardBackup.read(in);
            }
            CardBackup.Result r = CardBackup.restore(new File(args[1]), b, new File(args[3]));
            System.out.println((r.ok ? "ok " : "fail ") + r.message);
            break;
        }
        case "safe":
            for (int i = 1; i < args.length; ++i) {
                System.out.println(CardBackup.safePath(args[i]));
            }
            break;
        default:
            throw new IllegalArgumentException(args[0]);
        }
    }
}
