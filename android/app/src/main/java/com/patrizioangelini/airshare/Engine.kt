package com.patrizioangelini.airshare

import java.io.BufferedInputStream
import java.io.BufferedOutputStream
import java.io.ByteArrayOutputStream
import java.io.EOFException
import java.io.IOException
import java.io.InputStream
import java.io.OutputStream
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.HttpURLConnection
import java.net.Inet4Address
import java.net.InetAddress
import java.net.InetSocketAddress
import java.net.NetworkInterface
import java.net.ServerSocket
import java.net.Socket
import java.net.SocketAddress
import java.net.URL
import java.util.Collections
import java.util.UUID
import java.util.concurrent.CompletableFuture
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import kotlin.concurrent.thread

/*
 * Motore di rete di AirShare: stesso protocollo dell'app Python.
 *   GET  /info            -> {"app":"airshare","name":...,"port":...}
 *   POST /offer           -> il mittente chiede il permesso (JSON name/size/sender), risposta {"ok":true,"token":...}
 *   PUT  /upload/<token>  -> il mittente manda i byte del file (Content-Length)
 *   UDP broadcast sulla porta 53318 per farsi trovare (JSON app/v/id/name/port)
 * Nessuna dipendenza Android: si puo' testare anche su un normale PC.
 */

const val DEFAULT_PORT = 53317
const val DEFAULT_BEACON_PORT = 53318

enum class Direction { IN, OUT }

data class Peer(val name: String, val ip: String, val port: Int, val source: String)

class Transfer(val direction: Direction, val name: String, val size: Long, val peer: String) {
    val id: String = UUID.randomUUID().toString().take(8)
    @Volatile var done: Long = 0
    @Volatile var status: String = ""
    @Volatile var active: Boolean = true
    @Volatile var ok: Boolean = false
    @Volatile internal var lastNotify: Long = 0
    @Volatile var cancelled: Boolean = false
    @Volatile internal var abort: (() -> Unit)? = null // sblocca una connessione ferma
}

/** Dove finisce un file ricevuto (su Android: la cartella Download tramite MediaStore). */
interface Sink {
    val out: OutputStream
    /** Chiude e rende visibile il file; ritorna una descrizione del percorso. */
    fun commit(): String
    fun abort()
}

interface Storage {
    fun create(name: String): Sink
}

/** Un file da inviare. */
class Source(val name: String, val size: Long, val kind: String = "file", val open: () -> InputStream)

/** Richiesta di ricezione in attesa che l'utente accetti o rifiuti. */
class AcceptRequest(val transfer: Transfer) {
    internal val future = CompletableFuture<Boolean>()
    @Volatile var onFinished: (() -> Unit)? = null

    fun accept() = finish(true)
    fun reject() = finish(false)

    internal fun finish(value: Boolean) {
        if (future.complete(value)) onFinished?.invoke()
    }
}

