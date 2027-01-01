package com.patrizioangelini.airshare

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.BroadcastReceiver
import android.content.ContentValues
import android.content.Context
import android.content.Intent
import android.media.AudioAttributes
import android.media.SoundPool
import android.content.pm.ServiceInfo
import android.net.Uri
import android.net.wifi.WifiManager
import android.os.Build
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.provider.MediaStore
import android.provider.OpenableColumns
import android.provider.Settings
import android.webkit.MimeTypeMap
import android.widget.Toast
import androidx.core.content.ContextCompat
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import java.io.ByteArrayInputStream
import java.io.File
import java.io.FileInputStream
import java.io.FileNotFoundException
import java.io.FilterInputStream
import java.io.IOException
import java.io.OutputStream
import java.util.UUID
import java.util.concurrent.Executors

/** Fotografia di un trasferimento, adatta alla schermata. */
data class TransferView(
    val id: String,
    val direction: Direction,
    val name: String,
    val size: Long,
    val peer: String,
    val done: Long,
    val status: String,
    val active: Boolean,
    val ok: Boolean,
)

/** Cartella di destinazione: Download/AirShare, tramite MediaStore (nessun permesso speciale). */
class MediaStoreStorage(private val ctx: Context) : Storage {
    override fun create(name: String): Sink {
        val resolver = ctx.contentResolver
        val ext = name.substringAfterLast('.', "").lowercase()
        val mime = MimeTypeMap.getSingleton().getMimeTypeFromExtension(ext) ?: "application/octet-stream"
        val values = ContentValues().apply {
            put(MediaStore.Downloads.DISPLAY_NAME, name)
            put(MediaStore.Downloads.MIME_TYPE, mime)
            put(MediaStore.Downloads.RELATIVE_PATH, "Download/AirShare")
            put(MediaStore.Downloads.IS_PENDING, 1)
        }
        val uri = resolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values)
            ?: throw IOException("Impossibile creare il file in Download")
        val stream = resolver.openOutputStream(uri)
        if (stream == null) {
            resolver.delete(uri, null, null)
            throw IOException("Impossibile aprire il file in Download")
        }
        return object : Sink {
            override val out: OutputStream = stream
            override fun commit(): String {
                stream.close()
                val done = ContentValues().apply { put(MediaStore.Downloads.IS_PENDING, 0) }
                resolver.update(uri, done, null, null)
                return "Download/AirShare"
            }

            override fun abort() {
                try { stream.close() } catch (e: Exception) {}
                resolver.delete(uri, null, null)
            }
        }
    }
}

/** Stato globale dell'app + motore di rete (vive finche' vive il processo / il servizio). */
object AirShare {
    private val main = Handler(Looper.getMainLooper())
    private val io = Executors.newCachedThreadPool()
    private var engine: Engine? = null
    private var multicastLock: WifiManager.MulticastLock? = null

    var peers by mutableStateOf<List<Peer>>(emptyList())
    var transfers by mutableStateOf<List<TransferView>>(emptyList())
    var accepts by mutableStateOf<List<AcceptRequest>>(emptyList())
    var ips by mutableStateOf<List<String>>(emptyList())
    var deviceName by mutableStateOf("")
    var error by mutableStateOf<String?>(null)
    var askBeforeReceive by mutableStateOf(false)
        private set
    var soundsOn by mutableStateOf(true)
        private set
    var celebrations by mutableIntStateOf(0) // aumenta a ogni trasferimento riuscito

    private var prefs: android.content.SharedPreferences? = null
    private var soundPool: SoundPool? = null
    private val sounds = HashMap<String, Int>()
    private val finished = HashSet<String>()

    /** Legge le impostazioni e carica i suoni (si puo' chiamare piu' volte). */
    @Synchronized
    fun load(context: Context) {
        if (prefs != null) return
        val app = context.applicationContext
        prefs = app.getSharedPreferences("airshare", Context.MODE_PRIVATE).also {
            askBeforeReceive = it.getBoolean("ask_before_receive", false)
            soundsOn = it.getBoolean("sounds", true)
        }
        val pool = SoundPool.Builder().setMaxStreams(2).setAudioAttributes(
            AudioAttributes.Builder()
                .setUsage(AudioAttributes.USAGE_NOTIFICATION_EVENT)
                .setContentType(AudioAttributes.CONTENT_TYPE_SONIFICATION)
                .build(),
        ).build()
        sounds["sent"] = pool.load(app, R.raw.sent, 1)
        sounds["received"] = pool.load(app, R.raw.received, 1)
        sounds["incoming"] = pool.load(app, R.raw.incoming, 1)
        sounds["error"] = pool.load(app, R.raw.error, 1)
        soundPool = pool
    }

    fun updateAskBeforeReceive(value: Boolean) {
        askBeforeReceive = value
        prefs?.edit()?.putBoolean("ask_before_receive", value)?.apply()
    }

    fun updateSounds(value: Boolean) {
        soundsOn = value
        prefs?.edit()?.putBoolean("sounds", value)?.apply()
        if (value) play("sent")
    }

    private fun play(name: String) {
        if (!soundsOn) return
        sounds[name]?.let { soundPool?.play(it, 1f, 1f, 1, 0, 1f) }
    }

    /** Suono e animazione quando un trasferimento finisce (una volta sola). */
    private fun onFinished(v: TransferView) {
        if (v.active || !finished.add(v.id)) return
        if (v.ok) {
            celebrations++
            play(if (v.direction == Direction.OUT) "sent" else "received")
        } else {
            play("error")
        }
    }

