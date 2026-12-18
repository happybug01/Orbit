package ai.orbit.cast;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Intent;
import android.content.pm.ServiceInfo;
import android.graphics.PixelFormat;
import android.hardware.display.DisplayManager;
import android.hardware.display.VirtualDisplay;
import android.media.AudioAttributes;
import android.media.AudioFormat;
import android.media.AudioPlaybackCaptureConfiguration;
import android.media.AudioRecord;
import android.media.MediaCodec;
import android.media.MediaCodecInfo;
import android.media.MediaFormat;
import android.media.projection.MediaProjection;
import android.media.projection.MediaProjectionManager;
import android.os.Build;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.util.DisplayMetrics;
import android.view.Surface;

import java.io.BufferedReader;
import java.io.IOException;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.net.ServerSocket;
import java.net.Socket;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.ArrayBlockingQueue;
import java.util.concurrent.CopyOnWriteArrayList;

/**
 * Diffuse l'écran (H.264), le son et reçoit les gestes, sans câble.
 *
 * Deux ports : 27100 pour l'image et le son, 27101 pour le contrôle. Chacun
 * commence par la même phrase d'appairage (`ORBIT1 <code>`), ce qui évite
 * qu'une autre machine du réseau se branche sans le code affiché.
 */
public class CastService extends Service {

    public static final String ACTION_START = "ai.orbit.cast.START";
    public static final String ACTION_STOP = "ai.orbit.cast.STOP";
    public static final String EXTRA_RESULT_CODE = "resultCode";
    public static final String EXTRA_RESULT_DATA = "data";
    public static final String EXTRA_CODE = "code";

    static final int VIDEO_PORT = 27100;
    static final int CONTROL_PORT = 27101;
    private static final int MAX_SIDE = 1600;
    private static final int MAX_WIDTH = 720;
    private static final int BIT_RATE = 4_000_000;

    static volatile String status = "";

    private final List<Client> clients = new CopyOnWriteArrayList<>();
    private final List<byte[]> gop = new ArrayList<>();
    private final List<Long> gopPts = new ArrayList<>();
    private final Handler main = new Handler(Looper.getMainLooper());

    private String code = "";
    private MediaProjection projection;
    private MediaCodec encoder;
    private Surface surface;
    private VirtualDisplay display;
    private AudioRecord recorder;
    private ServerSocket videoServer;
    private ServerSocket controlServer;
    private Thread acceptVideo;
    private Thread acceptControl;
    private Thread drainThread;
    private Thread audioThread;

