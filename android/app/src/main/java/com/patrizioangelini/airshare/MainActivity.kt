package com.patrizioangelini.airshare

import android.Manifest
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.PowerManager
import android.provider.Settings
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.SystemBarStyle
import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.PickVisualMediaRequest
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.animation.AnimatedContent
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.animateContentSize
import androidx.compose.animation.core.Animatable
import androidx.compose.animation.core.FastOutSlowInEasing
import androidx.compose.animation.core.LinearEasing
import androidx.compose.animation.core.LinearOutSlowInEasing
import androidx.compose.animation.core.MutableTransitionState
import androidx.compose.animation.core.RepeatMode
import androidx.compose.animation.core.Spring
import androidx.compose.animation.core.StartOffset
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.spring
import androidx.compose.animation.core.tween
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.scaleIn
import androidx.compose.animation.scaleOut
import androidx.compose.animation.slideInHorizontally
import androidx.compose.animation.slideInVertically
import androidx.compose.animation.slideOutHorizontally
import androidx.compose.animation.togetherWith
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.interaction.collectIsPressedAsState
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawingPadding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.automirrored.filled.Send
import androidx.compose.material.icons.filled.Add
import androidx.compose.material.icons.filled.Check
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.KeyboardArrowDown
import androidx.compose.material.icons.filled.KeyboardArrowUp
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material.icons.filled.Settings
import androidx.compose.material.icons.filled.Share
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.shadow
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.LocalContext
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.core.content.ContextCompat
import androidx.core.content.IntentCompat

const val APP_VERSION = "0.3"
val CREDITS = listOf(
    "Ideato e creato da Patrizio Angelini",
    "Sviluppato con l'aiuto di Claude (Anthropic)",
    "Costruito con Kotlin e Jetpack Compose",
)

private val BgTop = Color(0xFF141033)
private val BgBottom = Color(0xFF07111F)
private val Violet = Color(0xFF7C5CFF)
private val Cyan = Color(0xFF22D3EE)
private val Pink = Color(0xFFF472B6)
private val Green = Color(0xFF34D399)
private val Red = Color(0xFFFB7185)
private val Muted = Color(0xFF9AA3C7)
private val CardBg = Color(0x12FFFFFF)
private val CardBorder = Color(0x1FFFFFFF)
private val SheetBg = Color(0xFF1B1840)

private val Colors = darkColorScheme(
    primary = Color(0xFFA995FF),
    onPrimary = Color(0xFF1B1040),
    secondary = Cyan,
    background = BgBottom,
    surface = SheetBg,
    surfaceContainerHigh = SheetBg,
    surfaceContainerLow = SheetBg,
    onSurface = Color(0xFFEDEBFF),
    onBackground = Color(0xFFEDEBFF),
)

fun fmtSize(n: Long): String {
    var size = n.toDouble()
    val units = listOf("B", "KB", "MB", "GB")
    for (u in units) {
        if (size < 1024 || u == "GB") {
            return if (u == "B") "${size.toLong()} B" else String.format("%.1f %s", size, u)
        }
        size /= 1024
    }
    return "$n B"
}

/** Quello che sto per inviare: dei file oppure un testo. */
data class Outgoing(val uris: List<Uri> = emptyList(), val text: String? = null) {
    val label: String
        get() = when {
            text != null -> "Invia il testo a..."
            uris.size == 1 -> "Invia 1 file a..."
            else -> "Invia ${uris.size} file a..."
        }
}

class MainActivity : ComponentActivity() {
    private var shared by mutableStateOf<Outgoing?>(null)

