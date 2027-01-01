"""Appunti, suoni e icona di notifica di AirShare per Windows; appunti e suoni anche per macOS."""
import io
import math
import os
import struct
import subprocess
import sys
import tempfile
import threading
import time
import wave
from pathlib import Path

IMAGE_EXT = {".png", ".jpg", ".jpeg", ".bmp", ".gif", ".webp"}
TEXT_EXT = {".txt", ".md", ".url"}
MAC = sys.platform == "darwin"


# ----------------------------------------------------------------- APPUNTI SU MAC
_MAC_COPY_FILES = """
use framework "AppKit"
use scripting additions
on run argv
    set urls to current application's NSMutableArray's array()
    repeat with p in argv
        urls's addObject:(current application's NSURL's fileURLWithPath:(p as text))
    end repeat
    set board to current application's NSPasteboard's generalPasteboard()
    board's clearContents()
    if not ((board's writeObjects:urls) as boolean) then error "appunti non scritti"
end run
"""


def _run(cmd: list, data: bytes = None) -> bool:
    try:
        env = dict(os.environ, LANG="en_US.UTF-8", LC_CTYPE="UTF-8")  # accenti ed emoji giusti
        return subprocess.run(cmd, input=data, env=env, capture_output=True, timeout=15).returncode == 0
    except Exception:
        return False


# ----------------------------------------------------------------- APPUNTI
def _set_clipboard(formats: list) -> bool:
    """formats = [(id_formato, bytes), ...]: li mette tutti insieme negli appunti."""
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.SetClipboardData.restype = wintypes.HANDLE
    user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]

    for _ in range(20):  # un altro programma puo' tenerli occupati per un attimo
        if user32.OpenClipboard(None):
            break
        time.sleep(0.05)
    else:
        return False
    try:
        user32.EmptyClipboard()
        ok = False
        for fmt, data in formats:
            handle = kernel32.GlobalAlloc(0x0002, len(data))  # GMEM_MOVEABLE
            if not handle:
                continue
            ptr = kernel32.GlobalLock(handle)
            ctypes.memmove(ptr, data, len(data))
            kernel32.GlobalUnlock(handle)
            if user32.SetClipboardData(fmt, handle):
                ok = True
            else:
                kernel32.GlobalFree(handle)
        return ok
    finally:
        user32.CloseClipboard()


def _unicode_text(text: str) -> bytes:
    text = text.replace("\r\n", "\n").replace("\n", "\r\n")
    return (text + "\0").encode("utf-16-le", errors="replace")


def copy_text(text: str) -> bool:
    if MAC:
        return _run(["pbcopy"], text.encode("utf-8"))
    if os.name != "nt":
        return False
    return _set_clipboard([(13, _unicode_text(text))])  # CF_UNICODETEXT


def copy_files(paths: list) -> bool:
    """Mette i file negli appunti, come 'Copia' in Esplora file (Ctrl+V li incolla).

    Con un solo file aggiunge anche il contenuto: il testo per i file di testo,
    l'immagine per le foto (cosi' si incolla pure in Paint e simili).
    """
    if MAC and paths:
        return _run(["osascript", "-e", _MAC_COPY_FILES, *[str(Path(p).resolve()) for p in paths]])
    if os.name != "nt" or not paths:
        return False
    paths = [Path(p).resolve() for p in paths]
    names = "".join(f"{p}\0" for p in paths) + "\0"
    dropfiles = struct.pack("<IiiII", 20, 0, 0, 0, 1) + names.encode("utf-16-le")
    formats = [(15, dropfiles)]  # CF_HDROP

    if len(paths) == 1:
        p = paths[0]
        ext = p.suffix.lower()
        try:
            if ext in TEXT_EXT and p.stat().st_size <= 1_000_000:
                formats.append((13, _unicode_text(p.read_text("utf-8-sig"))))
            elif ext in IMAGE_EXT and p.stat().st_size <= 40_000_000:
                from PIL import Image, ImageOps

                with Image.open(p) as img:
                    img = ImageOps.exif_transpose(img).convert("RGB")
                    buf = io.BytesIO()
                    img.save(buf, "BMP")
                formats.append((8, buf.getvalue()[14:]))  # CF_DIB = BMP senza intestazione file
        except Exception:
            pass  # il file resta comunque negli appunti
    return _set_clipboard(formats)