    private int width;
    private int height;
    private int audioRate;
    private int audioChannels = 1;
    private long startedAt;
    private volatile boolean running;
    private volatile byte[] config;
    private boolean gopOpen;

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        if (intent == null) {
            return START_NOT_STICKY;
        }
        if (ACTION_STOP.equals(intent.getAction())) {
            stopEverything();
            stopSelf();
            return START_NOT_STICKY;
        }
        if (!ACTION_START.equals(intent.getAction())) {
            return START_NOT_STICKY;
        }
        code = intent.getStringExtra(EXTRA_CODE);
        if (code == null || code.length() != 6) {
            code = "";
        }
        startForeground(1, notification());
        int resultCode = intent.getIntExtra(EXTRA_RESULT_CODE, 0);
        Intent data = intent.getParcelableExtra(EXTRA_RESULT_DATA);
        MediaProjectionManager manager = (MediaProjectionManager) getSystemService(MEDIA_PROJECTION_SERVICE);
        if (manager == null || data == null) {
            note("Impossible de démarrer le partage.");
            stopSelf();
            return START_NOT_STICKY;
        }
        projection = manager.getMediaProjection(resultCode, data);
        if (projection == null) {
            note("Partage refusé par Android.");
            stopSelf();
            return START_NOT_STICKY;
        }
        projection.registerCallback(new MediaProjection.Callback() {
            @Override
            public void onStop() {
                stopEverything();
                stopSelf();
            }
        }, main);
        running = true;
        startedAt = System.nanoTime();
        startServers();
        if (!startEncoder()) {
            stopEverything();
            stopSelf();
            return START_NOT_STICKY;
        }
        startAudio();
        note("Prêt : " + width + "×" + height + ", en attente d'Orbit.");
        return START_STICKY;
    }

    private Notification notification() {
        NotificationManager manager = (NotificationManager) getSystemService(NOTIFICATION_SERVICE);
        if (Build.VERSION.SDK_INT >= 26) {
            NotificationChannel channel = new NotificationChannel(
                    "orbit", "Orbit Cast", NotificationManager.IMPORTANCE_LOW);
            channel.setDescription("Partage de l'écran et du son");
            manager.createNotificationChannel(channel);
        }
        Intent open = new Intent(this, MainActivity.class);
        PendingIntent pending = PendingIntent.getActivity(
                this, 0, open,
                Build.VERSION.SDK_INT >= 23 ? PendingIntent.FLAG_IMMUTABLE : 0);
        Notification.Builder builder = Build.VERSION.SDK_INT >= 26
                ? new Notification.Builder(this, "orbit")
                : new Notification.Builder(this);
        builder.setContentTitle("Orbit Cast")
                .setContentText("Écran et son partagés")
                .setSmallIcon(android.R.drawable.ic_menu_share)
                .setOngoing(true)
                .setContentIntent(pending);
        return builder.build();
    }

    static void note(String text) {
        status = text;
    }

    // -- serveurs -------------------------------------------------------

    private void startServers() {
        try {
            videoServer = new ServerSocket(VIDEO_PORT);
            videoServer.setReuseAddress(true);
            controlServer = new ServerSocket(CONTROL_PORT);
            controlServer.setReuseAddress(true);
        } catch (IOException exc) {
            note("Ports indisponibles : " + exc.getMessage());
            return;
        }
        acceptVideo = new Thread(new Runnable() {
            @Override
            public void run() {
                accept(videoServer, true);
            }
        }, "orbit-accept-video");
        acceptVideo.start();
        acceptControl = new Thread(new Runnable() {
            @Override
            public void run() {
                accept(controlServer, false);
            }
        }, "orbit-accept-control");
        acceptControl.start();
    }

    private void accept(ServerSocket server, final boolean video) {
        while (running) {
            try {
                final Socket socket = server.accept();
                Thread thread = new Thread(new Runnable() {
                    @Override
                    public void run() {
                        serve(socket, video);
                    }
                }, video ? "orbit-client-video" : "orbit-client-control");
                thread.start();
            } catch (IOException exc) {
                if (running) {
                    note("Écoute interrompue : " + exc.getMessage());
                }
                return;
            }
        }
    }

    private void serve(Socket socket, boolean video) {
        Client client = null;
        try {
            socket.setTcpNoDelay(true);
            BufferedReader reader = new BufferedReader(new InputStreamReader(socket.getInputStream(), "UTF-8"));
            String hello = reader.readLine();
            if (hello == null || !hello.equals("ORBIT1 " + code)) {
                socket.close();
                return;
            }
            OutputStream out = socket.getOutputStream();
            if (video) {
                out.write(("OK " + width + " " + height + " " + audioRate + " " + audioChannels + "\n").getBytes("UTF-8"));
                out.flush();
                byte[] snapshot = config;
                if (snapshot != null) {
                    out.write(packet(0, 0, snapshot));
                }
                // Le dernier groupe d'images : sans lui, un écran immobile
                // n'enverrait rien avant le prochain changement.
                for (byte[] packet : gopSnapshot()) {
                    out.write(packet);
                }
                out.flush();
                client = new Client(socket, out);
                clients.add(client);
                client.start();
                requestKeyFrame();
                note("Orbit connecté (" + clients.size() + ").");
                while (client.alive && running) {
                    Thread.sleep(400);
                }
            } else {
                out.write("OK\n".getBytes("UTF-8"));
                out.flush();
                String line;
                while (running && (line = reader.readLine()) != null) {
                    command(line);
                }
            }
        } catch (Exception exc) {
            // client parti : rien à signaler
        } finally {
            if (client != null) {
                client.close();
                clients.remove(client);
                note("En attente d'Orbit.");
            }
            try {
                socket.close();
            } catch (IOException ignored) {
                // déjà fermé
            }
        }
    }

    private void command(String line) {
        ControlService control = ControlService.get();
        String trimmed = line.trim();
        if (control == null) {
            note("Contrôle inactif : activez Accessibilité sur le téléphone.");
            return;
        }
        if (trimmed.startsWith("text ")) {
            try {
                byte[] raw = android.util.Base64.decode(trimmed.substring(5).trim(),
                        android.util.Base64.DEFAULT);
                control.type(new String(raw, "UTF-8"));
            } catch (Exception ignored) {
                note("Texte illisible.");
            }
            return;
        }
        String[] parts = trimmed.split(" ");
        try {
            if (parts.length >= 3 && "tap".equals(parts[0])) {
                int millis = parts.length >= 4 ? Integer.parseInt(parts[3]) : 60;
                control.tap(Float.parseFloat(parts[1]), Float.parseFloat(parts[2]), millis);
            } else if (parts.length == 6 && "swipe".equals(parts[0])) {
                control.swipe(Float.parseFloat(parts[1]), Float.parseFloat(parts[2]),
                        Float.parseFloat(parts[3]), Float.parseFloat(parts[4]),
                        Integer.parseInt(parts[5]));
            } else if (parts.length == 2 && "key".equals(parts[0])) {
                control.key(parts[1]);
            }
        } catch (NumberFormatException ignored) {
            // commande illisible : on l'ignore
        }
    }

    // -- vidéo ----------------------------------------------------------

    private boolean startEncoder() {
        DisplayMetrics metrics = getResources().getDisplayMetrics();
        int screenWidth = metrics.widthPixels;
        int screenHeight = metrics.heightPixels;
        if (screenWidth <= 0 || screenHeight <= 0) {
            note("Taille d'écran inconnue.");
            return false;
        }
        float scale = Math.min(1f, Math.min(MAX_WIDTH / (float) screenWidth, MAX_SIDE / (float) screenHeight));
        width = Math.max(160, ((int) (screenWidth * scale)) & ~15);
        height = Math.max(160, ((int) (screenHeight * scale)) & ~15);
        int dpi = Math.max(120, (int) (metrics.densityDpi * scale));
        try {
            MediaFormat format = MediaFormat.createVideoFormat(MediaFormat.MIMETYPE_VIDEO_AVC, width, height);
            format.setInteger(MediaFormat.KEY_COLOR_FORMAT,
                    MediaCodecInfo.CodecCapabilities.COLOR_FormatSurface);
            format.setInteger(MediaFormat.KEY_BIT_RATE, BIT_RATE);
            format.setInteger(MediaFormat.KEY_FRAME_RATE, 30);
            format.setInteger(MediaFormat.KEY_I_FRAME_INTERVAL, 1);
            encoder = MediaCodec.createEncoderByType(MediaFormat.MIMETYPE_VIDEO_AVC);
            encoder.configure(format, null, null, MediaCodec.CONFIGURE_FLAG_ENCODE);
            surface = encoder.createInputSurface();
            encoder.start();
            display = projection.createVirtualDisplay(
                    "orbit-cast", width, height, dpi,
                    DisplayManager.VIRTUAL_DISPLAY_FLAG_AUTO_MIRROR,
                    surface, null, null);
        } catch (Exception exc) {
            note("Encodeur impossible : " + exc.getMessage());
            return false;
        }
        drainThread = new Thread(new Runnable() {
            @Override
            public void run() {
                drain();
            }
        }, "orbit-encoder");
        drainThread.start();
        return true;
    }

    private void drain() {
        MediaCodec.BufferInfo info = new MediaCodec.BufferInfo();
        while (running) {
            try {
                int index = encoder.dequeueOutputBuffer(info, 10000);
                if (index == MediaCodec.INFO_OUTPUT_FORMAT_CHANGED) {
                    MediaFormat output = encoder.getOutputFormat();
                    byte[] csd0 = bytes(output.getByteBuffer("csd-0"));
                    byte[] csd1 = bytes(output.getByteBuffer("csd-1"));
                    if (csd0.length > 0) {
                        config = concat(csd0, csd1);
                        broadcast(packet(0, 0, config));
                    }
                    continue;
                }
                if (index < 0) {
                    continue;
                }
                ByteBuffer buffer = encoder.getOutputBuffer(index);
                if (buffer != null && info.size > 0) {
                    buffer.position(info.offset);
                    buffer.limit(info.offset + info.size);
                    byte[] payload = new byte[info.size];
                    buffer.get(payload);
                    if ((info.flags & MediaCodec.BUFFER_FLAG_CODEC_CONFIG) != 0) {
                        config = payload;
                        broadcast(packet(0, 0, payload));
                    } else if (payload.length > 4) {
                        remember(payload, info.presentationTimeUs / 1000L,
                                (info.flags & MediaCodec.BUFFER_FLAG_KEY_FRAME) != 0);
                        broadcast(packet(1, info.presentationTimeUs / 1000L, payload));
                    }
                }
                encoder.releaseOutputBuffer(index, false);
            } catch (IllegalStateException exc) {
                return;
            } catch (Exception exc) {
                try {
                    Thread.sleep(10);
                } catch (InterruptedException ignored) {
                    return;
                }
            }
        }
    }

    private void remember(byte[] payload, long pts, boolean key) {
        synchronized (gop) {
            if (key || !gopOpen) {
                gop.clear();
                gopPts.clear();
                gopOpen = true;
            }
            gop.add(payload);
            gopPts.add(pts);
            while (gop.size() > 150) {  // ~5 s à 30 i/s : borné en mémoire
                gop.remove(0);
                gopPts.remove(0);
            }
        }
    }

    private List<byte[]> gopSnapshot() {
        List<byte[]> snapshot = new ArrayList<>();
        synchronized (gop) {
            for (int index = 0; index < gop.size(); index++) {
                snapshot.add(packet(1, gopPts.get(index), gop.get(index)));
            }
        }
        return snapshot;
    }

    private void requestKeyFrame() {
        try {
            android.os.Bundle params = new android.os.Bundle();
            params.putInt(MediaCodec.PARAMETER_KEY_REQUEST_SYNC_FRAME, 0);
            encoder.setParameters(params);
        } catch (Exception ignored) {
            // encodeur déjà arrêté
        }
    }

    private static byte[] bytes(ByteBuffer buffer) {
        if (buffer == null) {
            return new byte[0];
        }
        ByteBuffer copy = buffer.duplicate();
        byte[] data = new byte[copy.remaining()];
        copy.get(data);
        return data;
    }

    private static byte[] concat(byte[] first, byte[] second) {
        byte[] joined = new byte[first.length + second.length];
        System.arraycopy(first, 0, joined, 0, first.length);
        System.arraycopy(second, 0, joined, first.length, second.length);
        return joined;
    }

    // -- audio ----------------------------------------------------------

    private void startAudio() {
        if (Build.VERSION.SDK_INT < 29) {
            audioRate = 0;
            return;
        }
        try {
            AudioPlaybackCaptureConfiguration capture = new AudioPlaybackCaptureConfiguration.Builder(projection)
                    .addMatchingUsage(AudioAttributes.USAGE_MEDIA)
                    .addMatchingUsage(AudioAttributes.USAGE_GAME)
                    .addMatchingUsage(AudioAttributes.USAGE_UNKNOWN)
                    .build();
            int rate = 44100;
            AudioFormat format = new AudioFormat.Builder()
                    .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                    .setSampleRate(rate)
                    .setChannelMask(AudioFormat.CHANNEL_IN_MONO)
                    .build();
            int size = AudioRecord.getMinBufferSize(rate, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT);
            if (size <= 0) {
                size = rate / 2;
            }
            recorder = new AudioRecord.Builder()
                    .setAudioFormat(format)
                    .setBufferSizeInBytes(Math.max(size * 2, 8192))
                    .setAudioPlaybackCaptureConfig(capture)
                    .build();
            if (recorder.getState() != AudioRecord.STATE_INITIALIZED) {
                recorder.release();
                recorder = null;
                audioRate = 0;
                return;
            }
            audioRate = rate;
            recorder.startRecording();
            audioThread = new Thread(new Runnable() {
                @Override
                public void run() {
                    captureAudio();
                }
            }, "orbit-audio");
            audioThread.start();
        } catch (Exception exc) {
            audioRate = 0;
            note("Son indisponible : " + exc.getMessage());
        }
    }

    private void captureAudio() {
        short[] samples = new short[2048];
        byte[] raw = new byte[samples.length * 2];
        while (running) {
            int count;
            try {
                count = recorder.read(samples, 0, samples.length);
            } catch (Exception exc) {
                return;
            }
            if (count <= 0) {
                continue;
            }
            ByteBuffer.wrap(raw).order(ByteOrder.LITTLE_ENDIAN).asShortBuffer().put(samples, 0, count);
            int length = count * 2;
            long pts = (System.nanoTime() - startedAt) / 1_000_000L;
            broadcast(packet(2, pts, java.util.Arrays.copyOf(raw, length)));
        }
    }

    // -- diffusion ------------------------------------------------------

    private static byte[] packet(int type, long pts, byte[] payload) {
        ByteBuffer buffer = ByteBuffer.allocate(13 + payload.length);
        buffer.put((byte) type);
        buffer.putLong(pts);
        buffer.putInt(payload.length);
        buffer.put(payload);
        return buffer.array();
    }

    private void broadcast(byte[] data) {
        for (Client client : clients) {
            client.send(data);
        }
    }

    private static final class Client {
        final Socket socket;
        final OutputStream out;
        final ArrayBlockingQueue<byte[]> queue = new ArrayBlockingQueue<>(12);
        volatile boolean alive = true;
        private Thread writer;

        Client(Socket socket, OutputStream out) {
            this.socket = socket;
            this.out = out;
        }

        void start() {
            writer = new Thread(new Runnable() {
                @Override
                public void run() {
                    while (alive) {
                        try {
                            byte[] data = queue.take();
                            out.write(data);
                            out.flush();
                        } catch (InterruptedException exc) {
                            return;
                        } catch (IOException exc) {
                            close();
                            return;
                        }
                    }
                }
            }, "orbit-client-writer");
            writer.start();
        }

        void send(byte[] data) {
            if (!alive) {
                return;
            }
            if (!queue.offer(data)) {
                // client trop lent : on saute une image plutôt que de tout bloquer
                queue.poll();
                queue.offer(data);
            }
        }

        void close() {
            alive = false;
            try {
                socket.close();
            } catch (IOException ignored) {
                // déjà fermé
            }
        }
    }

    // -- arrêt ----------------------------------------------------------

    private void stopEverything() {
        running = false;
        for (Client client : new ArrayList<>(clients)) {
            client.close();
        }
        clients.clear();
        closeQuietly(videoServer);
        closeQuietly(controlServer);
        videoServer = null;
        controlServer = null;
        if (recorder != null) {
            try {
                recorder.stop();
            } catch (Exception ignored) {
                // déjà arrêté
            }
            recorder.release();
            recorder = null;
        }
        if (display != null) {
            display.release();
            display = null;
        }
        if (encoder != null) {
            try {
                encoder.stop();
            } catch (Exception ignored) {
                // déjà arrêté
            }
            encoder.release();
            encoder = null;
        }
        if (surface != null) {
            surface.release();
            surface = null;
        }
        if (projection != null) {
            try {
                projection.stop();
            } catch (Exception ignored) {
                // déjà arrêtée
            }
            projection = null;
        }
        audioRate = 0;
        note("Partage arrêté.");
        if (Build.VERSION.SDK_INT >= 24) {
            stopForeground(STOP_FOREGROUND_REMOVE);
        } else {
            stopForeground(true);
        }
    }

    private static void closeQuietly(ServerSocket server) {
        if (server != null) {
            try {
                server.close();
            } catch (IOException ignored) {
                // déjà fermé
            }
        }
    }

    @Override
    public void onDestroy() {
        stopEverything();
        super.onDestroy();
    }
}
