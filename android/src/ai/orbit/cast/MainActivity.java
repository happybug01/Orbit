package ai.orbit.cast;

import android.Manifest;
import android.app.Activity;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.graphics.Color;
import android.media.projection.MediaProjectionManager;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.os.PowerManager;
import android.provider.Settings;
import android.view.Gravity;
import android.view.View;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;

import java.net.Inet4Address;
import java.net.InetAddress;
import java.net.NetworkInterface;
import java.util.Collections;
import java.util.List;
import java.util.Random;

/** Écran d'accueil : un code, une adresse, deux boutons. Rien d'autre. */
public class MainActivity extends Activity {

    private static final int REQUEST_CAPTURE = 1001;
    private static final int REQUEST_PERMS = 1002;

    private final Handler handler = new Handler(Looper.getMainLooper());
    private TextView statusView;
    private TextView addressView;
    private Button startButton;
    private Button stopButton;
    private Button batteryButton;
    private TextView batteryView;
    private String code = "";
    private boolean pendingStart = false;
    private boolean askedNotifications = false;
    private boolean askedAudio = false;

    private final Runnable tick = new Runnable() {
        @Override
        public void run() {
            if (statusView != null) {
                statusView.setText(CastService.status.isEmpty() ? "Prêt." : CastService.status);
            }
            handler.postDelayed(this, 700);
        }
    };

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        SharedPreferences prefs = getSharedPreferences("orbit", MODE_PRIVATE);
        code = prefs.getString("code", "");
        if (code.length() != 6) {
            code = newCode();
            prefs.edit().putString("code", code).apply();
        }
        setContentView(build());
        updateAddress();
        handler.post(tick);
    }

    @Override
    protected void onDestroy() {
        handler.removeCallbacksAndMessages(null);
        super.onDestroy();
    }

    private static String newCode() {
        return String.format("%06d", new Random().nextInt(1000000));
    }

    private int dp(int value) {
        return Math.round(value * getResources().getDisplayMetrics().density);
    }

    private View build() {
        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setPadding(dp(24), dp(28), dp(24), dp(28));
        root.setBackgroundColor(Color.WHITE);

        TextView title = new TextView(this);
        title.setText("Orbit Cast");
        title.setTextSize(30);
        title.setTextColor(Color.rgb(17, 24, 39));
        root.addView(title);

        TextView subtitle = new TextView(this);
        subtitle.setText("L'écran et le son de ce téléphone, sur votre ordinateur.");
        subtitle.setTextSize(14);
        subtitle.setTextColor(Color.rgb(107, 114, 128));
        subtitle.setPadding(0, dp(6), 0, dp(22));
        root.addView(subtitle);

        TextView codeLabel = new TextView(this);
        codeLabel.setText("CODE D'APPAIRAGE");
        codeLabel.setTextSize(11);
        codeLabel.setTextColor(Color.rgb(156, 163, 175));
        codeLabel.setLetterSpacing(0.12f);
        root.addView(codeLabel);

        TextView codeView = new TextView(this);
        codeView.setText(code.replace("", " ").trim());
        codeView.setTextSize(40);
        codeView.setTextColor(Color.rgb(17, 24, 39));
        codeView.setPadding(0, dp(4), 0, dp(18));
        root.addView(codeView);

        TextView addressLabel = new TextView(this);
        addressLabel.setText("ADRESSE");
        addressLabel.setTextSize(11);
        addressLabel.setTextColor(Color.rgb(156, 163, 175));
        addressLabel.setLetterSpacing(0.12f);
        root.addView(addressLabel);

        addressView = new TextView(this);
        addressView.setTextSize(18);
        addressView.setTextColor(Color.rgb(17, 24, 39));
        addressView.setPadding(0, dp(4), 0, dp(22));
        root.addView(addressView);

        startButton = button("Démarrer le partage", true);
        startButton.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                start();
            }
        });
        root.addView(startButton);

        stopButton = button("Arrêter", false);
        stopButton.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                Intent intent = new Intent(MainActivity.this, CastService.class);
                intent.setAction(CastService.ACTION_STOP);
                startService(intent);
                statusView.setText("Partage arrêté.");
            }
        });
        root.addView(stopButton);

        Button controlButton = button("Activer le contrôle tactile", false);
        controlButton.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                startActivity(new Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS));
            }
        });
        root.addView(controlButton);

        TextView batteryLabel = new TextView(this);
        batteryLabel.setText("BATTERIE");
        batteryLabel.setTextSize(11);
        batteryLabel.setTextColor(Color.rgb(156, 163, 175));
        batteryLabel.setLetterSpacing(0.12f);
        batteryLabel.setPadding(0, dp(20), 0, 0);
        root.addView(batteryLabel);

        batteryView = new TextView(this);
        batteryView.setTextSize(12);
        batteryView.setTextColor(Color.rgb(107, 114, 128));
        batteryView.setPadding(0, dp(4), 0, 0);
        root.addView(batteryView);

        batteryButton = button("Retirer la limite de batterie", false);
        batteryButton.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                askBattery();
            }
        });
        root.addView(batteryButton);

        statusView = new TextView(this);
        statusView.setText("Prêt.");
        statusView.setTextSize(13);
        statusView.setTextColor(Color.rgb(55, 65, 81));
        statusView.setPadding(0, dp(18), 0, 0);
        root.addView(statusView);

        TextView steps = new TextView(this);
        steps.setText("1. Démarrer le partage et accepter la demande d'Android.\n"
                + "2. Activer le contrôle tactile dans Accessibilité (une fois).\n"
                + "3. Retirer la limite de batterie pour que le partage tienne en veille.\n"
                + "4. Dans Orbit, ajoutez l'adresse et le code ci-dessus.");
        steps.setTextSize(12);
        steps.setTextColor(Color.rgb(107, 114, 128));
        steps.setPadding(0, dp(18), 0, 0);
        root.addView(steps);

        ScrollView scroll = new ScrollView(this);
        scroll.setBackgroundColor(Color.WHITE);
        scroll.addView(root);
        return scroll;
    }

    private Button button(String label, boolean primary) {
        Button button = new Button(this);
        button.setText(label);
        button.setAllCaps(false);
        button.setTextSize(16);
        LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, dp(52));
        params.topMargin = dp(8);
        button.setLayoutParams(params);
        if (primary) {
            button.setBackgroundColor(Color.rgb(17, 24, 39));
            button.setTextColor(Color.WHITE);
        } else {
            button.setBackgroundColor(Color.rgb(243, 244, 246));
            button.setTextColor(Color.rgb(17, 24, 39));
        }
        return button;
    }

    private void updateAddress() {
        String address = localAddress();
        addressView.setText(address == null ? "Connectez le Wi-Fi" : address + ":27100");
    }

    private String localAddress() {
        try {
            List<NetworkInterface> interfaces = Collections.list(NetworkInterface.getNetworkInterfaces());
            for (NetworkInterface network : interfaces) {
                if (!network.isUp() || network.isLoopback()) {
                    continue;
                }
                for (InetAddress address : Collections.list(network.getInetAddresses())) {
                    if (address instanceof Inet4Address && address.isSiteLocalAddress()) {
                        return address.getHostAddress();
                    }
                }
            }
        } catch (Exception ignored) {
            // pas de réseau : l'écran le dit
        }
        return null;
    }

    private void start() {
        // Une autorisation à la fois : le résultat relance start(), qui passe à
        // la suivante. Les drapeaux évitent de redemander indéfiniment si
        // l'utilisateur refuse — le partage continue alors sans ce volet.
        if (Build.VERSION.SDK_INT >= 33 && !askedNotifications
                && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
            askedNotifications = true;
            pendingStart = true;
            requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS}, REQUEST_PERMS);
            return;
        }
        if (!askedAudio
                && checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
            askedAudio = true;
            pendingStart = true;
            requestPermissions(new String[]{Manifest.permission.RECORD_AUDIO}, REQUEST_PERMS);
            return;
        }
        capture();
    }

    @Override
    public void onRequestPermissionsResult(int requestCode, String[] permissions, int[] results) {
        super.onRequestPermissionsResult(requestCode, permissions, results);
        if (requestCode == REQUEST_PERMS && pendingStart) {
            pendingStart = false;
            start();
        }
    }

    private void capture() {
        MediaProjectionManager manager = (MediaProjectionManager) getSystemService(MEDIA_PROJECTION_SERVICE);
        if (manager == null) {
            statusView.setText("Partage d'écran indisponible sur cet appareil.");
            return;
        }
        startActivityForResult(manager.createScreenCaptureIntent(), REQUEST_CAPTURE);
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode != REQUEST_CAPTURE) {
            return;
        }
        if (resultCode != RESULT_OK || data == null) {
            statusView.setText("Partage refusé.");
            return;
        }
        Intent service = new Intent(this, CastService.class);
        service.setAction(CastService.ACTION_START);
        service.putExtra(CastService.EXTRA_RESULT_CODE, resultCode);
        service.putExtra(CastService.EXTRA_RESULT_DATA, data);
        service.putExtra(CastService.EXTRA_CODE, code);
        if (Build.VERSION.SDK_INT >= 26) {
            startForegroundService(service);
        } else {
            startService(service);
        }
        statusView.setText("Démarrage…");
    }

    private boolean batteryExempt() {
        PowerManager manager = (PowerManager) getSystemService(POWER_SERVICE);
        return manager != null && manager.isIgnoringBatteryOptimizations(getPackageName());
    }

    private void askBattery() {
        try {
            startActivity(new Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS,
                    Uri.parse("package:" + getPackageName())));
        } catch (Exception exc) {
            try {
                startActivity(new Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS));
            } catch (Exception ignored) {
                statusView.setText("Réglage batterie introuvable sur cet appareil.");
            }
        }
    }

    private void refreshBattery() {
        if (batteryView == null || batteryButton == null) {
            return;
        }
        boolean exempt = batteryExempt();
        batteryView.setText(exempt
                ? "Sans restriction : Android ne coupera pas le partage en veille."
                : "Optimisée : Android peut couper le partage en veille.");
        batteryButton.setVisibility(exempt ? View.GONE : View.VISIBLE);
    }

    @Override
    protected void onResume() {
        super.onResume();
        updateAddress();
        refreshBattery();
        getWindow().getDecorView().setSystemUiVisibility(View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR);
    }
}
