"""
AirShare - app grafica per trasferire file in rete locale (stile Quick Share / AirDrop).
Nessun server centrale: ogni dispositivo si annuncia con mDNS e riceve i file direttamente.

Requisiti:  pip install flet-desktop aiohttp zeroconf
Avvio:      python airshare_app.py   (oppure doppio clic su AirShare.bat)
"""
import asyncio
import inspect
import ipaddress
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Awaitable, Callable, Optional

import aiohttp
import flet as ft
import ifaddr
from aiohttp import web
from zeroconf import IPVersion, ServiceInfo, ServiceStateChange
from zeroconf.asyncio import AsyncServiceBrowser, AsyncServiceInfo, AsyncZeroconf

import windows_extra

# ----------------------------------------------------------------- CONFIG
APP_NAME = "AirShare"
APP_VERSION = "0.3"
CREDITS = [
    "Ideato e creato da Patrizio Angelini",
    "Sviluppato con l'aiuto di Claude (Anthropic)",
    "Costruito con Python, Flet, aiohttp e zeroconf",
]

PORT = 53317
BEACON_PORT = 53318
SERVICE = "_airshare._tcp.local."
CHUNK = 1024 * 1024
IDLE_TIMEOUT = 60  # secondi senza ricevere nulla: il mittente e' sparito


def default_inbox(platform) -> Path:
    """Cartella Download del dispositivo (modificabile dalle Impostazioni)."""
    if platform == ft.PagePlatform.ANDROID:
        return Path("/storage/emulated/0/Download")
    return Path.home() / "Downloads"


# ----------------------------------------------------------------- UTILITY
def local_ip() -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except Exception:
        return "127.0.0.1"
    finally:
        s.close()


def acquire_multicast_lock():
    """Solo Android: senza questo lock il sistema scarta i pacchetti mDNS e non vedi nessun dispositivo."""
    try:
        from jnius import autoclass, cast

        app = autoclass("android.app.ActivityThread").currentApplication()
        ctx = app.getApplicationContext()
        wifi = cast("android.net.wifi.WifiManager", ctx.getSystemService("wifi"))
        lock = wifi.createMulticastLock("airshare")
        lock.setReferenceCounted(False)
        lock.acquire()
        return lock
    except Exception as e:
        print("MulticastLock non disponibile:", e)
        return None


async def android_inbox(storage) -> Path:
    """Cartella privata dell'app su Android (non servono permessi speciali)."""
    try:
        base = await storage.get_external_storage_directory()
        if base:
            return Path(base) / "Ricevuti"
    except Exception:
        pass
    env = os.environ.get("FLET_APP_STORAGE_DATA")
    return Path(env) / "Ricevuti" if env else Path("/storage/emulated/0/Download")


def own_ipv4() -> list:
    """Tutti gli IPv4 di questo dispositivo (Wi-Fi, Ethernet, tethering USB...)."""
    ips = []
    try:
        for adapter in ifaddr.get_adapters():
            for ip in adapter.ips:
                if ip.is_IPv4 and not str(ip.ip).startswith(("127.", "169.254.")):
                    ips.append(str(ip.ip))
    except Exception:
        pass
    return ips or [local_ip()]


def broadcast_targets(port: int) -> list:
    """Indirizzi broadcast di tutte le reti a cui sono collegato."""
    targets = {"255.255.255.255"}
    try:
        for adapter in ifaddr.get_adapters():
            for ip in adapter.ips:
                if ip.is_IPv4 and not str(ip.ip).startswith(("127.", "169.254.")):
                    net = ipaddress.ip_network(f"{ip.ip}/{ip.network_prefix}", strict=False)
                    if net.prefixlen < 31:
                        targets.add(str(net.broadcast_address))
    except Exception:
        pass
    return [(t, port) for t in targets]


def pick_address(addrs: list, mine: list) -> str:
    """Tra gli indirizzi di un dispositivo sceglie quello sulla nostra stessa sottorete."""
    for a in addrs:
        for m in mine:
            try:
                if ipaddress.ip_address(a) in ipaddress.ip_network(f"{m}/24", strict=False):
                    return a
            except ValueError:
                pass
    return addrs[0]


# ----------------------------------------------------------------- AUTO-CONFIGURAZIONE WINDOWS
FIREWALL_RULES = [
    ("AirShare-TCP", "TCP", str(PORT)),
    ("AirShare-UDP", "UDP", f"{BEACON_PORT},5353"),
]
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def firewall_ok() -> bool:
    """Windows: esistono le regole del firewall di AirShare? (altrove: sempre True)"""
    if os.name != "nt":
        return True
    try:
        for name, _, _ in FIREWALL_RULES:
            r = subprocess.run(
                ["netsh", "advfirewall", "firewall", "show", "rule", f"name={name}"],
                capture_output=True,
                creationflags=_NO_WINDOW,
                timeout=15,
            )
            if r.returncode != 0:
                return False
        return True
    except Exception:
        return True  # se non riesco a controllare, non disturbo l'utente


def firewall_command() -> str:
    return " & ".join(
        f"netsh advfirewall firewall add rule name={n} dir=in action=allow "
        f"protocol={proto} localport={ports} profile=any"
        for n, proto, ports in FIREWALL_RULES
    )


def setup_firewall() -> bool:
    """Crea le regole firewall (valide per reti Private, Pubbliche e di dominio). Chiede il permesso admin (UAC)."""
    ps = f"Start-Process cmd -Verb RunAs -Wait -WindowStyle Hidden -ArgumentList '/c {firewall_command()}'"
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps],
            capture_output=True,
            creationflags=_NO_WINDOW,
            timeout=120,
        )
        return r.returncode == 0 and firewall_ok()
    except Exception:
        return False


def sendto_shortcut_script(lnk: Optional[Path] = None, extra: str = ""):
    """Ritorna (percorso .lnk, comando PowerShell) per creare 'Invia a > AirShare'."""
    q = lambda x: str(x).replace("'", "''")
    lnk = lnk or Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "SendTo" / "AirShare.lnk"
    if getattr(sys, "frozen", False):
        target, args, workdir = sys.executable, "", str(Path(sys.executable).parent)
    else:
        exe = Path(sys.executable)
        pyw = exe.with_name("pythonw.exe")
        script = Path(__file__).resolve()
        target = str(pyw if pyw.exists() else exe)
        args, workdir = f'"{script}"', str(script.parent)
    args = f"{args} {extra}".strip()
    ps = (
        "$s=(New-Object -COM WScript.Shell).CreateShortcut('%s');"
        "$s.TargetPath='%s';$s.Arguments='%s';$s.WorkingDirectory='%s';"
        "$s.WindowStyle=7;$s.Save()" % (q(lnk), q(target), q(args), q(workdir))
    )
    return lnk, ps


def ensure_sendto_shortcut():
    """Windows: crea una volta sola la voce 'Invia a > AirShare' del tasto destro."""
    if os.name != "nt":
        return
    try:
        lnk, ps = sendto_shortcut_script()
        if not lnk.exists():
            subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps],
                capture_output=True,
                creationflags=_NO_WINDOW,
                timeout=20,
            )
    except Exception:
        pass