class Engine(
    val deviceName: String,
    private val storage: Storage,
    private val onAccept: (AcceptRequest) -> Unit,
    private val onTransfer: (Transfer) -> Unit,
    private val onPeers: (List<Peer>) -> Unit,
    val port: Int = DEFAULT_PORT,
    val beaconPort: Int = DEFAULT_BEACON_PORT,
    private val beaconTargets: (() -> List<Pair<String, Int>>)? = null,
) {
    val instanceId: String = UUID.randomUUID().toString().take(8)

    private val peers = ConcurrentHashMap<String, Peer>()
    private val beaconSeen = ConcurrentHashMap<String, Long>()
    private val pending = ConcurrentHashMap<String, Transfer>()
    private val pool = Executors.newCachedThreadPool()
    private val live = ConcurrentHashMap<String, Transfer>() // trasferimenti annullabili

    @Volatile private var running = false
    private var server: ServerSocket? = null
    private var beacon: DatagramSocket? = null

    // ------------------------------------------------------------ avvio / stop
    fun start() {
        if (running) return
        running = true
        val ss = ServerSocket()
        ss.reuseAddress = true
        ss.bind(InetSocketAddress(port))
        server = ss
        thread(isDaemon = true, name = "airshare-http") {
            while (running) {
                try {
                    val s = ss.accept()
                    pool.execute { handle(s) }
                } catch (e: IOException) {
                    if (!running) break
                }
            }
        }
        try {
            startBeacon()
        } catch (e: Exception) {
            // il broadcast e' un extra: senza si usa "Aggiungi con IP"
        }
    }

    fun stop() {
        running = false
        try { server?.close() } catch (e: Exception) {}
        try { beacon?.close() } catch (e: Exception) {}
        server = null
        beacon = null
        pool.shutdownNow()
    }

    /** Annulla un invio o una ricezione in corso (non bloccare il thread della UI: chiude connessioni). */
    fun cancel(id: String) {
        val t = live[id] ?: return
        t.cancelled = true
        try { t.abort?.invoke() } catch (e: Exception) {}
    }

    fun currentPeers(): List<Peer> = peers.values.sortedBy { it.name }

    // ------------------------------------------------------------ scoperta (beacon UDP)
    private fun startBeacon() {
        val s = DatagramSocket(null as SocketAddress?)
        s.reuseAddress = true
        s.broadcast = true
        s.bind(InetSocketAddress(beaconPort))
        beacon = s

        thread(isDaemon = true, name = "airshare-beacon-rx") {
            val buf = ByteArray(4096)
            while (running) {
                try {
                    val p = DatagramPacket(buf, buf.size)
                    s.receive(p)
                    val ip = p.address?.hostAddress ?: continue
                    onBeacon(String(p.data, 0, p.length, Charsets.UTF_8), ip)
                } catch (e: IOException) {
                    if (!running) break
                }
            }
        }
        thread(isDaemon = true, name = "airshare-beacon-tx") {
            while (running) {
                try {
                    val msg = Json.obj(
                        "app" to "airshare", "v" to 1, "id" to instanceId,
                        "name" to deviceName, "port" to port,
                    ).toByteArray(Charsets.UTF_8)
                    for ((host, bport) in (beaconTargets?.invoke() ?: defaultTargets())) {
                        try {
                            s.send(DatagramPacket(msg, msg.size, InetAddress.getByName(host), bport))
                        } catch (e: Exception) {}
                    }
                    expireBeaconPeers()
                    Thread.sleep(2000)
                } catch (e: InterruptedException) {
                    break
                } catch (e: Exception) {
                    if (!running) break
                }
            }
        }
    }

    private fun defaultTargets(): List<Pair<String, Int>> {
        val set = linkedSetOf("255.255.255.255")
        try {
            val nis = NetworkInterface.getNetworkInterfaces()
            if (nis != null) {
                for (ni in Collections.list(nis)) {
                    if (!ni.isUp || ni.isLoopback) continue
                    for (ia in ni.interfaceAddresses) {
                        val b = ia.broadcast?.hostAddress
                        if (b != null) set.add(b)
                    }
                }
            }
        } catch (e: Exception) {}
        return set.map { it to beaconPort }
    }

    private fun onBeacon(text: String, ip: String) {
        if (ip.contains(':')) return // solo IPv4
        val m = try { Json.parseObject(text) } catch (e: Exception) { return }
        if (m["app"] != "airshare" || m["id"] == instanceId) return
        val name = ((m["name"] as? String)?.trim()?.take(60)).let { if (it.isNullOrEmpty()) ip else it }
        val p = (m["port"] as? Number)?.toInt() ?: DEFAULT_PORT
        beaconSeen[name] = System.currentTimeMillis()
        val ex = peers[name]
        if (ex == null || (ex.source == "beacon" && (ex.ip != ip || ex.port != p))) {
            peers[name] = Peer(name, ip, p, "beacon")
            onPeers(currentPeers())
        }
    }

    private fun expireBeaconPeers() {
        val now = System.currentTimeMillis()
        var changed = false
        for ((name, seen) in beaconSeen.entries.toList()) {
            if (now - seen > 8000) {
                beaconSeen.remove(name)
                val p = peers[name]
                if (p != null && p.source == "beacon") {
                    peers.remove(name)
                    changed = true
                }
            }
        }
        if (changed) onPeers(currentPeers())
    }

    /** Aggiunta manuale con IP (bloccante: chiamala da un thread in background). */
    fun addManual(host: String, port: Int = DEFAULT_PORT): Boolean {
        val h = host.trim()
        if (!Regex("""^\d{1,3}(\.\d{1,3}){3}$""").matches(h)) return false
        return try {
            val c = URL("http://$h:$port/info").openConnection() as HttpURLConnection
            c.connectTimeout = 4000
            c.readTimeout = 4000
            if (c.responseCode != 200) return false
            val m = Json.parseObject(String(c.inputStream.readBytes(), Charsets.UTF_8))
            c.disconnect()
            if (m["app"] != "airshare") return false
            val name = ((m["name"] as? String)?.trim()?.take(60)).let { if (it.isNullOrEmpty()) h else it }
            peers[name] = Peer(name, h, (m["port"] as? Number)?.toInt() ?: port, "manual")
            onPeers(currentPeers())
            true
        } catch (e: Exception) {
            false
        }
    }

    // ------------------------------------------------------------ server HTTP
    private fun handle(sock: Socket) {
        sock.use { s ->
            try {
                s.soTimeout = 300_000
                val inp = BufferedInputStream(s.getInputStream(), 65536)
                val out = BufferedOutputStream(s.getOutputStream())
                val line = readLine(inp) ?: return
                val parts = line.split(" ")
                if (parts.size < 2) return
                val method = parts[0]
                val path = parts[1].substringBefore('?')
                val headers = HashMap<String, String>()
                while (true) {
                    val h = readLine(inp) ?: return
                    if (h.isEmpty()) break
                    val i = h.indexOf(':')
                    if (i > 0) headers[h.substring(0, i).trim().lowercase()] = h.substring(i + 1).trim()
                }
                if (headers["expect"]?.lowercase() == "100-continue") {
                    out.write("HTTP/1.1 100 Continue\r\n\r\n".toByteArray())
                    out.flush()
                }
                when {
                    method == "GET" && path == "/info" ->
                        reply(out, 200, Json.obj("app" to "airshare", "name" to deviceName, "port" to port))
                    method == "POST" && path == "/offer" -> handleOffer(inp, headers, out)
                    method == "PUT" && path.startsWith("/upload/") -> {
                        s.soTimeout = 60_000 // mittente sparito: chiudo ed elimino il file a meta'
                        handleUpload(path.removePrefix("/upload/"), inp, headers, out, s)
                    }
                    else -> reply(out, 404, Json.obj("ok" to false))
                }
            } catch (e: Exception) {
                // connessione chiusa o richiesta malformata: niente da fare
            }
        }
    }

    private fun handleOffer(inp: InputStream, headers: Map<String, String>, out: OutputStream) {
        val body = ByteArrayOutputStream()
        forEachBodyChunk(inp, headers) { b, n ->
            body.write(b, 0, n)
            if (body.size() > 65536) throw IOException("richiesta troppo grande")
        }
        val m = try {
            Json.parseObject(String(body.toByteArray(), Charsets.UTF_8))
        } catch (e: Exception) {
            reply(out, 400, Json.obj("ok" to false, "error" to "richiesta non valida"))
            return
        }
        val t = Transfer(
            Direction.IN,
            safeName((m["name"] as? String) ?: "file"),
            (m["size"] as? Number)?.toLong() ?: 0L,
            ((m["sender"] as? String) ?: "sconosciuto").take(60),
        )
        t.status = "Richiesta in arrivo..."
        notify(t, true)

        val req = AcceptRequest(t)
        onAccept(req)
        val accepted = try {
            req.future.get(90, TimeUnit.SECONDS)
        } catch (e: Exception) {
            false
        }
        req.finish(false) // se era scaduta, chiude anche il dialogo dell'utente

        if (!accepted) {
            t.status = "Rifiutato"
            t.active = false
            notify(t, true)
            reply(out, 403, Json.obj("ok" to false, "error" to "rifiutato"))
            return
        }
        val token = UUID.randomUUID().toString().replace("-", "")
        pending[token] = t
        t.status = "In attesa del file..."
        notify(t, true)
        reply(out, 200, Json.obj("ok" to true, "token" to token))
    }

    private fun handleUpload(
        token: String, inp: InputStream, headers: Map<String, String>, out: OutputStream, sock: Socket,
    ) {
        val t = pending.remove(token)
        if (t == null) {
            reply(out, 404, Json.obj("ok" to false, "error" to "token non valido"))
            return
        }
        t.status = "Ricezione..."
        t.abort = { sock.close() }
        live[t.id] = t
        notify(t, true)
        var sink: Sink? = null
        try {
            sink = storage.create(t.name)
            val os = sink.out
            forEachBodyChunk(inp, headers) { b, n ->
                if (t.cancelled) throw IOException("annullato")
                os.write(b, 0, n)
                t.done += n
                notify(t)
            }
            os.flush()
            if (t.cancelled || (t.size > 0 && t.done != t.size)) throw IOException("file incompleto")
            val where = sink.commit()
            t.ok = true
            t.active = false
            t.status = "Salvato in $where"
            notify(t, true)
            reply(out, 200, Json.obj("ok" to true))
        } catch (e: Exception) {
            try { sink?.abort() } catch (x: Exception) {}
            t.active = false
            t.status = if (t.cancelled) "Annullato" else "Errore: ${e.message ?: e.javaClass.simpleName}"
            notify(t, true)
            try { reply(out, 500, Json.obj("ok" to false, "error" to (e.message ?: "errore"))) } catch (x: Exception) {}
        } finally {
            live.remove(t.id)
        }
    }

    private fun reply(out: OutputStream, status: Int, json: String) {
        val reason = when (status) {
            200 -> "OK"; 400 -> "Bad Request"; 403 -> "Forbidden"; 404 -> "Not Found"; else -> "Error"
        }
        val body = json.toByteArray(Charsets.UTF_8)
        out.write(
            ("HTTP/1.1 $status $reason\r\nContent-Type: application/json\r\n" +
                "Content-Length: ${body.size}\r\nConnection: close\r\n\r\n").toByteArray(Charsets.ISO_8859_1),
        )
        out.write(body)
        out.flush()
    }

    // ------------------------------------------------------------ invio
    /** Invia un file a un dispositivo. Bloccante: chiamala da un thread in background. */
    fun send(peer: Peer, src: Source, batch: String = "") {
        val t = Transfer(Direction.OUT, src.name, src.size, peer.name)
        t.status = "In attesa che il destinatario accetti..."
        notify(t, true)
        val base = "http://${peer.ip}:${peer.port}"
        live[t.id] = t
        try {
            val c = URL("$base/offer").openConnection() as HttpURLConnection
            c.requestMethod = "POST"
            c.doOutput = true
            c.connectTimeout = 5000
            c.readTimeout = 120_000
            c.setRequestProperty("Content-Type", "application/json")
            val body = Json.obj(
                "name" to src.name, "size" to src.size, "sender" to deviceName,
                "kind" to src.kind, "batch" to batch,
            )
                .toByteArray(Charsets.UTF_8)
            c.setFixedLengthStreamingMode(body.size)
            c.outputStream.use { it.write(body) }
            if (c.responseCode != 200) {
                c.disconnect()
                t.status = "Rifiutato dal destinatario"
                return
            }
            val token = Json.parseObject(String(c.inputStream.readBytes(), Charsets.UTF_8))["token"] as? String
            c.disconnect()
            if (token == null) {
                t.status = "Risposta non valida dal destinatario"
                return
            }

            t.status = "Invio..."
            notify(t, true)
            val u = URL("$base/upload/$token").openConnection() as HttpURLConnection
            u.requestMethod = "PUT"
            u.doOutput = true
            u.connectTimeout = 5000
            u.readTimeout = 300_000
            u.setFixedLengthStreamingMode(src.size)
            t.abort = { u.disconnect() }
            u.outputStream.use { os ->
                src.open().use { ins ->
                    val buf = ByteArray(64 * 1024)
                    while (true) {
                        val n = ins.read(buf)
                        if (n < 0) break
                        if (t.cancelled) throw IOException("annullato")
                        os.write(buf, 0, n)
                        t.done += n
                        notify(t)
                    }
                }
            }
            if (u.responseCode == 200) {
                t.ok = true
                t.status = "Inviato"
            } else {
                t.status = "Errore dal destinatario (${u.responseCode})"
            }
            u.disconnect()
        } catch (e: java.net.SocketTimeoutException) {
            t.status = "Nessuna risposta dal destinatario"
        } catch (e: Exception) {
            t.status = "Errore: ${e.message ?: e.javaClass.simpleName}"
        } finally {
            if (t.cancelled && !t.ok) t.status = "Annullato"
            live.remove(t.id)
            t.active = false
            notify(t, true)
        }
    }

    private fun notify(t: Transfer, force: Boolean = false) {
        val now = System.currentTimeMillis()
        if (force || now - t.lastNotify > 100) {
            t.lastNotify = now
            onTransfer(t)
        }
    }

    companion object {
        fun safeName(name: String): String {
            var n = name.substringAfterLast('/').substringAfterLast('\\')
            n = n.replace(Regex("""[<>:"/\\|?*\u0000-\u001f]"""), "_").trim(' ', '.')
            return if (n.isEmpty()) "file" else n
        }

        fun localIps(): List<String> = try {
            val nis = NetworkInterface.getNetworkInterfaces()
            if (nis == null) emptyList() else Collections.list(nis)
                .filter { it.isUp && !it.isLoopback }
                .flatMap { Collections.list(it.inetAddresses) }
                .filterIsInstance<Inet4Address>()
                .map { it.hostAddress ?: "" }
                .filter { it.isNotEmpty() && !it.startsWith("169.254.") }
        } catch (e: Exception) {
            emptyList()
        }

        // ---- lettura HTTP minimale
        private fun readLine(inp: InputStream): String? {
            val sb = StringBuilder()
            while (true) {
                val b = inp.read()
                if (b < 0) return if (sb.isEmpty()) null else sb.toString()
                if (b == '\n'.code) break
                if (b != '\r'.code) sb.append(b.toChar())
                if (sb.length > 16384) throw IOException("riga troppo lunga")
            }
            return sb.toString()
        }

        private fun readExactly(inp: InputStream, buf: ByteArray, n: Int) {
            var off = 0
            while (off < n) {
                val r = inp.read(buf, off, n - off)
                if (r < 0) throw EOFException("connessione interrotta")
                off += r
            }
        }

        /** Legge il corpo della richiesta (Content-Length oppure chunked) a pezzi. */
        private fun forEachBodyChunk(inp: InputStream, headers: Map<String, String>, sink: (ByteArray, Int) -> Unit) {
            val buf = ByteArray(64 * 1024)
            val te = headers["transfer-encoding"]?.lowercase() ?: ""
            if (te.contains("chunked")) {
                while (true) {
                    val sizeLine = readLine(inp) ?: throw EOFException("chunk mancante")
                    val size = sizeLine.substringBefore(';').trim().toLong(16)
                    if (size == 0L) {
                        while (true) { // trailer fino alla riga vuota
                            val l = readLine(inp) ?: break
                            if (l.isEmpty()) break
                        }
                        return
                    }
                    var left = size
                    while (left > 0) {
                        val n = minOf(left, buf.size.toLong()).toInt()
                        readExactly(inp, buf, n)
                        sink(buf, n)
                        left -= n
                    }
                    readLine(inp) // CRLF dopo il chunk
                }
            } else {
                var left = headers["content-length"]?.toLongOrNull() ?: 0L
                while (left > 0) {
                    val n = minOf(left, buf.size.toLong()).toInt()
                    readExactly(inp, buf, n)
                    sink(buf, n)
                    left -= n
                }
            }
        }
    }
}

