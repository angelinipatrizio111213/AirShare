"""
Trasforma airshare_app.py in un vero programma Windows: dist\\AirShare.exe

    python crea_exe.py            -> un solo file AirShare.exe (comodo da mandare agli amici)
    python crea_exe.py --onedir   -> una cartella (parte piu' veloce, ma sono tanti file)
    python crea_exe.py --no-icon  -> senza icona personalizzata

Mettilo nella stessa cartella di airshare_app.py. Tutti i file di lavoro (cache, temporanei) restano
sullo stesso disco di questa cartella, cosi' il C: non si riempie.
"""
import importlib.metadata as md
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPT = HERE / "airshare_app.py"
WORK = HERE / "_exe_work"      # build\\ e file .spec di PyInstaller
DIST = HERE / "dist"           # qui trovi AirShare.exe
ICO = HERE / "AirShare.ico"
OLD_RES = HERE / "mobile" / "build" / "flutter" / "android" / "app" / "src" / "main" / "res"

ONEDIR = "--onedir" in sys.argv
NO_ICON = "--no-icon" in sys.argv

PACKAGES = ["pyinstaller", "pillow", "aiohttp", "zeroconf", "ifaddr", "pystray"]


def run(cmd, **kw):
    print("  $ " + " ".join(str(c) for c in cmd[:6]) + (" ..." if len(cmd) > 6 else ""))
    return subprocess.run([str(c) for c in cmd], **kw)


def make_env():
    """Tutto quello che pip e PyInstaller scrivono va accanto allo script (non sul C:)."""
    env = os.environ.copy()
    for var, name in (("TEMP", "_tmp"), ("TMP", "_tmp"), ("PIP_CACHE_DIR", "_pip_cache"),
                      ("PYINSTALLER_CONFIG_DIR", "_pyi_cache")):
        d = HERE / name
        d.mkdir(exist_ok=True)
        env[var] = str(d)
    return env


def install_requirements(env):
    print("1/3  Controllo i pacchetti necessari...")
    # flet-cli e flet-desktop devono andare d'accordo con la versione di flet che hai
    try:
        v = md.version("flet")
    except md.PackageNotFoundError:
        sys.exit("Flet non e' installato: esegui  pip install flet")
    base = [sys.executable, "-m", "pip", "install", "--quiet", "--disable-pip-version-check"]
    r = run(base + [f"flet-cli=={v}", f"flet-desktop=={v}"] + PACKAGES, env=env)
    if r.returncode != 0:
        print("  (versioni esatte non trovate: provo con le ultime)")
        r = run(base + ["flet-cli", "flet-desktop"] + PACKAGES, env=env)
        if r.returncode != 0:
            sys.exit("Installazione dei pacchetti non riuscita: controlla la connessione e riprova.")


def make_icon():
    """Riprende l'icona della vecchia app e la trasforma in .ico per Windows. Ritorna il percorso o None."""
    if NO_ICON:
        return None
    if ICO.is_file():
        return ICO
    pngs = []
    for density in ("xxxhdpi", "xxhdpi", "xhdpi", "hdpi", "mdpi"):
        p = OLD_RES / f"mipmap-{density}" / "ic_launcher.png"
        if p.is_file():
            pngs.append(p)
    if not pngs:
        print("  Icona vecchia non trovata: il programma avra' l'icona predefinita.")
        return None
    from PIL import Image

    img = Image.open(pngs[0]).convert("RGBA").resize((256, 256), Image.LANCZOS)
    img.save(ICO, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    print(f"  Icona creata: {ICO.name} (presa da {pngs[0].parent.name})")
    return ICO


def main():
    if not SCRIPT.is_file():
        sys.exit(f"Non trovo {SCRIPT.name} accanto a questo script ({HERE}).")
    env = make_env()
    install_requirements(env)

    print("2/3  Preparo l'icona...")
    icon = make_icon()

    print("3/3  Creo il programma (ci vuole circa un minuto)...")
    WORK.mkdir(exist_ok=True)
    cmd = [
        sys.executable, "-c", "from flet.cli import main; main()", "pack", SCRIPT,
        "--name", "AirShare", "-y", "--distpath", DIST,
        "--product-name", "AirShare",
        "--company-name", "Patrizio Angelini",
        "--copyright", "Copyright (c) Patrizio Angelini",
        "--file-description", "AirShare - trasferimento file in rete locale",
        "--product-version", "0.3.0", "--file-version", "0.3.0.0",
    ]
    if icon and os.name == "nt":  # .ico serve solo a Windows
        cmd += ["--icon", icon]
    if ONEDIR:
        cmd += ["--onedir"]
    r = run(cmd, cwd=WORK, env=env)
    if r.returncode != 0:
        sys.exit("\nCreazione non riuscita. Copia le ultime righe qui sopra e mandale a Claude.")

    exe = DIST / ("AirShare.exe" if os.name == "nt" else "AirShare")
    if ONEDIR:
        exe = DIST / "AirShare" / ("AirShare.exe" if os.name == "nt" else "AirShare")
    if not exe.exists():
        sys.exit(f"Finito, ma non trovo il risultato in {DIST}: guarda dentro la cartella.")
    mb = exe.stat().st_size / 1024 / 1024
    print(f"\nFatto! {exe}  ({mb:.0f} MB)")
    print("Doppio clic per aprirlo. Puoi mandarlo cosi' com'e' agli amici: non serve Python.")


if __name__ == "__main__":
    main()