def set_autostart(enabled: bool):
    """Windows: crea o toglie l'avvio automatico (parte nascosto, vicino all'orologio)."""
    if os.name != "nt":
        return
    try:
        lnk = (Path(os.environ["APPDATA"]) / "Microsoft" / "Windows" / "Start Menu"
               / "Programs" / "Startup" / "AirShare.lnk")
        if not enabled:
            lnk.unlink(missing_ok=True)
            return
        _, ps = sendto_shortcut_script(lnk, "--background")
        subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                       capture_output=True, creationflags=_NO_WINDOW, timeout=20)
    except Exception:
        pass


def fmt_size(n: int) -> str:
    size = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{n} B"


def safe_name(name: str) -> str:
    name = Path(str(name)).name
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .")
    return name or "file"


def unique_path(folder: Path, name: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / safe_name(name)
    n = 1
    while dest.exists():
        dest = folder / f"{dest.stem}_{n}{dest.suffix}"
        n += 1
    return dest


@dataclass
class Peer:
    name: str
    ip: str
    port: int
    source: str = "mdns"  # mdns | beacon | manual


@dataclass
class Transfer:
    direction: str  # "in" | "out"
    name: str
    size: int
    peer: str
    id: str = field(default_factory=lambda: secrets.token_hex(4))
    done: int = 0
    status: str = ""
    active: bool = True
    ok: bool = False
    path: Optional[Path] = None
    kind: str = "file"  # file | text (testo condiviso dal telefono: va solo negli appunti)
    batch: str = ""  # file inviati insieme: finiscono tutti negli appunti
    text: str = ""
    cancelled: bool = False
    abort: Optional[Callable[[], None]] = None  # sblocca una connessione ferma
    _last: float = 0.0


class _BeaconProtocol(asyncio.DatagramProtocol):
    def __init__(self, core):
        self.core = core

    def datagram_received(self, data, addr):
        self.core._on_beacon(data, addr)


async def finish_file(tmp: Path, folder: Path, name: str, wait_s: float = 20.0) -> Path:
    """Da' al file ricevuto il suo nome definitivo.

    Subito dopo il download un antivirus (o un altro programma) puo' tenerlo aperto per qualche
    secondo, e Windows rifiuta la rinomina: aspetto e riprovo. Se resta bloccato lo copio; il file
    ricevuto non va mai perso.
    """
    deadline = time.monotonic() + wait_s
    delay = 0.1
    while True:
        dest = unique_path(folder, name)
        try:
            tmp.rename(dest)
            return dest
        except OSError:
            if time.monotonic() >= deadline:
                break
        await asyncio.sleep(delay)
        delay = min(delay * 2, 2.0)
    await asyncio.to_thread(shutil.copyfile, tmp, dest)
    try:
        tmp.unlink()
    except OSError:
        pass  # resta il .part, ma il file e' salvato
    return dest


# ----------------------------------------------------------------- CORE DI RETE
class Core:
    def __init__(
        self,
        device_name: str,
        inbox: Path,
        ask_accept: Callable[[Transfer], Awaitable[bool]],
        on_update: Callable[[Transfer], None],
        on_peers: Callable[[list], None],
        port: int = PORT,
        beacon_port: int = BEACON_PORT,
        beacon_targets: Optional[list] = None,
    ):
        self.device_name = device_name
        self.inbox = Path(inbox)
        self.ask_accept = ask_accept
        self.on_update = on_update
        self.on_peers = on_peers
        self.port = port
        self.ip = local_ip()
        self.ips = [self.ip]
        self.peers: dict[str, Peer] = {}
        self.pending: dict[str, Transfer] = {}
        self.live: dict[str, Transfer] = {}  # trasferimenti annullabili
        self._runner = None
        self._azc = None
        self._browser = None
        self._info = None
        self.multicast_lock = None
        self.on_queue = None  # chiamato quando altri programmi (es. 'Invia a') passano dei file
        self.instance_id = secrets.token_hex(4)
        self.beacon_port = beacon_port
        self.beacon_targets = beacon_targets
        self._beacon_transport = None
        self._beacon_task = None
        self._beacon_seen: dict = {}

    # --- avvio / stop
    async def start_server(self):
        app = web.Application()
        app.add_routes(
            [
                web.get("/info", self._info_route),
                web.post("/local/queue", self._local_queue),
                web.post("/offer", self._offer),
                web.put("/upload/{token}", self._upload),
            ]
        )
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        await web.TCPSite(self._runner, "0.0.0.0", self.port).start()

    async def start_discovery(self):
        self.ip = local_ip()
        self.ips = own_ipv4()
        self._azc = AsyncZeroconf()
        self._info = ServiceInfo(
            SERVICE,
            f"{self.device_name}.{SERVICE}",
            addresses=[socket.inet_aton(i) for i in self.ips],
            port=self.port,
            properties={"v": "1"},
        )
        await self._azc.async_register_service(self._info, allow_name_change=True)
        self._browser = AsyncServiceBrowser(
            self._azc.zeroconf, SERVICE, handlers=[self._on_change]
        )

    async def _stop_discovery(self):
        try:
            if self._browser:
                await self._browser.async_cancel()
            if self._azc:
                await self._azc.async_unregister_service(self._info)
                await self._azc.async_close()
        except Exception:
            pass
        self._browser = self._azc = self._info = None

    async def restart_discovery(self):
        """Rilegge le interfacce di rete (utile se colleghi il cavo USB / cambi Wi-Fi)."""
        await self._stop_discovery()
        self.peers = {k: v for k, v in self.peers.items() if v.source == "manual"}
        self.on_peers(list(self.peers.values()))
        await self.start_discovery()

    async def stop(self):
        await self._stop_beacon()
        await self._stop_discovery()
        try:
            if self._runner:
                await self._runner.cleanup()
        except Exception:
            pass

    # --- scoperta
    def _on_change(self, zeroconf, service_type, name, state_change):
        asyncio.ensure_future(self._resolve(name, state_change))

    async def _resolve(self, name: str, state_change):
        suffix = "." + SERVICE
        short = name[: -len(suffix)] if name.endswith(suffix) else name
        if self._info is None or name == self._info.name:
            return  # sono io: non mi mostro
        if state_change is ServiceStateChange.Removed:
            self.peers.pop(short, None)
        else:
            info = AsyncServiceInfo(SERVICE, name)
            if self._azc and await info.async_request(self._azc.zeroconf, 3000):
                addrs = info.parsed_addresses(IPVersion.V4Only)
                is_me = info.port == self.port and any(a in self.ips for a in addrs)
                if addrs and not is_me:
                    self.peers[short] = Peer(short, pick_address(addrs, self.ips), info.port)
        self.on_peers(list(self.peers.values()))

    # --- scoperta alternativa: broadcast UDP (piu' robusta dell'mDNS)
    async def start_beacon(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.setblocking(False)
        sock.bind(("0.0.0.0", self.beacon_port))
        loop = asyncio.get_running_loop()
        self._beacon_transport, _ = await loop.create_datagram_endpoint(
            lambda: _BeaconProtocol(self), sock=sock
        )
        self._beacon_task = asyncio.ensure_future(self._beacon_loop())

    async def _stop_beacon(self):
        if self._beacon_task:
            self._beacon_task.cancel()
            self._beacon_task = None
        if self._beacon_transport:
            self._beacon_transport.close()
            self._beacon_transport = None

    async def _beacon_loop(self):
        while True:
            msg = json.dumps(
                {
                    "app": "airshare",
                    "v": 1,
                    "id": self.instance_id,
                    "name": self.device_name,
                    "port": self.port,
                }
            ).encode()
            targets = self.beacon_targets or broadcast_targets(self.beacon_port)
            for target in targets:
                try:
                    self._beacon_transport.sendto(msg, target)
                except Exception:
                    pass
            self._expire_beacon_peers()
            await asyncio.sleep(2)

    def _on_beacon(self, data: bytes, addr):
        try:
            m = json.loads(data.decode("utf-8"))
            if m.get("app") != "airshare" or m.get("id") == self.instance_id:
                return
            name = str(m.get("name") or addr[0])[:60]
            port = int(m.get("port", PORT))
        except Exception:
            return
        self._beacon_seen[name] = time.monotonic()
        existing = self.peers.get(name)
        if existing is None or (
            existing.source == "beacon" and (existing.ip, existing.port) != (addr[0], port)
        ):
            self.peers[name] = Peer(name, addr[0], port, source="beacon")
            self.on_peers(list(self.peers.values()))

    def _expire_beacon_peers(self):
        now = time.monotonic()
        changed = False
        for name, seen in list(self._beacon_seen.items()):
            if now - seen > 8:
                del self._beacon_seen[name]
                p = self.peers.get(name)
                if p and p.source == "beacon":
                    asyncio.ensure_future(self._probe(p))
        if changed:
            self.on_peers(list(self.peers.values()))

    async def _probe(self, p: Peer):
        """Il dispositivo tace: lo tolgo solo se non risponde nemmeno se lo chiamo."""
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=4)) as session:
                async with session.get(f"http://{p.ip}:{p.port}/info") as r:
                    meta = await r.json()
            alive = meta.get("app") == "airshare" and str(meta.get("name"))[:60] == p.name
        except Exception:
            alive = False
        if alive:
            self._beacon_seen[p.name] = time.monotonic()
        elif p.name not in self._beacon_seen and self.peers.get(p.name) is p:
            del self.peers[p.name]
            self.on_peers(list(self.peers.values()))

    # --- aggiunta manuale con IP
    async def _info_route(self, request: web.Request) -> web.Response:
        return web.json_response(
            {"app": "airshare", "name": self.device_name, "port": self.port}
        )

    async def _local_queue(self, request: web.Request) -> web.Response:
        """Riceve file da un'altra copia di AirShare lanciata sullo stesso PC (Invia a / trascina sull'icona)."""
        if request.remote not in ("127.0.0.1", "::1") or request.headers.get("X-AirShare-Local") != "1":
            return web.json_response({"ok": False}, status=403)
        try:
            data = await request.json()
            files = [Path(f) for f in data.get("files", []) if Path(f).is_file()]
        except Exception:
            return web.json_response({"ok": False}, status=400)
        if (files or data.get("show")) and self.on_queue:
            self.on_queue(files)
        return web.json_response({"ok": True, "files": len(files)})

    async def add_manual(self, host: str, port: int = PORT) -> bool:
        host = host.strip()
        try:
            ipaddress.ip_address(host)
        except ValueError:
            return False
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=4)) as session:
                async with session.get(f"http://{host}:{port}/info") as r:
                    if r.status != 200:
                        return False
                    meta = await r.json()
        except Exception:
            return False
        if meta.get("app") != "airshare":
            return False
        name = str(meta.get("name") or host)[:60]
        self.peers[name] = Peer(name, host, int(meta.get("port", port)), source="manual")
        self.on_peers(list(self.peers.values()))
        return True

    # --- notifica con limitazione di frequenza
    def _notify(self, t: Transfer, force: bool = False):
        now = time.monotonic()
        if force or now - t._last > 0.1:
            t._last = now
            self.on_update(t)

    def cancel(self, transfer_id: str):
        """Annulla un invio o una ricezione in corso."""
        t = self.live.get(transfer_id)
        if t is None:
            return
        t.cancelled = True
        if t.abort:
            t.abort()

    def remove_leftovers(self):
        """Elimina i file a meta' rimasti da una chiusura improvvisa (solo quelli creati da AirShare)."""
        try:
            for f in self.inbox.glob("*.part"):
                if re.search(r"\.[0-9a-f]{6}\.part$", f.name):  # non tocco i .part di altri programmi
                    f.unlink()
        except OSError:
            pass

    # --- RICEZIONE
    async def _offer(self, request: web.Request) -> web.Response:
        try:
            meta = await request.json()
        except Exception:
            return web.json_response({"ok": False, "error": "richiesta non valida"}, status=400)

        t = Transfer(
            direction="in",
            name=safe_name(meta.get("name", "file")),
            size=int(meta.get("size", 0) or 0),
            peer=str(meta.get("sender") or request.remote)[:60],
            kind="text" if meta.get("kind") == "text" else "file",
            batch=str(meta.get("batch") or "")[:40],
        )
        if t.kind == "text" and t.size > 1_000_000:
            t.kind = "file"  # testo enorme: lo salvo come file normale
        t.status = "Richiesta in arrivo..."
        self._notify(t, force=True)

        try:
            accepted = await self.ask_accept(t)
        except Exception:
            accepted = False

        if not accepted:
            t.status, t.active = "Rifiutato", False
            self._notify(t, force=True)
            return web.json_response({"ok": False, "error": "rifiutato"}, status=403)

        token = secrets.token_urlsafe(16)
        self.pending[token] = t
        t.status = "In attesa del file..."
        self._notify(t, force=True)
        return web.json_response({"ok": True, "token": token})

    async def _upload(self, request: web.Request) -> web.Response:
        t = self.pending.pop(request.match_info["token"], None)
        if t is None:
            return web.json_response({"ok": False, "error": "token non valido"}, status=404)

        t.status = "Ricezione..."
        tmp = None
        self.live[t.id] = t
        if request.transport:
            t.abort = request.transport.close
        try:
            if t.kind == "text":
                data = bytearray()
                async for chunk in request.content.iter_chunked(CHUNK):
                    data += chunk
                    if len(data) > 1_000_000:
                        raise ValueError("testo troppo lungo")
                t.text = data.decode("utf-8", errors="replace")
                t.done, t.ok, t.active = len(data), True, False
                t.status = "Testo ricevuto"
                self._notify(t, force=True)
                return web.json_response({"ok": True})
            dest = unique_path(self.inbox, t.name)
            tmp = dest.with_name(f"{dest.name}.{secrets.token_hex(3)}.part")  # mai due sullo stesso
            with open(tmp, "wb") as f:
                while True:
                    # senza limite, un invio interrotto (cambio di rete) terrebbe il file aperto per sempre
                    try:
                        chunk = await asyncio.wait_for(request.content.read(CHUNK), IDLE_TIMEOUT)
                    except asyncio.TimeoutError:
                        raise ValueError("invio interrotto: il mittente non risponde piu'")
                    if not chunk or t.cancelled:
                        break
                    f.write(chunk)
                    t.done += len(chunk)
                    self._notify(t)
            if t.cancelled or (t.size and t.done != t.size):
                raise ValueError("file arrivato incompleto")
            dest = await finish_file(tmp, self.inbox, t.name)
            t.path, t.ok, t.active = dest, True, False
            t.status = f"Salvato in {dest.parent}"
            self._notify(t, force=True)
            return web.json_response({"ok": True})
        except Exception as e:
            t.status, t.active = "Annullato" if t.cancelled else f"Errore: {e}", False
            self._notify(t, force=True)
            return web.json_response({"ok": False, "error": str(e)}, status=500)
        finally:
            # anche se la richiesta viene interrotta di colpo: un file a meta' non deve restare
            self.live.pop(t.id, None)
            incomplete = t.cancelled or t.done < t.size
            if tmp and incomplete and tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass
            if t.active:
                t.status, t.active = "Annullato", False
                self._notify(t, force=True)

    # --- INVIO
    async def send_file(self, peer: Peer, path: Path, batch: str = ""):
        t = Transfer(
            direction="out",
            name=path.name,
            size=path.stat().st_size,
            peer=peer.name,
            path=path,
        )
        t.status = "In attesa che il destinatario accetti..."
        self._notify(t, force=True)
        base = f"http://{peer.ip}:{peer.port}"
        self.live[t.id] = t

        try:
            async with aiohttp.ClientSession() as session:
                async with session.post(
                    f"{base}/offer",
                    json={"name": t.name, "size": t.size, "sender": self.device_name, "batch": batch},
                    timeout=aiohttp.ClientTimeout(total=120),
                ) as r:
                    if r.status != 200:
                        t.status, t.active = "Rifiutato dal destinatario", False
                        self._notify(t, force=True)
                        return
                    token = (await r.json())["token"]

                t.status = "Invio..."
                self._notify(t, force=True)

                async def body():
                    with open(path, "rb") as f:
                        while True:
                            if t.cancelled:
                                raise ConnectionAbortedError("annullato")
                            chunk = f.read(CHUNK)
                            if not chunk:
                                break
                            yield chunk
                            t.done += len(chunk)
                            self._notify(t)

                async with session.put(
                    f"{base}/upload/{token}",
                    data=body(),
                    headers={"Content-Length": str(t.size)},
                    timeout=aiohttp.ClientTimeout(total=None, sock_read=300),
                ) as r:
                    if r.status == 200:
                        t.ok, t.status = True, "Inviato"
                    else:
                        t.status = f"Errore dal destinatario ({r.status})"
        except asyncio.TimeoutError:
            t.status = "Nessuna risposta dal destinatario"
        except Exception as e:
            t.status = f"Errore: {e}"
        finally:
            self.live.pop(t.id, None)
            if t.cancelled and not t.ok:
                t.status = "Annullato"
            t.active = False
            self._notify(t, force=True)