/** JSON minimale (oggetti piatti): evita dipendenze e funziona uguale su PC e Android. */
object Json {
    fun quote(s: String): String {
        val sb = StringBuilder("\"")
        for (c in s) {
            when {
                c == '"' -> sb.append("\\\"")
                c == '\\' -> sb.append("\\\\")
                c == '\n' -> sb.append("\\n")
                c == '\r' -> sb.append("\\r")
                c == '\t' -> sb.append("\\t")
                c < ' ' -> sb.append(String.format("\\u%04x", c.code))
                else -> sb.append(c)
            }
        }
        return sb.append('"').toString()
    }

    fun obj(vararg pairs: Pair<String, Any?>): String =
        pairs.joinToString(",", "{", "}") { (k, v) ->
            quote(k) + ":" + when (v) {
                null -> "null"
                is String -> quote(v)
                is Boolean, is Number -> v.toString()
                else -> quote(v.toString())
            }
        }

    fun parseObject(text: String): Map<String, Any?> {
        val p = Parser(text)
        val m = p.parseObject()
        p.ws()
        if (p.i != text.length) throw IllegalArgumentException("testo dopo il JSON")
        return m
    }

    private class Parser(val s: String) {
        var i = 0

        fun ws() { while (i < s.length && s[i].isWhitespace()) i++ }
        fun peek(): Char = if (i < s.length) s[i] else '\u0000'
        fun expect(c: Char) {
            ws()
            if (peek() != c) throw IllegalArgumentException("atteso '$c' alla posizione $i")
            i++
        }