    override fun onCreate(savedInstanceState: Bundle?) {
        enableEdgeToEdge(
            statusBarStyle = SystemBarStyle.dark(android.graphics.Color.TRANSPARENT),
            navigationBarStyle = SystemBarStyle.dark(android.graphics.Color.TRANSPARENT),
        )
        super.onCreate(savedInstanceState)
        AirShare.load(this)
        if (savedInstanceState == null) handleIntent(intent)
        ContextCompat.startForegroundService(this, Intent(this, AirShareService::class.java))
        setContent {
            MaterialTheme(colorScheme = Colors) {
                Surface(modifier = Modifier.fillMaxSize()) {
                    AirShareScreen(shared) { shared = null }
                }
            }
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        handleIntent(intent)
    }

    /** File o testo arrivati dal menu "Condividi" di un'altra app. */
    private fun handleIntent(i: Intent?) {
        if (i == null) return
        when (i.action) {
            Intent.ACTION_SEND -> {
                val uri = IntentCompat.getParcelableExtra(i, Intent.EXTRA_STREAM, Uri::class.java)
                if (uri != null) {
                    shared = Outgoing(listOf(uri))
                } else {
                    val text = i.getCharSequenceExtra(Intent.EXTRA_TEXT)?.toString()
                    if (!text.isNullOrBlank()) shared = Outgoing(text = text)
                }
            }
            Intent.ACTION_SEND_MULTIPLE ->
                IntentCompat.getParcelableArrayListExtra(i, Intent.EXTRA_STREAM, Uri::class.java)
                    ?.let { shared = Outgoing(it.toList()) }
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun AirShareScreen(shared: Outgoing?, onSharedConsumed: () -> Unit) {
    val ctx = LocalContext.current
    var showSettings by remember { mutableStateOf(false) }
    var showSource by remember { mutableStateOf(false) }
    var showAddIp by remember { mutableStateOf(false) }
    var toSend by remember { mutableStateOf<Outgoing?>(null) } // in attesa del destinatario
    var target by remember { mutableStateOf<Peer?>(null) } // dispositivo toccato nella lista

    fun sendTo(p: Peer, what: Outgoing) {
        val text = what.text
        if (text != null) AirShare.sendText(p, text) else AirShare.sendUris(ctx, p, what.uris)
    }

    fun picked(uris: List<Uri>) {
        if (uris.isEmpty()) return
        val p = target
        target = null
        if (p != null) sendTo(p, Outgoing(uris)) else toSend = Outgoing(uris)
    }

    LaunchedEffect(shared) {
        if (shared != null) {
            showSettings = false
            toSend = shared
            onSharedConsumed()
        }
    }

    val gallery = rememberLauncherForActivityResult(ActivityResultContracts.PickMultipleVisualMedia()) { picked(it) }
    val files = rememberLauncherForActivityResult(ActivityResultContracts.OpenMultipleDocuments()) { picked(it) }
    val notifPermission = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { }

    LaunchedEffect(Unit) {
        if (Build.VERSION.SDK_INT >= 33 &&
            ContextCompat.checkSelfPermission(ctx, Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
        ) {
            notifPermission.launch(Manifest.permission.POST_NOTIFICATIONS)
        }
    }

    BackHandler(enabled = showSettings) { showSettings = false }

    Box(Modifier.fillMaxSize().background(Brush.verticalGradient(listOf(BgTop, BgBottom)))) {
        AnimatedContent(
            targetState = showSettings,
            transitionSpec = {
                val dir = if (targetState) 1 else -1
                (slideInHorizontally { it * dir / 3 } + fadeIn()) togetherWith
                    (slideOutHorizontally { -it * dir / 3 } + fadeOut())
            },
            label = "schermata",
        ) { settings ->
            Column(Modifier.fillMaxSize().safeDrawingPadding().padding(horizontal = 16.dp, vertical = 8.dp)) {
                if (settings) {
                    SettingsScreen(onBack = { showSettings = false }, onAddIp = { showAddIp = true })
                } else {
                    MainScreen(
                        onSend = { target = null; showSource = true },
                        onPeer = { target = it; showSource = true },
                        onSettings = { showSettings = true },
                        onAddIp = { showAddIp = true },
                    )
                }
            }
        }
        Celebration(AirShare.celebrations)
    }

    // ---- richiesta di ricezione (solo se attivata nelle impostazioni)
    AirShare.accepts.firstOrNull()?.let { req ->
        AlertDialog(
            onDismissRequest = {},
            title = { Text("File in arrivo") },
            text = { Text("${req.transfer.peer}\n${req.transfer.name}  (${fmtSize(req.transfer.size)})") },
            confirmButton = { Button(onClick = { req.accept() }) { Text("Accetta") } },
            dismissButton = { TextButton(onClick = { req.reject() }) { Text("Rifiuta") } },
        )
    }

    // ---- galleria o esplora file?
    if (showSource) {
        ModalBottomSheet(onDismissRequest = { showSource = false; target = null }) {
            Column(Modifier.padding(start = 16.dp, end = 16.dp, bottom = 24.dp)) {
                Text("Cosa vuoi inviare?", fontSize = 20.sp, fontWeight = FontWeight.Bold)
                Spacer(Modifier.height(12.dp))
                SheetRow("Galleria", "Foto e video", Icons.Default.Share, listOf(Pink, Violet)) {
                    showSource = false
                    gallery.launch(PickVisualMediaRequest(ActivityResultContracts.PickVisualMedia.ImageAndVideo))
                }
                SheetRow("Esplora file", "Qualsiasi file", Icons.Default.Add, listOf(Violet, Cyan)) {
                    showSource = false
                    files.launch(arrayOf("*/*"))
                }
            }
        }
    }

    // ---- a quale dispositivo?
    toSend?.let { what ->
        ModalBottomSheet(onDismissRequest = { toSend = null }) {
            Column(Modifier.padding(start = 16.dp, end = 16.dp, bottom = 24.dp).animateContentSize()) {
                Text(what.label, fontSize = 20.sp, fontWeight = FontWeight.Bold)
                what.text?.let {
                    Text(it, fontSize = 12.sp, color = Muted, maxLines = 2, overflow = TextOverflow.Ellipsis)
                }
                Spacer(Modifier.height(12.dp))
                if (AirShare.peers.isEmpty()) Searching()
                AirShare.peers.forEach { p ->
                    SheetRow(p.name, p.ip, Icons.AutoMirrored.Filled.Send, listOf(Cyan, Violet)) {
                        sendTo(p, what)
                        toSend = null
                    }
                }
            }
        }
    }

    // ---- aggiungi con IP
    if (showAddIp) {
        var ip by remember { mutableStateOf("") }
        AlertDialog(
            onDismissRequest = { showAddIp = false },
            title = { Text("Aggiungi con IP") },
            text = {
                Column {
                    Text("L'IP lo trovi in alto nella schermata principale dell'altro dispositivo.", fontSize = 12.sp)
                    Spacer(Modifier.height(8.dp))
                    OutlinedTextField(
                        value = ip,
                        onValueChange = { ip = it },
                        label = { Text("Indirizzo IP (es. 192.168.1.20)") },
                        singleLine = true,
                    )
                }
            },
            confirmButton = {
                TextButton(onClick = {
                    val value = ip
                    showAddIp = false
                    AirShare.addManual(value) { ok ->
                        Toast.makeText(
                            ctx,
                            if (ok) "Dispositivo aggiunto!" else "Nessun AirShare trovato a quell'indirizzo",
                            Toast.LENGTH_LONG,
                        ).show()
                    }
                }) { Text("Aggiungi") }
            },
            dismissButton = { TextButton(onClick = { showAddIp = false }) { Text("Annulla") } },
        )
    }
}

// ---------------------------------------------------------------- pezzi grafici

private fun Modifier.glass() = clip(RoundedCornerShape(20.dp))
    .background(CardBg)
    .border(1.dp, CardBorder, RoundedCornerShape(20.dp))

/** Fa entrare il contenuto scivolando dal basso. */
@Composable
private fun Appear(content: @Composable () -> Unit) {
    val state = remember { MutableTransitionState(false).apply { targetState = true } }
    AnimatedVisibility(state, enter = fadeIn(tween(350)) + slideInVertically(tween(400)) { it / 2 }) { content() }
}

@Composable
private fun Badge(colors: List<Color>, size: Int = 44, content: @Composable () -> Unit) {
    Box(
        Modifier.size(size.dp).clip(CircleShape).background(Brush.linearGradient(colors)),
        contentAlignment = Alignment.Center,
    ) { content() }
}

@Composable
private fun SheetRow(title: String, subtitle: String, icon: ImageVector, colors: List<Color>, onClick: () -> Unit) {
    Appear {
        Row(
            Modifier.fillMaxWidth().padding(vertical = 5.dp).glass().clickable(onClick = onClick).padding(12.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Badge(colors) { Icon(icon, contentDescription = null, tint = Color.White) }
            Spacer(Modifier.width(12.dp))
            Column {
                Text(title, fontWeight = FontWeight.Bold)
                Text(subtitle, fontSize = 12.sp, color = Muted)
            }
        }
    }
}

@Composable
private fun Searching() {
    Row(Modifier.padding(vertical = 10.dp), verticalAlignment = Alignment.CenterVertically) {
        CircularProgressIndicator(Modifier.size(16.dp), color = Cyan, strokeWidth = 2.dp)
        Spacer(Modifier.width(10.dp))
        Text("Cerco altri dispositivi con AirShare aperto...", color = Muted, fontSize = 13.sp)
    }
}

/** Il grande pulsante di invio con gli anelli "radar" che pulsano. */
@Composable
private fun Radar(onClick: () -> Unit) {
    val pulse = rememberInfiniteTransition(label = "radar")
    val interaction = remember { MutableInteractionSource() }
    val pressed by interaction.collectIsPressedAsState()
    val press by animateFloatAsState(
        if (pressed) 0.9f else 1f,
        spring(dampingRatio = Spring.DampingRatioMediumBouncy),
        label = "premuto",
    )
    Box(Modifier.fillMaxWidth().height(230.dp), contentAlignment = Alignment.Center) {
        repeat(3) { i ->
            val p by pulse.animateFloat(
                initialValue = 0f,
                targetValue = 1f,
                animationSpec = infiniteRepeatable(
                    tween(2400, easing = LinearOutSlowInEasing),
                    RepeatMode.Restart,
                    StartOffset(i * 800),
                ),
                label = "anello$i",
            )
            Box(
                Modifier.size(128.dp)
                    .graphicsLayer {
                        scaleX = 1f + p * 0.75f
                        scaleY = 1f + p * 0.75f
                        alpha = if (p == 0f) 0f else (1f - p) * 0.8f
                    }
                    .border(2.dp, if (i % 2 == 0) Violet else Cyan, CircleShape),
            )
        }
        Box(
            Modifier.size(136.dp)
                .graphicsLayer { scaleX = press; scaleY = press }
                .shadow(24.dp, CircleShape, ambientColor = Violet, spotColor = Violet)
                .clip(CircleShape)
                .background(Brush.linearGradient(listOf(Violet, Cyan)))
                .clickable(interactionSource = interaction, indication = null, onClick = onClick),
            contentAlignment = Alignment.Center,
        ) {
            Column(horizontalAlignment = Alignment.CenterHorizontally) {
                Icon(Icons.AutoMirrored.Filled.Send, contentDescription = null, tint = Color.White, modifier = Modifier.size(40.dp))
                Text("Invia file", color = Color.White, fontWeight = FontWeight.Bold)
            }
        }
    }
}

/** La grande spunta verde che compare quando un trasferimento riesce. */
@Composable
private fun Celebration(count: Int) {
    var seen by remember { mutableIntStateOf(count) }
    val scale = remember { Animatable(0f) }
    val ring = remember { Animatable(0f) }
    var alpha by remember { mutableFloatStateOf(0f) }
    LaunchedEffect(count) {
        if (count == seen) return@LaunchedEffect
        seen = count
        alpha = 1f
        scale.snapTo(0f)
        ring.snapTo(0f)
        scale.animateTo(1f, spring(dampingRatio = 0.45f, stiffness = Spring.StiffnessMediumLow))
        ring.animateTo(1f, tween(600, easing = FastOutSlowInEasing))
        Animatable(1f).animateTo(0f, tween(250, easing = LinearEasing)) { alpha = value }
    }
    if (alpha > 0f) {
        Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
            Box(
                Modifier.size(150.dp)
                    .graphicsLayer {
                        scaleX = 0.8f + ring.value
                        scaleY = 0.8f + ring.value
                        this.alpha = (1f - ring.value) * alpha
                    }
                    .border(3.dp, Green, CircleShape),
            )
            Box(
                Modifier.size(120.dp)
                    .graphicsLayer {
                        scaleX = scale.value
                        scaleY = scale.value
                        this.alpha = alpha
                    }
                    .clip(CircleShape)
                    .background(Brush.linearGradient(listOf(Green, Cyan))),
                contentAlignment = Alignment.Center,
            ) {
                Icon(Icons.Default.Check, contentDescription = "Fatto", tint = Color.White, modifier = Modifier.size(68.dp))
            }
        }
    }
}

// ---------------------------------------------------------------- schermate

@Composable
fun ColumnScope.MainScreen(onSend: () -> Unit, onPeer: (Peer) -> Unit, onSettings: () -> Unit, onAddIp: () -> Unit) {
    var turns by remember { mutableIntStateOf(0) }
    val rotation by animateFloatAsState(turns * 360f, tween(700), label = "aggiorna")

    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
        Badge(listOf(Violet, Cyan)) { Icon(Icons.Default.Share, contentDescription = null, tint = Color.White) }
        Spacer(Modifier.width(10.dp))
        Column(Modifier.weight(1f)) {
            Text("AirShare", fontSize = 24.sp, fontWeight = FontWeight.Bold)
            Text(
                "${AirShare.deviceName} · ${AirShare.ips.joinToString(", ")}",
                fontSize = 11.sp, color = Muted, maxLines = 1, overflow = TextOverflow.Ellipsis,
            )
        }
        IconButton(onClick = onAddIp) { Icon(Icons.Default.Add, contentDescription = "Aggiungi con IP") }
        IconButton(onClick = { turns++; AirShare.refreshIps() }) {
            Icon(Icons.Default.Refresh, contentDescription = "Aggiorna", modifier = Modifier.graphicsLayer { rotationZ = rotation })
        }
        IconButton(onClick = onSettings) { Icon(Icons.Default.Settings, contentDescription = "Impostazioni") }
    }
    AirShare.error?.let { Text(it, color = Red, fontSize = 12.sp) }

    LazyColumn(Modifier.weight(1f).fillMaxWidth()) {
        item(key = "radar") { Radar(onSend) }
        item(key = "titolo-dispositivi") { Section("Dispositivi vicini") }
        if (AirShare.peers.isEmpty()) {
            item(key = "cerco") { Searching() }
        } else {
            items(AirShare.peers, key = { "peer-${it.name}" }) { p ->
                Box(Modifier.animateItem()) {
                    SheetRow(p.name, p.ip, Icons.AutoMirrored.Filled.Send, listOf(Cyan, Violet)) { onPeer(p) }
                }
            }
        }
        item(key = "titolo-trasferimenti") { Section("Trasferimenti") }
        if (AirShare.transfers.isEmpty()) {
            item(key = "vuoto") {
                Text("Ancora niente. I file inviati e ricevuti compaiono qui.", fontSize = 12.sp, color = Muted)
            }
        }
        items(AirShare.transfers, key = { it.id }) {
            Box(Modifier.animateItem()) { Appear { TransferCard(it) } }
        }
    }
}

@Composable
private fun Section(title: String) {
    Text(
        title.uppercase(),
        fontSize = 11.sp, fontWeight = FontWeight.Bold, color = Muted,
        modifier = Modifier.padding(top = 14.dp, bottom = 6.dp),
    )
}

@Composable
fun TransferCard(t: TransferView) {
    val state = if (t.active) 0 else if (t.ok) 1 else 2
    val out = t.direction == Direction.OUT
    Column(Modifier.fillMaxWidth().padding(vertical = 5.dp).glass().animateContentSize().padding(12.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            AnimatedContent(
                targetState = state,
                transitionSpec = {
                    (scaleIn(spring(dampingRatio = 0.45f)) + fadeIn()) togetherWith (scaleOut() + fadeOut())
                },
                label = "stato",
            ) { s ->
                when (s) {
                    0 -> Badge(if (out) listOf(Violet, Cyan) else listOf(Pink, Violet)) {
                        Icon(
                            if (out) Icons.Default.KeyboardArrowUp else Icons.Default.KeyboardArrowDown,
                            contentDescription = null, tint = Color.White,
                        )
                    }
                    1 -> Badge(listOf(Green, Green)) { Icon(Icons.Default.Check, contentDescription = "Fatto", tint = Color.White) }
                    else -> Badge(listOf(Red, Red)) { Icon(Icons.Default.Close, contentDescription = "Errore", tint = Color.White) }
                }
            }
            Spacer(Modifier.width(12.dp))
            Column(Modifier.weight(1f)) {
                Text("${t.name}  (${fmtSize(t.size)})", fontWeight = FontWeight.Bold, maxLines = 2, overflow = TextOverflow.Ellipsis)
                Text("${if (out) "A" else "Da"} ${t.peer} · ${t.status}", fontSize = 12.sp, color = Muted)
            }
            if (t.active && (t.status == "Invio..." || t.status == "Ricezione...")) {
                IconButton(onClick = { AirShare.cancel(t.id) }) {
                    Icon(Icons.Default.Close, contentDescription = "Annulla", tint = Red)
                }
            }
        }
        if (t.active) {
            Spacer(Modifier.height(10.dp))
            val inProgress = t.size > 0 && (t.status == "Invio..." || t.status == "Ricezione...")
            if (inProgress) {
                val progress by animateFloatAsState((t.done.toFloat() / t.size).coerceIn(0f, 1f), label = "avanzamento")
                LinearProgressIndicator(progress = { progress }, modifier = Modifier.fillMaxWidth(), color = Cyan)
            } else {
                LinearProgressIndicator(modifier = Modifier.fillMaxWidth(), color = Cyan)
            }
        }
    }
}

@Composable
private fun SettingSwitch(title: String, subtitle: String, checked: Boolean, onChange: (Boolean) -> Unit) {
    Row(verticalAlignment = Alignment.CenterVertically) {
        Column(Modifier.weight(1f)) {
            Text(title, fontWeight = FontWeight.Bold)
            Text(subtitle, fontSize = 12.sp, color = Muted)
        }
        Spacer(Modifier.width(12.dp))
        Switch(checked = checked, onCheckedChange = onChange)
    }
}

@Composable
private fun Panel(content: @Composable ColumnScope.() -> Unit) {
    Column(
        Modifier.fillMaxWidth().glass().padding(14.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
        content = content,
    )
}

/** Android puo' addormentare l'app a schermo spento: qui le si puo' dare il permesso di restare sveglia. */
@Composable
private fun AlwaysOn() {
    val ctx = LocalContext.current
    fun allowed() = ctx.getSystemService(PowerManager::class.java).isIgnoringBatteryOptimizations(ctx.packageName)
    var ok by remember { mutableStateOf(allowed()) }
    val owner = LocalLifecycleOwner.current
    DisposableEffect(owner) {
        val observer = LifecycleEventObserver { _, event -> if (event == Lifecycle.Event.ON_RESUME) ok = allowed() }
        owner.lifecycle.addObserver(observer)
        onDispose { owner.lifecycle.removeObserver(observer) }
    }
    Panel {
        Text("Il PC vede il telefono anche ad app chiusa, e AirShare riparte dopo il riavvio.", fontSize = 12.sp, color = Muted)
        if (ok) {
            Text("Batteria: nessuna limitazione ✓", color = Green, fontWeight = FontWeight.Bold)
        } else {
            Button(onClick = {
                ctx.startActivity(
                    Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS, Uri.parse("package:${ctx.packageName}")),
                )
            }) { Text("Non addormentare AirShare") }
        }
    }
}

@Composable
fun ColumnScope.SettingsScreen(onBack: () -> Unit, onAddIp: () -> Unit) {
    Row(verticalAlignment = Alignment.CenterVertically) {
        IconButton(onClick = onBack) { Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = "Indietro") }
        Text("Impostazioni", fontSize = 24.sp, fontWeight = FontWeight.Bold)
    }
    Column(Modifier.weight(1f).verticalScroll(rememberScrollState())) {
        Section("Ricezione")
        Panel {
            SettingSwitch(
                "Chiedi prima di accettare",
                "Se è spento, i file arrivano subito senza domande",
                AirShare.askBeforeReceive,
                AirShare::updateAskBeforeReceive,
            )
            SettingSwitch("Suoni", "Quando invii o ricevi qualcosa", AirShare.soundsOn, AirShare::updateSounds)
        }
        Section("Sempre attivo")
        AlwaysOn()
        Section("Cartella di ricezione")
        Panel { Text("Download/AirShare") }
        Section("Dispositivi")
        Panel {
            Text("Utile se i dispositivi non si trovano da soli.", fontSize = 12.sp, color = Muted)
            Button(onClick = onAddIp) { Text("Aggiungi con IP") }
        }
        Section("Informazioni")
        Panel {
            Text("AirShare v$APP_VERSION", fontWeight = FontWeight.Bold)
            CREDITS.forEach { Text(it, fontSize = 12.sp, color = Muted, textAlign = TextAlign.Start) }
        }
        Spacer(Modifier.height(16.dp))
    }
}