# ----------------------------------------------------------------- INTERFACCIA
BG_TOP, BG_BOTTOM = "#141033", "#07111f"
VIOLET, CYAN, GREEN, RED = "#7c5cff", "#22d3ee", "#34d399", "#fb7185"
MUTED = "#9aa3c7"
CARD = ft.Colors.with_opacity(0.07, ft.Colors.WHITE)
CARD_BORDER = ft.Colors.with_opacity(0.12, ft.Colors.WHITE)


def gradient(a: str = VIOLET, b: str = CYAN) -> ft.LinearGradient:
    return ft.LinearGradient(colors=[a, b], begin=ft.Alignment(-1, -1), end=ft.Alignment(1, 1))


def anim(ms: int, curve=ft.AnimationCurve.EASE_OUT_CUBIC) -> ft.Animation:
    return ft.Animation(ms, curve)


def glow(color: str, blur: int = 28) -> ft.BoxShadow:
    return ft.BoxShadow(blur_radius=blur, spread_radius=1, color=ft.Colors.with_opacity(0.45, color))


def glass(content, **kw) -> ft.Container:
    kw.setdefault("padding", 14)
    return ft.Container(
        content=content,
        bgcolor=CARD,
        border=ft.Border.all(1, CARD_BORDER),
        border_radius=18,
        **kw,
    )