    @Synchronized
    fun start(context: Context) {
        if (engine != null) return
        val app = context.applicationContext
        load(app)
        deviceName = Settings.Global.getString(app.contentResolver, "device_name")
            ?.takeIf { it.isNotBlank() } ?: Build.MODEL

        // Senza questo lock alcuni telefoni scartano i pacchetti broadcast/multicast
        try {
            val wm = app.getSystemService(Context.WIFI_SERVICE) as WifiManager
            multicastLock = wm.createMulticastLock("airshare").apply {
                setReferenceCounted(false)
                acquire()
            }
        } catch (e: Exception) {}

        val e = Engine(
            deviceName,
            MediaStoreStorage(app),
            onAccept = { req ->
                if (!askBeforeReceive) {
                    req.accept()
                } else {
                    req.onFinished = { main.post { accepts = accepts - req } }
                    main.post {
                        accepts = accepts + req
                        play("incoming")
                    }
                }
            },
            onTransfer = { t ->
                val v = TransferView(t.id, t.direction, t.name, t.size, t.peer, t.done, t.status, t.active, t.ok)
                main.post {
                    transfers = upsert(transfers, v)
                    onFinished(v)
                }
            },
            onPeers = { list -> main.post { peers = list } },
        )
        engine = e
        refreshIps()
        io.execute {
            try {
                e.start()
                main.post { error = null }
            } catch (ex: Exception) {
                main.post { error = "Impossibile avviare AirShare: ${ex.message}" }
            }
        }
    }

    @Synchronized
    fun stop() {
        engine?.stop()
        engine = null
        try { multicastLock?.release() } catch (e: Exception) {}
        multicastLock = null
    }

    fun refreshIps() {
        ips = Engine.localIps()
    }

    private fun upsert(list: List<TransferView>, v: TransferView): List<TransferView> {
        val i = list.indexOfFirst { it.id == v.id }
        return if (i >= 0) list.toMutableList().also { it[i] = v } else (listOf(v) + list).take(50)
    }

    fun cancel(id: String) {
        io.execute { engine?.cancel(id) }
    }

    fun addManual(ip: String, done: (Boolean) -> Unit) {
        io.execute {
            val ok = engine?.addManual(ip) ?: false
            main.post { done(ok) }
        }
    }

    /** Invia i file scelti (galleria, esplora file o menu Condividi) a un dispositivo. */
    fun sendUris(context: Context, peer: Peer, uris: List<Uri>) {
        val app = context.applicationContext
        val batch = UUID.randomUUID().toString().take(12)
        io.execute {
            for (u in uris) {
                try {
                    val src = sourceFromUri(app, u) ?: continue
                    engine?.send(peer, src, batch)
                } catch (e: Exception) {
                    // il motore mostra gia' gli errori di rete; qui solo file illeggibili
                    main.post { Toast.makeText(app, "Non riesco a leggere il file", Toast.LENGTH_LONG).show() }
                }
            }
        }
    }

    /** Invia un testo (link, frase selezionata...): sul PC finisce direttamente negli appunti. */
    fun sendText(peer: Peer, text: String) {
        val bytes = text.toByteArray(Charsets.UTF_8)
        io.execute {
            engine?.send(peer, Source("testo.txt", bytes.size.toLong(), "text") { ByteArrayInputStream(bytes) })
        }
    }

    private fun sourceFromUri(ctx: Context, uri: Uri): Source? {
        var name = "file"
        var size = -1L
        ctx.contentResolver.query(uri, null, null, null, null)?.use { c ->
            if (c.moveToFirst()) {
                val ni = c.getColumnIndex(OpenableColumns.DISPLAY_NAME)
                if (ni >= 0) c.getString(ni)?.let { name = it }
                val si = c.getColumnIndex(OpenableColumns.SIZE)
                if (si >= 0 && !c.isNull(si)) size = c.getLong(si)
            }
        }
        if (size < 0) {
            // dimensione ignota: copio in cache per poterla misurare
            val tmp = File(ctx.cacheDir, "send_${System.nanoTime()}")
            val ins = ctx.contentResolver.openInputStream(uri) ?: return null
            ins.use { i -> tmp.outputStream().use { o -> i.copyTo(o) } }
            return Source(name, tmp.length()) {
                object : FilterInputStream(FileInputStream(tmp)) {
                    override fun close() {
                        super.close()
                        tmp.delete()
                    }
                }
            }
        }
        return Source(name, size) {
            ctx.contentResolver.openInputStream(uri) ?: throw FileNotFoundException(name)
        }
    }
}

/** Avvia il servizio all'accensione del telefono, senza aprire l'app. */
class BootReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        if (intent.action == Intent.ACTION_BOOT_COMPLETED || intent.action == Intent.ACTION_MY_PACKAGE_REPLACED) {
            ContextCompat.startForegroundService(context, Intent(context, AirShareService::class.java))
        }
    }
}

/** Servizio in primo piano: tiene AirShare in ascolto anche con lo schermo spento. */
class AirShareService : Service() {
    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        val nm = getSystemService(NotificationManager::class.java)
        nm.createNotificationChannel(
            NotificationChannel("airshare", "AirShare", NotificationManager.IMPORTANCE_LOW),
        )
        val pi = PendingIntent.getActivity(
            this, 0, Intent(this, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE,
        )
        val n: Notification = Notification.Builder(this, "airshare")
            .setContentTitle("AirShare e' in ascolto")
            .setContentText("Pronto a ricevere file sulla rete locale")
            .setSmallIcon(android.R.drawable.stat_sys_download)
            .setContentIntent(pi)
            .setOngoing(true)
            .build()
        if (Build.VERSION.SDK_INT >= 34) {
            startForeground(1, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE)
        } else {
            startForeground(1, n)
        }
        AirShare.start(this)
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int = START_STICKY

    override fun onDestroy() {
        AirShare.stop()
        super.onDestroy()
    }
}
