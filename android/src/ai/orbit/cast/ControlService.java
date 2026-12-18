package ai.orbit.cast;

import android.accessibilityservice.AccessibilityService;
import android.accessibilityservice.GestureDescription;
import android.graphics.Path;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.view.accessibility.AccessibilityEvent;
import android.view.accessibility.AccessibilityNodeInfo;

/**
 * Reçoit les gestes d'Orbit et les rejoue sur l'écran.
 *
 * C'est le même mécanisme que les applications de miroir connues : une fois le
 * service activé par l'utilisateur (un interrupteur dans Accessibilité), le
 * téléphone accepte les touchers qui viennent de l'ordinateur. Aucune option
 * développeur, aucun câble.
 */
public class ControlService extends AccessibilityService {

    private static volatile ControlService instance;
    private final Handler main = new Handler(Looper.getMainLooper());

    public static ControlService get() {
        return instance;
    }

    @Override
    protected void onServiceConnected() {
        super.onServiceConnected();
        instance = this;
        CastService.note("Contrôle tactile actif.");
    }

    @Override
    public void onDestroy() {
        if (instance == this) {
            instance = null;
        }
        super.onDestroy();
    }

    @Override
    public void onAccessibilityEvent(AccessibilityEvent event) {
        // rien : le service ne lit pas l'écran, il rejoue les gestes
    }

    @Override
    public void onInterrupt() {
        // rien
    }

    public void tap(final float x, final float y) {
        tap(x, y, 60);
    }

    public void tap(final float x, final float y, final int millis) {
        Path path = new Path();
        path.moveTo(x, y);
        play(path, Math.max(20, Math.min(2000, millis)));
    }

    public void swipe(final float x1, final float y1, final float x2, final float y2, final int millis) {
        Path path = new Path();
        path.moveTo(x1, y1);
        path.lineTo(x2, y2);
        play(path, Math.max(60, Math.min(2000, millis)));
    }

    /** Écrit dans le champ qui a le focus, comme le clavier du téléphone. */
    public void type(final String value) {
        if (value == null) {
            return;
        }
        main.post(new Runnable() {
            @Override
            public void run() {
                AccessibilityNodeInfo root = getRootInActiveWindow();
                AccessibilityNodeInfo node = root == null ? null : root.findFocus(AccessibilityNodeInfo.FOCUS_INPUT);
                if (node == null || !node.isEditable()) {
                    node = editable(root);
                }
                if (node == null) {
                    CastService.note("Aucun champ de texte actif sur le téléphone.");
                    return;
                }
                Bundle arguments = new Bundle();
                arguments.putCharSequence(
                        AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE, value);
                try {
                    boolean done = node.performAction(AccessibilityNodeInfo.ACTION_SET_TEXT, arguments);
                    CastService.note(done ? "Texte écrit sur le téléphone." : "Le champ refuse le texte.");
                } catch (Exception exc) {
                    CastService.note("Texte impossible : " + exc.getMessage());
                }
            }
        });
    }

    private static AccessibilityNodeInfo editable(AccessibilityNodeInfo node) {
        if (node == null) {
            return null;
        }
        if (node.isEditable()) {
            return node;
        }
        for (int index = 0; index < node.getChildCount(); index++) {
            AccessibilityNodeInfo found = editable(node.getChild(index));
            if (found != null) {
                return found;
            }
        }
        return null;
    }

    public void key(final String name) {
        int action;
        if ("home".equals(name)) {
            action = GLOBAL_ACTION_HOME;
        } else if ("recents".equals(name)) {
            action = GLOBAL_ACTION_RECENTS;
        } else if ("notifications".equals(name)) {
            action = GLOBAL_ACTION_NOTIFICATIONS;
        } else {
            action = GLOBAL_ACTION_BACK;
        }
        final int code = action;
        main.post(new Runnable() {
            @Override
            public void run() {
                performGlobalAction(code);
            }
        });
    }

    private void play(final Path path, final int millis) {
        main.post(new Runnable() {
            @Override
            public void run() {
                GestureDescription.Builder builder = new GestureDescription.Builder();
                builder.addStroke(new GestureDescription.StrokeDescription(path, 0, millis));
                try {
                    dispatchGesture(builder.build(), null, null);
                } catch (Exception exc) {
                    CastService.note("Geste refusé : " + exc.getMessage());
                }
            }
        });
    }
}