def circle(size: int, content=None, **kw) -> ft.Container:
    return ft.Container(
        width=size, height=size, border_radius=size / 2, content=content,
        alignment=ft.Alignment(0, 0), **kw,
    )


def file_icon(name: str):
    ext = Path(name).suffix.lower()
    if ext in windows_extra.IMAGE_EXT or ext in (".heic", ".avif"):
        return ft.Icons.IMAGE_ROUNDED
    if ext in (".mp4", ".mov", ".mkv", ".avi", ".webm", ".3gp"):
        return ft.Icons.MOVIE_ROUNDED
    if ext in (".mp3", ".wav", ".m4a", ".ogg", ".opus", ".flac"):
        return ft.Icons.MUSIC_NOTE_ROUNDED
    if ext in (".zip", ".rar", ".7z"):
        return ft.Icons.FOLDER_ZIP_ROUNDED
    return ft.Icons.DESCRIPTION_ROUNDED


async def main(page: ft.Page):
    page.title = APP_NAME
    page.theme_mode = ft.ThemeMode.DARK
    page.theme = ft.Theme(color_scheme_seed=VIOLET)
    page.bgcolor = BG_BOTTOM
    page.padding = 0

    desktop = page.platform in (
        ft.PagePlatform.WINDOWS,
        ft.PagePlatform.MACOS,
        ft.PagePlatform.LINUX,
    )
    if desktop:
        page.window.width = 480
        page.window.height = 780
        page.window.min_width = 400
        page.window.min_height = 560
        page.update()  # applica subito le dimensioni della finestra

    picker = ft.FilePicker()
    prefs = ft.SharedPreferences()
    storage = ft.StoragePaths()
    page.services.extend([picker, prefs, storage])
    is_android = page.platform == ft.PagePlatform.ANDROID
    is_windows = page.platform == ft.PagePlatform.WINDOWS
    is_mac = page.platform == ft.PagePlatform.MACOS
    paste_keys = "Cmd+V" if is_mac else "Ctrl+V"

    async def get_default_inbox() -> Path:
        if is_android:
            return await android_inbox(storage)
        return default_inbox(page.platform)

    async def load(key: str, default):
        try:
            value = await prefs.get(key)
        except Exception:
            return default
        return default if value is None else value

    async def save(key: str, value):
        try:
            await prefs.set(key, value)
        except Exception:
            pass

    settings = {
        "ask": bool(await load("ask_before_receive", False)),
        "sounds": bool(await load("sounds", True)),
        "clipboard": bool(await load("clipboard", True)),
        "background": bool(await load("keep_running", True)),
        "autostart": bool(await load("autostart", True)),
    }
    window = {"visible": not START_HIDDEN, "tray": None}
    saved = await load("inbox", None)
    inbox = Path(saved) if saved else await get_default_inbox()

    def sound(name: str):
        if settings["sounds"]:
            windows_extra.play(name)

    def say(text: str):
        page.show_dialog(ft.SnackBar(ft.Text(text)))

    def open_dialog(title: str, content, actions: list, **kw) -> ft.AlertDialog:
        dlg = ft.AlertDialog(
            title=ft.Text(title, weight=ft.FontWeight.BOLD), content=content, actions=actions,
            bgcolor="#1b1840", **kw,
        )
        page.show_dialog(dlg)
        return dlg

    def close_dialog(dlg):
        dlg.open = False
        page.update()

    async def bring_to_front():
        window["visible"] = True
        page.window.visible = True
        page.window.skip_task_bar = False
        page.window.minimized = False
        page.update()
        try:
            r = page.window.to_front()
            if inspect.isawaitable(r):
                await r
        except Exception:
            pass

    # --- conferma ricezione (solo se attivata nelle impostazioni)
    async def ask_accept(t: Transfer) -> bool:
        if not settings["ask"]:
            return True
        fut = asyncio.get_running_loop().create_future()

        def decide(value: bool):
            if not fut.done():
                fut.set_result(value)

        sound("incoming")
        dlg = open_dialog(
            "File in arrivo",
            ft.Text(f"{t.peer}\n{t.name}  ({fmt_size(t.size)})"),
            [
                ft.TextButton("Rifiuta", on_click=lambda e: decide(False)),
                ft.FilledButton("Accetta", on_click=lambda e: decide(True)),
            ],
            modal=True,
        )
        if desktop:
            await bring_to_front()
        try:
            return await asyncio.wait_for(fut, 90)
        except asyncio.TimeoutError:
            return False
        finally:
            close_dialog(dlg)

    # --- appunti: i file arrivati insieme restano tutti incollabili
    clip = {"key": None, "files": [], "time": 0.0}
    clip_lock = asyncio.Lock()

    async def to_clipboard(t: Transfer):
        if not settings["clipboard"] or not (is_windows or is_mac):
            return
        async with clip_lock:
            if t.kind == "text":
                ok = await asyncio.to_thread(windows_extra.copy_text, t.text)
                clip["key"], clip["files"] = None, []
                message = f"Testo copiato negli appunti: premi {paste_keys}"
            else:
                key = (t.peer, t.batch)
                same = key == clip["key"] and (t.batch or time.monotonic() - clip["time"] < 4)
                if not same:
                    clip["files"] = []
                clip["key"], clip["time"] = key, time.monotonic()
                clip["files"].append(t.path)
                n = len(clip["files"])
                ok = await asyncio.to_thread(windows_extra.copy_files, list(clip["files"]))
                message = (
                    f"{t.name} è negli appunti: premi {paste_keys}"
                    if n == 1
                    else f"{n} file negli appunti: premi {paste_keys}"
                )
        message = message if ok else "Ricevuto, ma non sono riuscito a copiarlo negli appunti"
        if window["visible"]:
            say(message)
        elif window["tray"]:
            try:
                window["tray"].notify(message, APP_NAME)
            except Exception:
                pass

    # --- animazione "fatto!" al centro della finestra
    burst_ring = circle(190, border=ft.Border.all(3, GREEN), scale=0.3, opacity=0,
                        animate_scale=anim(700), animate_opacity=anim(500))
    burst_icon = circle(
        120, ft.Icon(ft.Icons.CHECK_ROUNDED, size=68, color=ft.Colors.WHITE),
        gradient=gradient(GREEN, CYAN), shadow=glow(GREEN, 50), scale=0.0, opacity=0,
        animate_scale=anim(450, ft.AnimationCurve.EASE_OUT_BACK), animate_opacity=anim(250),
    )
    burst = ft.Container(
        content=ft.Stack([burst_ring, burst_icon], alignment=ft.Alignment(0, 0)),
        alignment=ft.Alignment(0, 0), left=0, right=0, top=0, bottom=0,
        visible=False, ignore_interactions=True,
    )
    burst_count = 0

    async def celebrate():
        nonlocal burst_count
        burst_count += 1
        mine = burst_count
        burst.visible = True
        burst_ring.scale, burst_ring.opacity, burst_icon.scale, burst_icon.opacity = 0.3, 0, 0.0, 0
        page.update()
        await asyncio.sleep(0.05)
        burst_ring.scale, burst_ring.opacity, burst_icon.scale, burst_icon.opacity = 1.0, 1, 1.0, 1
        page.update()
        await asyncio.sleep(0.75)
        burst_ring.scale, burst_ring.opacity, burst_icon.opacity = 1.5, 0, 0
        page.update()
        await asyncio.sleep(0.5)
        if mine == burst_count:
            burst.visible = False
            page.update()

    # --- trasferimenti
    rows: dict = {}
    finished: set = set()
    empty_transfers = ft.Container(
        content=ft.Text("Ancora niente. I file inviati e ricevuti compaiono qui.", size=12, color=MUTED),
        padding=8,
    )
    transfers_col = ft.Column([empty_transfers], spacing=8)

    async def reveal(control):
        """Fa comparire una scheda scivolando dal basso."""
        await asyncio.sleep(0.04)
        control.opacity, control.offset = 1, ft.Offset(0, 0)
        page.update()

    def entering(control: ft.Container) -> ft.Container:
        control.opacity, control.offset = 0, ft.Offset(0, 0.35)
        control.animate_opacity, control.animate_offset = anim(350), anim(400)
        page.run_task(reveal, control)
        return control

    def open_folder(path: Path):
        if is_windows and path and path.exists():
            subprocess.Popen(["explorer", "/select,", str(path)])
        elif is_mac and path and path.exists():
            subprocess.Popen(["open", "-R", str(path)])

    def on_transfer(t: Transfer):
        name = "Testo dagli appunti" if t.kind == "text" else t.name
        sub_text = f"{'A' if t.direction == 'out' else 'Da'} {t.peer} \u00b7 {t.status}"

        if t.id not in rows:
            if empty_transfers in transfers_col.controls:
                transfers_col.controls.remove(empty_transfers)
            out = t.direction == "out"
            badge = circle(
                42,
                ft.Icon(ft.Icons.NORTH_EAST_ROUNDED if out else file_icon(t.name), color=ft.Colors.WHITE),
                gradient=gradient() if out else gradient("#f472b6", VIOLET),
            )
            switcher = ft.AnimatedSwitcher(
                content=badge, duration=400, transition=ft.AnimatedSwitcherTransition.SCALE,
                switch_in_curve=ft.AnimationCurve.EASE_OUT_BACK,
            )
            sub = ft.Text(sub_text, size=12, color=MUTED)
            bar = ft.ProgressBar(value=None, bar_height=6, color=CYAN, bgcolor=CARD, border_radius=4)
            card = glass(
                ft.Row(
                    [
                        switcher,
                        ft.Column(
                            [
                                ft.Text(f"{name}  ({fmt_size(t.size)})", weight=ft.FontWeight.BOLD,
                                        max_lines=2, overflow=ft.TextOverflow.ELLIPSIS),
                                sub,
                                bar,
                            ],
                            spacing=5,
                            expand=True,
                        ),
                        cancel_button := ft.IconButton(
                            ft.Icons.CLOSE_ROUNDED, tooltip="Annulla", icon_color=RED, visible=False,
                            on_click=lambda e, i=t.id: core.cancel(i),
                        ),
                    ],
                    spacing=12,
                )
            )
            rows[t.id] = (switcher, sub, bar, card, cancel_button)
            transfers_col.controls.insert(0, entering(card))
            del transfers_col.controls[30:]

        switcher, sub, bar, card, cancel_button = rows[t.id]
        sub.value = sub_text
        bar.visible = t.active
        in_progress = t.status in ("Invio...", "Ricezione...")
        bar.value = min(1.0, t.done / t.size) if (t.size and in_progress) else None
        cancel_button.visible = t.active and in_progress

        if not t.active and t.id not in finished:
            finished.add(t.id)
            color = GREEN if t.ok else RED
            switcher.content = circle(
                42,
                ft.Icon(ft.Icons.CHECK_ROUNDED if t.ok else ft.Icons.CLOSE_ROUNDED, color=ft.Colors.WHITE),
                bgcolor=color,
                shadow=glow(color, 18),
            )
            card.border = ft.Border.all(1, ft.Colors.with_opacity(0.45, color))
            if t.ok:
                sound("sent" if t.direction == "out" else "received")
                if window["visible"]:
                    page.run_task(celebrate)
                if t.direction == "in":
                    if t.path:
                        card.on_click = lambda e, p=t.path: open_folder(p)
                        card.tooltip = "Apri nella cartella"
                        card.ink = True
                    else:
                        card.on_click = lambda e, text=t.text: windows_extra.copy_text(text) and say("Testo copiato")
                        card.tooltip = "Copia di nuovo il testo"
                        card.ink = True
                    page.run_task(to_clipboard, t)
            else:
                sound("error")
        page.update()

    # --- invio file
    async def ask_choice(title: str, options: list):
        """Dialogo con una lista di scelte [(valore, icona, titolo, sottotitolo)]; ritorna il valore o None."""
        fut = asyncio.get_running_loop().create_future()

        def done(value):
            if not fut.done():
                fut.set_result(value)

        dlg = open_dialog(
            title,
            ft.Column(
                [
                    ft.ListTile(
                        leading=ft.Icon(icon, color=CYAN),
                        title=ft.Text(t),
                        subtitle=ft.Text(sub) if sub else None,
                        on_click=lambda e, v=value: done(v),
                    )
                    for value, icon, t, sub in options
                ],
                tight=True,
            ),
            [ft.TextButton("Annulla", on_click=lambda e: done(None))],
            on_dismiss=lambda e: done(None),
        )
        result = await fut
        close_dialog(dlg)
        return result

    async def pick_files_flow() -> list:
        files = await picker.pick_files(allow_multiple=True)
        paths = []
        for f in files or []:
            if f.path:
                paths.append(Path(f.path))
            else:
                say(f"Impossibile leggere {f.name}")
        return paths

    async def choose_peer(wait_s: float = 0):
        deadline = time.monotonic() + wait_s
        while not core.peers and time.monotonic() < deadline:
            await asyncio.sleep(0.5)
        peers = list(core.peers.values())
        if not peers:
            say("Nessun dispositivo trovato. Prova 'Aggiorna rete' o 'Aggiungi con IP'.")
            return None
        if len(peers) == 1:
            return peers[0]
        return await ask_choice(
            "A quale dispositivo?",
            [(p, ft.Icons.DEVICES_ROUNDED, p.name, p.ip) for p in peers],
        )

    async def send_flow(peer: Optional[Peer] = None, paths: Optional[list] = None, wait_s: float = 0):
        if paths is None:
            paths = await pick_files_flow()
        if not paths:
            return
        if peer is None:
            peer = await choose_peer(wait_s)
            if peer is None:
                return
        batch = secrets.token_hex(6)
        for p in paths:
            await core.send_file(peer, p, batch)

    def queue_files(paths: list):
        if desktop:
            page.run_task(bring_to_front)
        if paths:
            page.run_task(send_flow, None, paths, 8)

    # --- radar: anelli che pulsano attorno al pulsante di invio
    rings = [
        circle(128, border=ft.Border.all(2, VIOLET if i % 2 == 0 else CYAN), opacity=0, scale=1.0)
        for i in range(3)
    ]

    def refresh(control) -> None:
        try:
            control.update()
        except RuntimeError:
            pass  # non e' a schermo (sono aperte le Impostazioni): il radar riprende al ritorno

    async def pulse(ring, delay: float):
        await asyncio.sleep(delay)
        while True:
            if not window["visible"]:
                await asyncio.sleep(1)
                continue
            ring.animate_scale = ring.animate_opacity = anim(30)
            ring.scale, ring.opacity = 1.0, 0.8
            refresh(ring)
            await asyncio.sleep(0.1)
            ring.animate_scale = anim(2200)
            ring.animate_opacity = anim(2200, ft.AnimationCurve.EASE_IN)
            ring.scale, ring.opacity = 1.75, 0.0
            refresh(ring)
            await asyncio.sleep(2.3)

    def hover_send(e):
        send_button.scale = 1.08 if e.data in (True, "true") else 1.0
        send_button.update()

    send_button = circle(
        128,
        ft.Column(
            [
                ft.Icon(ft.Icons.SEND_ROUNDED, size=40, color=ft.Colors.WHITE),
                ft.Text("Invia file", color=ft.Colors.WHITE, weight=ft.FontWeight.BOLD),
            ],
            alignment=ft.MainAxisAlignment.CENTER,
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            spacing=2,
        ),
        gradient=gradient(),
        shadow=glow(VIOLET, 40),
        animate_scale=anim(220, ft.AnimationCurve.EASE_OUT_BACK),
        on_click=lambda e: page.run_task(send_flow),
        on_hover=hover_send,
    )
    radar = ft.Container(
        height=236,
        alignment=ft.Alignment(0, 0),
        content=ft.Stack([*rings, send_button], alignment=ft.Alignment(0, 0), width=230, height=230,
                         clip_behavior=ft.ClipBehavior.NONE),
    )

    # --- lista dispositivi (solo gli ALTRI)
    peers_col = ft.Column(spacing=8)
    peer_cards: dict = {}
    searching = ft.Row(
        [
            ft.ProgressRing(width=16, height=16, stroke_width=2, color=CYAN),
            ft.Text("Cerco altri dispositivi con AirShare aperto...", color=MUTED, size=13, expand=True),
        ],
        spacing=10,
    )

    def peer_card(p: Peer) -> ft.Container:
        return entering(glass(
            ft.Row(
                [
                    circle(42, ft.Text(p.name[:1].upper(), size=18, weight=ft.FontWeight.BOLD,
                                       color=ft.Colors.WHITE), gradient=gradient(CYAN, VIOLET)),
                    ft.Column(
                        [
                            ft.Text(p.name, weight=ft.FontWeight.BOLD, max_lines=1,
                                    overflow=ft.TextOverflow.ELLIPSIS),
                            ft.Text(p.ip, size=12, color=MUTED),
                        ],
                        spacing=1,
                        expand=True,
                    ),
                    ft.Icon(ft.Icons.SEND_ROUNDED, color=CYAN),
                ],
                spacing=12,
            ),
            ink=True,
            on_click=lambda e, p=p: page.run_task(send_flow, p),
        ))

    def on_peers(peers: list):
        keys = {(p.name, p.ip, p.port) for p in peers}
        for key in list(peer_cards):
            if key not in keys:
                del peer_cards[key]
        for p in peers:
            key = (p.name, p.ip, p.port)
            if key not in peer_cards:
                peer_cards[key] = peer_card(p)
        peers_col.controls = list(peer_cards.values()) or [searching]
        page.update()

    device_name = socket.gethostname().removesuffix(".local")  # sul Mac il nome finisce cosi'
    core = Core(device_name, inbox, ask_accept, on_transfer, on_peers)
    core.on_queue = queue_files

    # --- impostazioni
    inbox_settings = ft.Text(selectable=True, size=12, color=MUTED)
    fw_status = ft.Text(size=12, color=MUTED)

    async def set_inbox(path: Path, keep: bool = True):
        core.inbox = path
        inbox_settings.value = str(path)
        if keep:
            await save("inbox", str(path))
        page.update()

    async def change_folder(e):
        try:
            path = await picker.get_directory_path(dialog_title="Scegli la cartella di ricezione")
        except Exception as ex:
            say(f"Impossibile scegliere la cartella: {ex}")
            return
        if path:
            await set_inbox(Path(path))

    async def reset_folder(e):
        try:
            await prefs.remove("inbox")
        except Exception:
            pass
        await set_inbox(await get_default_inbox(), keep=False)

    def toggle(key: str, pref: str, title: str, subtitle: str) -> ft.Row:
        async def changed(e):
            settings[key] = bool(e.control.value)
            await save(pref, settings[key])
            if key == "sounds":
                sound("sent")
            elif key == "autostart":
                await asyncio.to_thread(set_autostart, settings[key])

        return ft.Row(
            [
                ft.Column(
                    [ft.Text(title, weight=ft.FontWeight.BOLD), ft.Text(subtitle, size=12, color=MUTED)],
                    spacing=2,
                    expand=True,
                ),
                ft.Switch(value=settings[key], on_change=changed, active_track_color=VIOLET),
            ],
            spacing=12,
        )

    async def add_by_ip(e):
        ip_field = ft.TextField(label="Indirizzo IP del dispositivo", hint_text="es. 10.0.99.55", autofocus=True)

        async def confirm(ev):
            host = (ip_field.value or "").strip()
            close_dialog(dlg)
            ok = await core.add_manual(host)
            say("Dispositivo aggiunto!" if ok
                else "Nessun AirShare trovato a quell'indirizzo (controlla IP e che l'app sia aperta)")

        dlg = open_dialog(
            "Aggiungi con IP",
            ft.Column(
                [
                    ft.Text("L'IP lo trovi in alto nella schermata principale dell'altro dispositivo.", size=12),
                    ip_field,
                ],
                tight=True,
            ),
            [
                ft.TextButton("Annulla", on_click=lambda ev: close_dialog(dlg)),
                ft.FilledButton("Aggiungi", on_click=confirm),
            ],
        )

    async def run_firewall_setup(e=None):
        fw_status.value = "Configuro il firewall..."
        page.update()
        ok = await asyncio.to_thread(setup_firewall)
        fw_status.value = (
            "Rete sbloccata: gli altri dispositivi possono trovarti."
            if ok
            else "Non configurato (serve il permesso di amministratore)."
        )
        say("Rete sbloccata!" if ok else "Operazione annullata o non riuscita.")
        if ok:
            await core.restart_discovery()
        page.update()

    async def init_windows():
        """Primo avvio su Windows: scorciatoia 'Invia a' + sblocco firewall (una volta sola)."""
        await asyncio.to_thread(ensure_sendto_shortcut)
        ok = await asyncio.to_thread(firewall_ok)
        fw_status.value = (
            "Rete sbloccata: gli altri dispositivi possono trovarti."
            if ok
            else "Firewall non ancora configurato."
        )
        page.update()
        if ok or not window["visible"]:
            return

        async def decide(value: bool):
            close_dialog(dlg)
            if value:
                await run_firewall_setup()

        async def no(e):
            await decide(False)

        async def yes(e):
            await decide(True)

        dlg = open_dialog(
            "Sblocca la rete",
            ft.Text(
                "Per trovare gli altri dispositivi e ricevere file, Windows deve consentire "
                "ad AirShare l'accesso alla rete.\n\nServe il permesso di amministratore, una volta sola."
            ),
            [ft.TextButton("Non ora", on_click=no), ft.FilledButton("Sblocca", on_click=yes)],
            modal=True,
        )

    async def refresh_network(e):
        refresh_button.rotate = (refresh_button.rotate or 0) + 6.283185
        page.update()
        await core.restart_discovery()

    def show_settings(flag: bool):
        switcher.content = settings_view if flag else main_view
        page.update()

    inbox_settings.value = str(inbox)

    def header_button(icon, tip: str, action, **kw):
        return ft.IconButton(icon, tooltip=tip, on_click=action, icon_color=ft.Colors.WHITE, **kw)

    refresh_button = header_button(
        ft.Icons.REFRESH_ROUNDED, "Aggiorna rete", refresh_network,
        rotate=0, animate_rotation=anim(700),
    )

    def section(text: str) -> ft.Text:
        return ft.Text(text.upper(), size=11, weight=ft.FontWeight.BOLD, color=MUTED)

    main_view = ft.Column(
        key="main",
        expand=True,
        spacing=10,
        scroll=ft.ScrollMode.AUTO,
        horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        controls=[
            ft.Row(
                [
                    circle(44, ft.Icon(ft.Icons.BOLT_ROUNDED, color=ft.Colors.WHITE), gradient=gradient(),
                           shadow=glow(VIOLET, 18)),
                    ft.Column(
                        [
                            ft.Text(APP_NAME, size=24, weight=ft.FontWeight.BOLD),
                            ft.Text(f"{device_name} \u00b7 {core.ip}", size=11, color=MUTED,
                                    max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
                        ],
                        spacing=0,
                        expand=True,
                    ),
                    header_button(ft.Icons.ADD_LINK_ROUNDED, "Aggiungi con IP", add_by_ip),
                    refresh_button,
                    header_button(ft.Icons.SETTINGS_ROUNDED, "Impostazioni", lambda e: show_settings(True)),
                ],
                spacing=8,
            ),
            radar,
            section("Dispositivi vicini"),
            peers_col,
            ft.Container(height=4),
            section("Trasferimenti"),
            transfers_col,
        ],
    )

    settings_view = ft.Column(
        key="settings",
        expand=True,
        spacing=12,
        scroll=ft.ScrollMode.AUTO,
        horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        controls=[
            ft.Row(
                [
                    header_button(ft.Icons.ARROW_BACK_ROUNDED, "Indietro", lambda e: show_settings(False)),
                    ft.Text("Impostazioni", size=24, weight=ft.FontWeight.BOLD),
                ]
            ),
            section("Ricezione"),
            glass(ft.Column(
                [
                    toggle("ask", "ask_before_receive", "Chiedi prima di accettare",
                           "Se è spento, i file arrivano subito senza domande"),
                    toggle("clipboard", "clipboard", "Copia negli appunti",
                           f"Quello che ricevi è subito pronto da incollare con {paste_keys}"),
                    toggle("sounds", "sounds", "Suoni", "Quando invii o ricevi qualcosa"),
                ],
                spacing=16,
            )),
            section("Cartella di ricezione"),
            glass(ft.Column(
                [
                    inbox_settings,
                    ft.Row(
                        [
                            ft.Button("Cambia cartella", icon=ft.Icons.FOLDER_OPEN_ROUNDED, on_click=change_folder),
                            ft.TextButton("Ripristina Download", on_click=reset_folder),
                        ],
                        wrap=True,
                    ),
                ]
            )),
        ]
        + (
            [
                section("Sempre attivo"),
                glass(ft.Column(
                    [
                        toggle("background", "keep_running", "Resta attivo quando chiudi",
                               "Con la X resta vicino all'orologio e il telefono lo vede ancora"),
                        toggle("autostart", "autostart", "Avvia con Windows",
                               "Parte da solo, nascosto, quando accendi il PC"),
                    ],
                    spacing=16,
                )),
                section("Rete (Windows)"),
                glass(ft.Column(
                    [
                        fw_status,
                        ft.Button("Sblocca rete (firewall)", icon=ft.Icons.SHIELD_ROUNDED,
                                  on_click=run_firewall_setup),
                    ]
                )),
            ]
            if is_windows
            else []
        )
        + (
            [
                section("Sempre attivo"),
                glass(toggle("background", "keep_running", "Resta attivo quando chiudi",
                             "Con il pulsante rosso va nel Dock e il telefono lo vede ancora")),
            ]
            if is_mac
            else []
        )
        + ([] if is_mac else [  # il tethering USB di Android non funziona sul Mac
            section("Trasferimento via cavo USB"),
            glass(ft.Text(
                "Sul telefono attiva \"Tethering USB\" (Impostazioni > Hotspot e tethering), "
                "collegalo al PC con il cavo, poi premi Aggiorna rete nella schermata principale. "
                "Il telefono apparirà tra i dispositivi vicini e i file viaggeranno sul cavo.",
                size=12,
            )),
        ])
        + [
            section("Informazioni"),
            glass(ft.Column(
                [ft.Text(f"{APP_NAME} v{APP_VERSION}", weight=ft.FontWeight.BOLD)]
                + [ft.Text(line, size=12, color=MUTED) for line in CREDITS],
                spacing=4,
            )),
        ],
    )

    switcher = ft.AnimatedSwitcher(
        content=main_view, expand=True, duration=300,
        transition=ft.AnimatedSwitcherTransition.FADE,
        switch_in_curve=ft.AnimationCurve.EASE_OUT, switch_out_curve=ft.AnimationCurve.EASE_IN,
    )
    page.add(
        ft.Container(
            expand=True,
            gradient=ft.LinearGradient(
                colors=[BG_TOP, BG_BOTTOM], begin=ft.Alignment(0, -1), end=ft.Alignment(0, 1)
            ),
            content=ft.SafeArea(
                expand=True,
                content=ft.Stack(
                    [ft.Container(switcher, padding=16, left=0, right=0, top=0, bottom=0), burst],
                    expand=True,
                ),
            ),
        )
    )
    on_peers([])
    for i, ring in enumerate(rings):
        page.run_task(pulse, ring, i * 0.8)

    if is_android:
        core.multicast_lock = acquire_multicast_lock()

    async def quit_app():
        if window["tray"]:
            window["tray"].stop()
        try:
            await asyncio.wait_for(core.stop(), 3)
        except Exception:
            pass
        page.window.prevent_close = False
        page.update()
        try:
            await asyncio.wait_for(page.window.destroy(), 3)
        except Exception:
            pass
        await asyncio.sleep(0.5)
        os._exit(0)

    def on_window(e):
        if e.type != ft.WindowEventType.CLOSE:
            return
        if is_mac and settings["background"]:
            page.window.minimized = True  # resta nel Dock e continua a ricevere
            page.update()
            return
        if settings["background"] and window["tray"]:
            window["visible"] = False
            page.window.visible = False
            page.window.skip_task_bar = True
            page.update()
        else:
            page.run_task(quit_app)

    async def watch_network():
        """Cambio di Wi-Fi o rete arrivata in ritardo dopo l'accensione: mi riannuncio."""
        last = own_ipv4()
        while True:
            await asyncio.sleep(15)
            now = own_ipv4()
            if sorted(now) != sorted(last):
                last = now
                try:
                    await core.restart_discovery()
                except Exception:
                    pass

    if is_windows:
        loop = asyncio.get_running_loop()
        window["tray"] = windows_extra.start_tray(
            lambda: loop.call_soon_threadsafe(page.run_task, bring_to_front),
            lambda: loop.call_soon_threadsafe(page.run_task, quit_app),
        )
        page.window.prevent_close = True
        page.window.on_event = on_window
        if START_HIDDEN:
            page.window.skip_task_bar = True
            if not window["tray"]:
                await bring_to_front()
        page.update()
    elif is_mac:
        page.window.prevent_close = True
        page.window.on_event = on_window
        page.update()

    try:
        await core.start_server()
        core.remove_leftovers()  # solo ora: la porta e' mia, nessun'altra copia sta scaricando
        try:
            await core.start_discovery()
        except OSError:
            pass  # rete non ancora pronta: ci riprova watch_network
        page.run_task(watch_network)
        if STARTUP_FILES:
            queue_files([Path(f) for f in STARTUP_FILES])
        if is_windows:
            page.run_task(init_windows)
            await asyncio.to_thread(set_autostart, settings["autostart"])
        try:
            await core.start_beacon()
        except OSError:
            pass  # il broadcast e' un extra: se la porta e' occupata si va avanti con mDNS
    except OSError as e:
        open_dialog(
            "Impossibile avviare AirShare",
            ft.Text(
                f"{e}\n\nControlla che la porta {PORT} non sia gi\u00e0 usata "
                "(magari c'\u00e8 un'altra copia di AirShare aperta)."
            ),
            [],
        )

STARTUP_FILES: list = []
START_HIDDEN = False


def forward_to_running(files: list, show: bool = True) -> bool:
    """Se AirShare e' gia' aperto, gli passa i file e restituisce True."""
    import urllib.request

    try:
        req = urllib.request.Request(
            f"http://127.0.0.1:{PORT}/local/queue",
            data=json.dumps({"files": [str(Path(f).resolve()) for f in files], "show": show}).encode(),
            headers={"Content-Type": "application/json", "X-AirShare-Local": "1"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=2) as r:
            return r.status == 200
    except Exception:
        return False


if __name__ == "__main__":
    STARTUP_FILES = [a for a in sys.argv[1:] if Path(a).is_file()]
    START_HIDDEN = "--background" in sys.argv and not STARTUP_FILES
    if forward_to_running(STARTUP_FILES, show=not START_HIDDEN):
        sys.exit(0)  # c'e' gia' una copia aperta: ci pensa lei
    ft.run(main, view=ft.AppView.FLET_APP_HIDDEN if START_HIDDEN else ft.AppView.FLET_APP)