# ----------------------------------------------------------------- SUONI
RATE = 44100


def _synth(notes: list) -> bytes:
    """notes = [(frequenza_hz, inizio_s, durata_s, volume)] -> WAV mono a 16 bit."""
    total = max(start + dur for _, start, dur, _ in notes)
    samples = [0.0] * int(total * RATE)
    for freq, start, dur, vol in notes:
        first = int(start * RATE)
        for i in range(int(dur * RATE)):
            if first + i >= len(samples):
                break
            t = i / RATE
            env = min(1.0, t / 0.008) * math.exp(-4.5 * t / dur) * min(1.0, (dur - t) / 0.02)
            tone = math.sin(2 * math.pi * freq * t) + 0.25 * math.sin(4 * math.pi * freq * t)
            samples[first + i] += tone * env * vol
    frames = b"".join(struct.pack("<h", int(max(-1.0, min(1.0, s)) * 32000)) for s in samples)
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(frames)
    return out.getvalue()


SOUNDS = {
    # inviato: due note che salgono
    "sent": [(659.25, 0.00, 0.22, 0.30), (987.77, 0.09, 0.38, 0.30)],
    # ricevuto: arpeggio allegro
    "received": [(523.25, 0.00, 0.25, 0.26), (659.25, 0.08, 0.25, 0.26),
                 (783.99, 0.16, 0.25, 0.26), (1046.50, 0.24, 0.45, 0.28)],
    # richiesta in arrivo
    "incoming": [(880.00, 0.00, 0.20, 0.28), (880.00, 0.18, 0.28, 0.28)],
    # errore: due note che scendono
    "error": [(392.00, 0.00, 0.22, 0.30), (261.63, 0.14, 0.38, 0.30)],
}
_cache: dict = {}


def play(name: str) -> None:
    """Suona senza bloccare l'interfaccia."""
    if not (os.name == "nt" or MAC) or name not in SOUNDS:
        return

    def run():
        try:
            if name not in _cache:
                _cache[name] = _synth(SOUNDS[name])
            if MAC:
                wav = Path(tempfile.gettempdir()) / f"airshare_{name}.wav"
                wav.write_bytes(_cache[name])
                subprocess.run(["afplay", str(wav)], capture_output=True, timeout=10)
                return
            import winsound

            winsound.PlaySound(_cache[name], winsound.SND_MEMORY | winsound.SND_NODEFAULT)
        except Exception:
            pass

    threading.Thread(target=run, daemon=True).start()


# ----------------------------------------------------------------- ICONA VICINO ALL'OROLOGIO
def start_tray(on_open, on_quit):
    """Icona nell'area di notifica con 'Apri' ed 'Esci'. Ritorna l'icona, o None se non si puo'."""
    if os.name != "nt":
        return None
    try:
        import pystray
        from PIL import Image, ImageDraw

        size = 64
        mask = Image.new("L", (size, size), 0)
        ImageDraw.Draw(mask).ellipse((0, 0, size - 1, size - 1), fill=255)
        color = Image.new("RGB", (size, size))
        draw = ImageDraw.Draw(color)
        for x in range(size):
            k = x / size
            draw.line([(x, 0), (x, size)], fill=(int(124 - 90 * k), int(92 + 119 * k), int(255 - 17 * k)))
        ImageDraw.Draw(color).polygon([(17, 15), (52, 32), (17, 49), (23, 35), (36, 32), (23, 29)], fill="white")
        image = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        image.paste(color, (0, 0), mask)

        icon = pystray.Icon(
            "AirShare", image, "AirShare: pronto a ricevere",
            menu=pystray.Menu(
                pystray.MenuItem("Apri AirShare", lambda: on_open(), default=True),
                pystray.MenuItem("Esci", lambda: on_quit()),
            ),
        )
        icon.run_detached()
        return icon
    except Exception as e:
        print("Icona di notifica non disponibile:", e)
        return None
