// tools/tests/test_disc_choice.py's driver: DiscChoice (android/java) on the PC's JDK, over a map instead of Android's
// preferences. Each argument is a step:
//   choose:URI     the launcher's pick (saved at once, not checked yet)
//   confirm:URI    the game checked the disc (URI: its own pick; "-": the saved one)
//   reject:URI     the game found no Vice City Stories disc (URI: its own pick; "-": the saved one)
//   folder:TREE    the player chose a folder (Android's folder picker)
//   holds:URI      prints whether the choice still needs URI's permission (a saved disc or the folder)
// Prints "disc=<uri|-> before=<uri|-> folder=<tree|-> dropped=<uri,...> rejects=<true|false,...> holds=<...>".
package com.gothamor.vcsrecomp;

import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

public final class DiscChoiceRun {
    public static void main(String[] args) {
        final Map<String, String> prefs = new HashMap<>();
        final List<String> dropped = new ArrayList<>();
        DiscChoice choice = new DiscChoice(new DiscChoice.Store() {
            @Override
            public String get(String key) {
                return prefs.get(key);
            }

            @Override
            public void set(String key, String value) {
                if (value == null) {
                    prefs.remove(key);
                } else {
                    prefs.put(key, value);
                }
            }

            @Override
            public void dropPermission(String uri) {
                dropped.add(uri);
            }
        });
        List<String> rejects = new ArrayList<>();
        List<String> holds = new ArrayList<>();
        for (String step : args) {
            String verb = step.substring(0, step.indexOf(':'));
            String uri = step.substring(step.indexOf(':') + 1);
            String picked = uri.equals("-") ? null : uri;
            switch (verb) {
            case "choose":
                choice.chooseUnchecked(uri);
                break;
            case "confirm":
                choice.confirm(picked);
                break;
            case "reject":
                rejects.add(String.valueOf(choice.reject(picked)));
                break;
            case "folder":
                choice.chooseFolder(uri);
                break;
            case "holds":
                holds.add(String.valueOf(choice.holds(uri)));
                break;
            default:
                throw new IllegalArgumentException(step);
            }
        }
        System.out.println("disc=" + orDash(prefs.get(DiscChoice.KEY)) + " before=" + orDash(prefs.get(DiscChoice.KEY_BEFORE))
                           + " folder=" + orDash(prefs.get(DiscChoice.KEY_FOLDER)) + " dropped=" + String.join(",", dropped)
                           + " rejects=" + String.join(",", rejects) + " holds=" + String.join(",", holds));
    }

    private static String orDash(String s) {
        return s == null ? "-" : s;
    }
}