        fun parseObject(): Map<String, Any?> {
            val m = LinkedHashMap<String, Any?>()
            expect('{')
            ws()
            if (peek() == '}') { i++; return m }
            while (true) {
                ws()
                val k = parseString()
                expect(':')
                m[k] = parseValue()
                ws()
                if (peek() == ',') { i++; continue }
                expect('}')
                return m
            }
        }

        fun parseArray(): List<Any?> {
            val l = ArrayList<Any?>()
            expect('[')
            ws()
            if (peek() == ']') { i++; return l }
            while (true) {
                l.add(parseValue())
                ws()
                if (peek() == ',') { i++; continue }
                expect(']')
                return l
            }
        }

        fun parseValue(): Any? {
            ws()
            return when (peek()) {
                '"' -> parseString()
                '{' -> parseObject()
                '[' -> parseArray()
                't' -> literal("true", true)
                'f' -> literal("false", false)
                'n' -> literal("null", null)
                else -> parseNumber()
            }
        }

        fun literal(word: String, value: Any?): Any? {
            if (!s.startsWith(word, i)) throw IllegalArgumentException("valore non valido alla posizione $i")
            i += word.length
            return value
        }

        fun parseNumber(): Number {
            val start = i
            while (i < s.length && s[i] in "+-0123456789.eE") i++
            val t = s.substring(start, i)
            if (t.isEmpty()) throw IllegalArgumentException("numero atteso alla posizione $start")
            return if (t.contains('.') || t.contains('e') || t.contains('E')) t.toDouble() else t.toLong()
        }

        fun parseString(): String {
            expect('"')
            val sb = StringBuilder()
            while (true) {
                if (i >= s.length) throw IllegalArgumentException("stringa non chiusa")
                val c = s[i++]
                when (c) {
                    '"' -> return sb.toString()
                    '\\' -> {
                        if (i >= s.length) throw IllegalArgumentException("escape incompleto")
                        when (val e = s[i++]) {
                            '"' -> sb.append('"')
                            '\\' -> sb.append('\\')
                            '/' -> sb.append('/')
                            'b' -> sb.append('\b')
                            'f' -> sb.append('\u000c')
                            'n' -> sb.append('\n')
                            'r' -> sb.append('\r')
                            't' -> sb.append('\t')
                            'u' -> {
                                if (i + 4 > s.length) throw IllegalArgumentException("\\u incompleto")
                                sb.append(s.substring(i, i + 4).toInt(16).toChar())
                                i += 4
                            }
                            else -> throw IllegalArgumentException("escape non valido: \\$e")
                        }
                    }
                    else -> sb.append(c)
                }
            }
        }
    }
}
