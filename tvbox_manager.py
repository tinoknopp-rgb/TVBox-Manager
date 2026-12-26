"""
TVBox-Manager – Android-TV-Box vom PC aus verwalten (per ADB über das Heimnetz).
APKs installieren, Dateien kopieren, Apps verwalten, Text senden, Screenshot.
Tipp: APK-Dateien einfach auf die TVBox-Manager.exe ziehen = sofort installieren.
🖥 Bildschirm anzeigen: Bild der Box im Fenster (scrcpy, wird beim ersten Mal automatisch geladen).
"""
import json
import os
import re
import shutil
import socket
from concurrent.futures import ThreadPoolExecutor
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import zipfile
import tkinter as tk
from tkinter import ttk, filedialog, messagebox, simpledialog
from tkinter.scrolledtext import ScrolledText

APP_DIR = os.path.dirname(sys.executable if getattr(sys, "frozen", False) else os.path.abspath(__file__))
CONF_FILE = os.path.join(APP_DIR, "tvbox_manager.json")
ADB_ZIP_URL = "https://dl.google.com/android/repository/platform-tools-latest-windows.zip"
SCRCPY_API = "https://api.github.com/repos/Genymobile/scrcpy/releases/latest"
SCRCPY_DIR = os.path.join(APP_DIR, "scrcpy")
NO_WINDOW = 0x08000000 if os.name == "nt" else 0


# ---------------------------------------------------------------- Einstellungen

def load_conf():
    try:
        with open(CONF_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"devices": [], "last": 0, "last_apk": "", "last_dir": "", "box_dir": "/sdcard/Download"}


def save_conf(c):
    try:
        with open(CONF_FILE, "w", encoding="utf-8") as f:
            json.dump(c, f, indent=2, ensure_ascii=False)
    except Exception:
        pass


# ---------------------------------------------------------------- ADB

def find_adb():
    local = os.path.join(APP_DIR, "platform-tools", "adb.exe" if os.name == "nt" else "adb")
    if os.path.exists(local):
        return local
    return shutil.which("adb")


def download_adb(log):
    log("ADB wird einmalig von Google heruntergeladen …")
    tmp = os.path.join(tempfile.gettempdir(), "platform-tools.zip")
    urllib.request.urlretrieve(ADB_ZIP_URL, tmp)
    with zipfile.ZipFile(tmp) as z:
        z.extractall(APP_DIR)
    os.remove(tmp)
    log("ADB ist bereit.")
    return find_adb()


# ---------------------------------------------------------------- Netzwerk-Suche

def local_prefixes():
    """Eigene Heimnetz-Adressen des PCs -> Liste von '192.168.178.' usw."""
    ips = set()
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ips.add(s.getsockname()[0])
        s.close()
    except Exception:
        pass
    try:
        ips.update(socket.gethostbyname_ex(socket.gethostname())[2])
    except Exception:
        pass
    pre = []
    for ip in ips:
        if ip.startswith(("192.168.", "10.")) or re.match(r"172\.(1[6-9]|2\d|3[01])\.", ip):
            p = ip.rsplit(".", 1)[0] + "."
            if p not in pre:
                pre.append(p)
    return pre


def port_open(ip, port, timeout=0.5):
    try:
        with socket.create_connection((ip, port), timeout=timeout):
            return True
    except Exception:
        return False


def host_name(ip):
    try:
        return socket.gethostbyaddr(ip)[0].replace(".fritz.box", "")
    except Exception:
        return ""


def scan_network(log):
    """Sucht im Heimnetz Geräte mit offenem ADB-Port 5555 (Android-Boxen/-TVs)."""
    pres = local_prefixes()
    if not pres:
        log("Kein Heimnetz gefunden.")
        return []
    log("Suche im Netz " + ", ".join(p + "0/24" for p in pres) + " …")
    hosts = [p + str(i) for p in pres for i in range(1, 255)]
    with ThreadPoolExecutor(max_workers=128) as ex:
        hits = [h for h, ok in zip(hosts, ex.map(lambda h: port_open(h, 5555), hosts)) if ok]
    found = []
    for ip in sorted(hits, key=lambda x: tuple(int(n) for n in x.split("."))):
        name = host_name(ip)
        meintv = port_open(ip, 8765, 0.4)
        found.append({"ip": ip, "name": name, "meintv": meintv})
    log(f"{len(found)} Android-Gerät(e) gefunden.")
    return found


# ---------------------------------------------------------------- scrcpy (Bildschirm der Box am PC)

def find_scrcpy():
    exe = "scrcpy.exe" if os.name == "nt" else "scrcpy"
    if os.path.isdir(SCRCPY_DIR):
        for root, _dirs, files in os.walk(SCRCPY_DIR):
            if exe in files:
                return os.path.join(root, exe)
    return shutil.which("scrcpy")


def download_scrcpy(log):
    """Lädt einmalig die neueste scrcpy-Version (Windows 64 Bit) von GitHub."""
    log("scrcpy wird einmalig von GitHub heruntergeladen …")
    try:
        req = urllib.request.Request(SCRCPY_API, headers={"User-Agent": "TVBox-Manager", "Accept": "application/vnd.github+json"})
        with urllib.request.urlopen(req, timeout=30) as r:
            rel = json.load(r)
        asset = next((a for a in rel.get("assets", [])
                      if "win64" in a.get("name", "") and a.get("name", "").endswith(".zip")), None)
        if not asset:
            raise RuntimeError("keine Windows-Datei in der neuesten Version")
        name, url = asset["name"], asset["browser_download_url"]
    except Exception as e:
        # Ersatz, falls GitHub die Abfrage begrenzt
        log(f"Neueste Version nicht abrufbar ({e}) – nehme v3.3.1.")
        rel = {"tag_name": "v3.3.1"}
        name = "scrcpy-win64-v3.3.1.zip"
        url = "https://github.com/Genymobile/scrcpy/releases/download/v3.3.1/" + name
    tmp = os.path.join(tempfile.gettempdir(), name)
    urllib.request.urlretrieve(url, tmp)
    with zipfile.ZipFile(tmp) as z:
        z.extractall(SCRCPY_DIR)
    os.remove(tmp)
    log(f"scrcpy {rel.get('tag_name', '')} ist bereit.")
    return find_scrcpy()


class Adb:
    def __init__(self, log):
        self.log = log
        self.path = find_adb()
        self.serial = None

    def ready(self):
        if not self.path:
            self.path = download_adb(self.log)
        return self.path

    def run(self, args, timeout=300, device=True):
        cmd = [self.ready()]
        if device and self.serial:
            cmd += ["-s", self.serial]
        cmd += args
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                               timeout=timeout, creationflags=NO_WINDOW)
            return p.returncode, (p.stdout + p.stderr).strip()
        except subprocess.TimeoutExpired:
            return 1, "Zeitüberschreitung"
        except Exception as e:
            return 1, str(e)

    def run_bytes(self, args, timeout=60):
        cmd = [self.ready(), "-s", self.serial] + args
        p = subprocess.run(cmd, capture_output=True, timeout=timeout, creationflags=NO_WINDOW)
        return p.returncode, p.stdout

    def connect(self, ip, wait=True):
        target = ip if ":" in ip else ip + ":5555"
        self.serial = target
        code, out = self.run(["connect", target], timeout=20, device=False)
        if "connected" not in out.lower():
            return False, out or "Keine Antwort"
        state = ""
        for _ in range(10 if wait else 2):
            _, state = self.run(["get-state"], timeout=10)
            if state.strip() == "device":
                return True, "Verbunden mit " + target
            if "unauthorized" in state:
                time.sleep(2)
                continue
            time.sleep(1)
        if "unauthorized" in state:
            return False, "Bitte am Fernseher „USB-Debugging zulassen“ bestätigen (Haken bei „Immer erlauben“) und erneut verbinden."
        return False, state

    def prop(self, name):
        _, out = self.run(["shell", "getprop", name], timeout=10)
        return out.strip()

    def is_connected(self):
        if not self.serial:
            return False
        _, state = self.run(["get-state"], timeout=10)
        return state.strip() == "device"


# ---------------------------------------------------------------- Oberfläche

class App:
    def __init__(self, root, start_files):
        self.root = root
        self.conf = load_conf()
        self.conf.setdefault("box_dir", "/sdcard/Download")
        self.adb = Adb(self.log)
        self.busy = False

        root.title("TVBox-Manager")
        root.geometry("780x660")
        root.minsize(640, 520)
        style = ttk.Style()
        try:
            style.theme_use("vista" if os.name == "nt" else "clam")
        except Exception:
            pass
        style.configure("Big.TButton", font=("Segoe UI", 11), padding=10)

        # Gerät
        top = ttk.LabelFrame(root, text=" Gerät ", padding=10)
        top.pack(fill="x", padx=10, pady=(10, 5))
        self.dev_var = tk.StringVar()
        self.dev_box = ttk.Combobox(top, textvariable=self.dev_var, state="readonly", width=40, font=("Segoe UI", 11))
        self.dev_box.grid(row=0, column=0, padx=(0, 8))
        ttk.Button(top, text="Verbinden", command=self.connect).grid(row=0, column=1, padx=3)
        ttk.Button(top, text="🔍 Box suchen", command=self.search_devices).grid(row=0, column=2, padx=3)
        ttk.Button(top, text="+ IP eingeben", command=self.add_device).grid(row=0, column=3, padx=3)
        ttk.Button(top, text="Entfernen", command=self.remove_device).grid(row=0, column=4, padx=3)
        self.status = tk.Label(top, text="● nicht verbunden", fg="#c03030", font=("Segoe UI", 11, "bold"))
        self.status.grid(row=1, column=0, columnspan=5, sticky="w", pady=(8, 0))

        # Aktionen
        act = ttk.LabelFrame(root, text=" Aktionen ", padding=10)
        act.pack(fill="x", padx=10, pady=5)
        buttons = [
            ("📦  APK installieren …", self.install_dialog),
            ("🔁  Letzte APK nochmal", self.install_last),
            ("📁  Datei auf Box kopieren …", self.push_dialog),
            ("🗂  Dateien auf der Box …", self.files_window),
            ("📱  Installierte Apps …", self.apps_window),
            ("🖼  Screenshot", self.screenshot),
            ("🖥  Bildschirm anzeigen", self.mirror),
            ("🤝  Meine-KI-Helfer …", self.helfer_dialog),
            ("🔄  Box neu starten", self.reboot),
        ]
        for i, (t, fn) in enumerate(buttons):
            ttk.Button(act, text=t, style="Big.TButton", command=fn).grid(row=i // 3, column=i % 3, sticky="ew", padx=4, pady=4)
        for c in range(3):
            act.columnconfigure(c, weight=1)

        # Text senden
        txt = ttk.LabelFrame(root, text=" Text an die Box senden (z. B. Link oder Passwort in ein Eingabefeld) ", padding=10)
        txt.pack(fill="x", padx=10, pady=5)
        self.text_var = tk.StringVar()
        e = ttk.Entry(txt, textvariable=self.text_var, font=("Segoe UI", 11))
        e.pack(side="left", fill="x", expand=True, padx=(0, 8))
        e.bind("<Return>", lambda _: self.send_text())
        ttk.Button(txt, text="Senden", command=self.send_text).pack(side="left")

        # Protokoll
        logf = ttk.LabelFrame(root, text=" Protokoll ", padding=6)
        logf.pack(fill="both", expand=True, padx=10, pady=(5, 10))
        self.logbox = ScrolledText(logf, height=10, font=("Consolas", 10), state="disabled")
        self.logbox.pack(fill="both", expand=True)

        self.refresh_devices()
        self.log("Willkommen! Tipp: APK-Dateien auf die TVBox-Manager.exe ziehen = direkt installieren.")
        if not self.conf["devices"]:
            self.log("Noch kein Gerät gespeichert – suche automatisch im Heimnetz …")
            root.after(400, self.search_devices)
        else:
            self.connect(then_install=start_files)

    # ---------- Hilfen

    def log(self, msg):
        def w():
            self.logbox.configure(state="normal")
            self.logbox.insert("end", time.strftime("%H:%M:%S  ") + msg + "\n")
            self.logbox.see("end")
            self.logbox.configure(state="disabled")
        self.root.after(0, w)

    def set_status(self, ok, text):
        self.root.after(0, lambda: self.status.configure(text=("● " if ok else "● ") + text, fg="#2a8a2a" if ok else "#c03030"))

    def bg(self, fn):
        if self.busy:
            self.log("Bitte warten – es läuft noch ein Vorgang.")
            return
        self.busy = True

        def wrap():
            try:
                fn()
            except Exception as e:
                self.log("Fehler: " + str(e))
            finally:
                self.busy = False
        threading.Thread(target=wrap, daemon=True).start()

    def when_free(self, fn):
        """Führt fn im GUI-Thread aus, sobald der laufende Vorgang fertig ist."""
        def wait():
            while self.busy:
                time.sleep(0.2)
            self.root.after(0, fn)
        threading.Thread(target=wait, daemon=True).start()

    def ensure(self):
        if self.adb.is_connected():
            return True
        dev = self.current_device()
        if not dev:
            self.log("Kein Gerät ausgewählt.")
            return False
        ok, msg = self.adb.connect(dev["ip"])
        if not ok:
            ok = self.rediscover(dev)
            msg = "Verbunden mit " + dev["ip"] if ok else msg
        self.set_status(ok, msg if ok else "nicht verbunden")
        if not ok:
            self.log(msg)
        return ok

    def rediscover(self, dev):
        """Hat die Box eine neue IP bekommen? Im Netz suchen und anhand der Seriennummer wiederfinden."""
        sn = dev.get("serial")
        if not sn:
            return False
        self.log("Box nicht erreichbar – vielleicht neue IP. Suche sie im Netz …")
        for f in scan_network(self.log):
            if f["ip"] == dev["ip"]:
                continue
            ok, _ = self.adb.connect(f["ip"], wait=False)
            if ok and self.adb.prop("ro.serialno") == sn:
                self.log(f'✔ Box gefunden unter neuer IP {f["ip"]} – gespeichert.')
                dev["ip"] = f["ip"]
                save_conf(self.conf)
                self.root.after(0, self.refresh_devices)
                return True
            self.adb.run(["disconnect", f["ip"] + ":5555"], timeout=10, device=False)
        self.log("Box im Netz nicht gefunden.")
        return False

    def search_devices(self):
        def job():
            self.adb.ready()
            found = scan_network(self.log)
            self.root.after(0, lambda: self.pick_found(found))
        self.bg(job)

    def pick_found(self, found):
        if not found:
            messagebox.showinfo(
                "Keine Box gefunden",
                "Im Heimnetz wurde kein Android-Gerät mit aktivem ADB gefunden.\n\n"
                "An der Box prüfen: Entwickleroptionen → „USB-Debugging“ bzw. „ADB über Netzwerk“ an.\n"
                "Oder mit „+ IP eingeben“ die Adresse von Hand eintragen.")
            return
        win = tk.Toplevel(self.root)
        win.title("Gefundene Geräte")
        win.geometry("480x320")
        ttk.Label(win, text="Gerät auswählen und „Übernehmen“ klicken:", padding=8).pack(anchor="w")
        lb = tk.Listbox(win, font=("Segoe UI", 11))
        lb.pack(fill="both", expand=True, padx=8)
        known = {d["ip"] for d in self.conf["devices"]}
        for f in found:
            t = f["ip"] + ("  –  " + f["name"] if f["name"] else "")
            if f["meintv"]:
                t += "   (MeinTV läuft)"
            if f["ip"] in known:
                t += "   ✓ gespeichert"
            lb.insert("end", t)
        lb.selection_set(0)

        def take():
            i = lb.curselection()
            if not i:
                return
            f = found[i[0]]
            win.destroy()
            existing = [n for n, d in enumerate(self.conf["devices"]) if d["ip"] == f["ip"]]
            if existing:
                self.conf["last"] = existing[0]
            else:
                name = simpledialog.askstring("Name", "Name für das Gerät:",
                                              initialvalue=f["name"] or "TV-Box", parent=self.root) or "TV-Box"
                self.conf["devices"].append({"name": name, "ip": f["ip"]})
                self.conf["last"] = len(self.conf["devices"]) - 1
            save_conf(self.conf)
            self.refresh_devices()
            self.connect()
        lb.bind("<Double-Button-1>", lambda _: take())
        ttk.Button(win, text="Übernehmen", command=take).pack(pady=8)

    def current_device(self):
        i = self.dev_box.current()
        if 0 <= i < len(self.conf["devices"]):
            return self.conf["devices"][i]
        return None

    # ---------- Geräte

    def refresh_devices(self):
        devs = self.conf["devices"]
        self.dev_box["values"] = [f'{d["name"]}  –  {d["ip"]}' for d in devs]
        if devs:
            self.dev_box.current(min(self.conf.get("last", 0), len(devs) - 1))

    def add_device(self):
        ip = simpledialog.askstring("Neues Gerät",
                                    "IP-Adresse der TV-Box (steht in der FRITZ!Box unter Heimnetz → Netzwerk):\n\nz. B. 192.168.178.25",
                                    parent=self.root)
        if not ip:
            return
        name = simpledialog.askstring("Neues Gerät", "Name für das Gerät:", initialvalue="TV-Box", parent=self.root) or "TV-Box"
        self.conf["devices"].append({"name": name, "ip": ip.strip()})
        self.conf["last"] = len(self.conf["devices"]) - 1
        save_conf(self.conf)
        self.refresh_devices()
        self.connect()

    def remove_device(self):
        i = self.dev_box.current()
        if i < 0:
            return
        if messagebox.askyesno("Entfernen", "Gerät aus der Liste entfernen?"):
            self.conf["devices"].pop(i)
            self.conf["last"] = 0
            save_conf(self.conf)
            self.refresh_devices()
            if not self.conf["devices"]:
                self.dev_var.set("")

    def connect(self, then_install=None):
        dev = self.current_device()
        if not dev:
            return
        self.conf["last"] = self.dev_box.current()
        save_conf(self.conf)

        def job():
            self.adb.ready()
            self.log(f'Verbinde mit {dev["name"]} ({dev["ip"]}) …')
            ok, msg = self.adb.connect(dev["ip"])
            if not ok and "Debugging zulassen" not in msg and self.rediscover(dev):
                ok, msg = True, "Verbunden mit " + dev["ip"]
            self.set_status(ok, msg if ok else "nicht verbunden")
            self.log(msg)
            if ok and not dev.get("serial"):
                sn = self.adb.prop("ro.serialno")
                if sn:
                    dev["serial"] = sn
                    save_conf(self.conf)
            if not ok:
                self.log("Prüfen: Box an? Entwickleroptionen → „USB-Debugging“ / „ADB über Netzwerk“ an? Richtige IP?")
                return
            _, model = self.adb.run(["shell", "getprop", "ro.product.model"])
            _, ver = self.adb.run(["shell", "getprop", "ro.build.version.release"])
            self.log(f"Gerät: {model}  ·  Android {ver}")
            for f in then_install or []:
                self._install(f)
        self.bg(job)

    # ---------- Installieren

    def _install(self, path):
        name = os.path.basename(path)
        self.log(f"Installiere {name} …")
        code, out = self.adb.run(["install", "-r", path], timeout=600)
        if "Success" in out:
            self.log(f"✔ {name} installiert.")
            self.conf["last_apk"] = path
            save_conf(self.conf)
            return
        m = re.search(r"Package (\S+) signatures do not match", out) or \
            re.search(r"INSTALL_FAILED_UPDATE_INCOMPATIBLE.*?Package (\S+)", out)
        if m:
            pkg = m.group(1)
            ask = {}
            ev = threading.Event()

            def q():
                ask["yes"] = messagebox.askyesno(
                    "Andere Signatur",
                    f"{pkg} ist mit einem anderen Schlüssel installiert.\n\n"
                    "Alte Version deinstallieren und neu installieren?\n(Die Daten dieser App gehen dabei verloren.)")
                ev.set()
            self.root.after(0, q)
            ev.wait()
            if ask.get("yes"):
                self.adb.run(["uninstall", pkg])
                code, out = self.adb.run(["install", "-r", path], timeout=600)
                if "Success" in out:
                    self.log(f"✔ {name} neu installiert.")
                    self.conf["last_apk"] = path
                    save_conf(self.conf)
                    return
        self.log(f"✘ Installation fehlgeschlagen: {out[-400:]}")

    def install_dialog(self):
        files = filedialog.askopenfilenames(title="APK auswählen", initialdir=self.conf.get("last_dir") or None,
                                            filetypes=[("Android-Apps", "*.apk"), ("Alle Dateien", "*.*")])
        if not files:
            return
        self.conf["last_dir"] = os.path.dirname(files[0])
        save_conf(self.conf)

        def job():
            if self.ensure():
                for f in files:
                    self._install(f)
        self.bg(job)

    def install_last(self):
        p = self.conf.get("last_apk")
        if not p or not os.path.exists(p):
            messagebox.showinfo("Letzte APK", "Noch keine APK installiert – bitte „APK installieren …“ nutzen.")
            return

        def job():
            if self.ensure():
                self._install(p)
        self.bg(job)

    # ---------- Meine-KI-Helfer (leichte Arbeiten auf der Box)

    HELFER_APK_URL = "https://github.com/tinoknopp-rgb/MeineKI-Helfer-Updates/releases/latest/download/MeineKI-Helfer.apk"

    def helfer_dialog(self):
        if not messagebox.askyesno(
                "Meine-KI-Helfer",
                "Den Meine-KI-Helfer auf die TV-Box installieren und starten?\n\n"
                "Er nimmt deiner KI leichte Arbeiten ab (Internet-Recherche, Webseiten lesen, PDF-Text) "
                "und läuft im Hintergrund auf der Box. Meine KI findet ihn danach im Netzwerk."):
            return

        def job():
            if not self.ensure():
                return
            tmp = os.path.join(tempfile.gettempdir(), "MeineKI-Helfer.apk")
            self.log("Lade neueste Helfer-App herunter …")
            try:
                req = urllib.request.Request(self.HELFER_APK_URL, headers={"User-Agent": "TVBox-Manager"})
                with urllib.request.urlopen(req, timeout=120) as r, open(tmp, "wb") as f:
                    shutil.copyfileobj(r, f)
            except Exception as e:
                self.log("✘ Konnte die Helfer-App nicht laden: " + str(e))
                self.log("  Ist „MeineKI-Helfer“ schon gebaut und veröffentlicht? (Repo → Releases → neueste)")
                return
            self._install(tmp)
            _, out = self.adb.run(["shell", "pm", "list", "packages", "-3"])
            pkg = next((ln.split(":", 1)[1].strip() for ln in out.splitlines() if "helfer" in ln.lower()), "")
            if pkg:
                self.log("Starte den Helfer …")
                self.adb.run(["shell", "monkey", "-p", pkg, "-c", "android.intent.category.LEANBACK_LAUNCHER", "1"])
                self.adb.run(["shell", "monkey", "-p", pkg, "-c", "android.intent.category.LAUNCHER", "1"])
            dev = self.current_device() or {}
            ip = (dev.get("ip", "") or "").split(":")[0]
            self.log(f"✔ Fertig. Der Helfer läuft auf {ip}:8790.")
            self.log("  In Meine KI → 🤝 Helfer → „🔎 Helfer suchen“ → aufnehmen.")
        self.bg(job)

    # ---------- Dateien

    def push_dialog(self):
        files = filedialog.askopenfilenames(title="Datei(en) auf die Box kopieren", initialdir=self.conf.get("last_dir") or None)
        if not files:
            return
        target = self.conf.get("box_dir", "/sdcard/Download")

        def job():
            if not self.ensure():
                return
            for f in files:
                self.log(f"Kopiere {os.path.basename(f)} nach {target} …")
                code, out = self.adb.run(["push", f, target + "/"], timeout=1800)
                self.log("✔ kopiert." if code == 0 else "✘ " + out[-300:])
        self.bg(job)

    def files_window(self):
        FilesWindow(self)

    def apps_window(self):
        AppsWindow(self)

    def screenshot(self):
        def job():
            if not self.ensure():
                return
            code, data = self.adb.run_bytes(["exec-out", "screencap", "-p"])
            if code != 0 or not data:
                self.log("✘ Screenshot fehlgeschlagen.")
                return
            folder = os.path.join(os.path.expanduser("~"), "Pictures")
            os.makedirs(folder, exist_ok=True)
            path = os.path.join(folder, time.strftime("TVBox_%Y-%m-%d_%H-%M-%S.png"))
            with open(path, "wb") as f:
                f.write(data)
            self.log("✔ Screenshot gespeichert: " + path)
            if os.name == "nt":
                os.startfile(path)
        self.bg(job)

    def mirror(self):
        """Zeigt den Bildschirm der Box in einem Fenster – mit Maus und Tastatur bedienbar."""
        dev = self.current_device() or {}

        def job():
            if not self.ensure():
                return
            exe = find_scrcpy() or download_scrcpy(self.log)
            if not exe:
                self.log("✘ scrcpy nicht gefunden.")
                return
            env = dict(os.environ)
            env["ADB"] = self.adb.ready()  # gleiche adb wie der Manager – sonst trennen sich die Verbindungen
            logfile = os.path.join(APP_DIR, "scrcpy.log")
            title = "TV-Box – " + dev.get("name", "Box")
            self.log("🖥 Bildschirm wird geöffnet …")
            with open(logfile, "w", encoding="utf-8", errors="replace") as lf:
                p = subprocess.Popen([exe, "-s", self.adb.serial, "--window-title", title],
                                     cwd=os.path.dirname(exe), env=env, stdout=lf, stderr=subprocess.STDOUT,
                                     creationflags=NO_WINDOW)
            time.sleep(4)
            if p.poll() is not None and p.returncode != 0:
                try:
                    with open(logfile, encoding="utf-8", errors="replace") as f:
                        tail = f.read()[-500:]
                except Exception:
                    tail = ""
                self.log("✘ Bildschirm konnte nicht geöffnet werden: " + tail.strip())
                return
            self.log("✔ Bildschirm offen. Maus = Fernbedienung · Rechtsklick = Zurück · Mittelklick = Home · "
                     "Tastatur = Texteingabe · APK ins Fenster ziehen = installieren · Dateien hineinziehen = nach /sdcard/Download")
        self.bg(job)

    def reboot(self):
        if not messagebox.askyesno("Neu starten", "TV-Box jetzt neu starten?"):
            return

        def job():
            if self.ensure():
                self.adb.run(["reboot"], timeout=20)
                self.set_status(False, "Box startet neu …")
                self.log("Box startet neu. In ca. 1 Minute wieder „Verbinden“ klicken.")
        self.bg(job)

    def send_text(self):
        t = self.text_var.get()
        if not t:
            return
        if any(ord(ch) > 127 for ch in t):
            self.log("Hinweis: Umlaute/Sonderzeichen außerhalb ASCII kann ADB nicht tippen – dafür die Handy-Seite von MeinTV nutzen.")

        def esc(s):
            out = ""
            for ch in s:
                if ch == " ":
                    out += "%s"
                elif ch in "\\\"'()<>|;&*~`$!?#[]{}^%":
                    out += "\\" + ch
                else:
                    out += ch
            return out

        def job():
            if self.ensure():
                code, out = self.adb.run(["shell", "input text " + esc(t)])
                self.log("✔ Text gesendet." if code == 0 else "✘ " + out)
        self.bg(job)


class FilesWindow:
    def __init__(self, app):
        self.app = app
        self.win = tk.Toplevel(app.root)
        self.win.title("Dateien auf der Box")
        self.win.geometry("620x460")
        bar = ttk.Frame(self.win, padding=6)
        bar.pack(fill="x")
        self.dir_var = tk.StringVar(value=app.conf.get("box_dir", "/sdcard/Download"))
        ttk.Entry(bar, textvariable=self.dir_var, font=("Segoe UI", 10)).pack(side="left", fill="x", expand=True)
        ttk.Button(bar, text="Öffnen", command=self.load).pack(side="left", padx=4)
        ttk.Button(bar, text="⬆", width=3, command=self.up).pack(side="left")
        self.lb = tk.Listbox(self.win, font=("Segoe UI", 11), selectmode="extended")
        self.lb.pack(fill="both", expand=True, padx=6)
        self.lb.bind("<Double-Button-1>", lambda _: self.open_sel())
        btns = ttk.Frame(self.win, padding=6)
        btns.pack(fill="x")
        for t, fn in [("📦 Installieren (APK)", self.install), ("⬇ Auf PC holen", self.pull),
                      ("⬆ Hierher kopieren …", self.push), ("🗑 Löschen", self.delete), ("↻", self.load)]:
            ttk.Button(btns, text=t, command=fn).pack(side="left", padx=3)
        self.entries = []
        self.load()

    def path(self, name):
        return self.dir_var.get().rstrip("/") + "/" + name

    def selected(self):
        return [self.entries[i] for i in self.lb.curselection()]

    def load(self):
        d = self.dir_var.get().rstrip("/") or "/"
        self.app.conf["box_dir"] = d
        save_conf(self.app.conf)

        def job():
            if not self.app.ensure():
                return
            code, out = self.app.adb.run(["shell", f"ls -1p '{d}'"])
            items = [x for x in out.splitlines() if x and "No such file" not in x and "Permission denied" not in x]
            items.sort(key=lambda x: (not x.endswith("/"), x.lower()))

            def fill():
                self.entries = items
                self.lb.delete(0, "end")
                for x in items:
                    self.lb.insert("end", ("📁 " if x.endswith("/") else ("📦 " if x.lower().endswith(".apk") else "📄 ")) + x)
            self.win.after(0, fill)
        self.app.bg(job)

    def up(self):
        d = self.dir_var.get().rstrip("/")
        self.dir_var.set(d.rsplit("/", 1)[0] or "/")
        self.load()

    def open_sel(self):
        s = self.selected()
        if s and s[0].endswith("/"):
            self.dir_var.set(self.path(s[0].rstrip("/")))
            self.load()
        elif s and s[0].lower().endswith(".apk"):
            self.install()

    def install(self):
        apks = [x for x in self.selected() if x.lower().endswith(".apk")]
        if not apks:
            messagebox.showinfo("Installieren", "Bitte eine APK-Datei auswählen.", parent=self.win)
            return

        def job():
            for a in apks:
                src = self.path(a)
                self.app.log(f"Installiere {a} von der Box …")
                cmd = f"cp '{src}' /data/local/tmp/_i.apk && pm install -r /data/local/tmp/_i.apk; rm -f /data/local/tmp/_i.apk"
                code, out = self.app.adb.run(["shell", cmd], timeout=600)
                self.app.log(f"✔ {a} installiert." if "Success" in out else "✘ " + out[-300:])
        self.app.bg(job)

    def pull(self):
        sel = [x for x in self.selected() if not x.endswith("/")]
        if not sel:
            return
        folder = filedialog.askdirectory(title="Zielordner auf dem PC", parent=self.win)
        if not folder:
            return

        def job():
            for x in sel:
                code, out = self.app.adb.run(["pull", self.path(x), folder], timeout=1800)
                self.app.log(f"✔ {x} geholt." if code == 0 else "✘ " + out[-300:])
        self.app.bg(job)

    def push(self):
        files = filedialog.askopenfilenames(title="Dateien auf die Box kopieren", parent=self.win)
        if not files:
            return
        d = self.dir_var.get().rstrip("/")

        def job():
            for f in files:
                self.app.log(f"Kopiere {os.path.basename(f)} …")
                code, out = self.app.adb.run(["push", f, d + "/"], timeout=1800)
                self.app.log("✔ kopiert." if code == 0 else "✘ " + out[-300:])
            self.app.when_free(self.load)
        self.app.bg(job)

    def delete(self):
        sel = [x for x in self.selected() if not x.endswith("/")]
        if not sel or not messagebox.askyesno("Löschen", f"{len(sel)} Datei(en) auf der Box löschen?", parent=self.win):
            return

        def job():
            for x in sel:
                self.app.adb.run(["shell", f"rm -f '{self.path(x)}'"])
            self.app.log(f"✔ {len(sel)} Datei(en) gelöscht.")
            self.app.when_free(self.load)
        self.app.bg(job)


class AppsWindow:
    def __init__(self, app):
        self.app = app
        self.win = tk.Toplevel(app.root)
        self.win.title("Installierte Apps (selbst installierte)")
        self.win.geometry("560x500")
        bar = ttk.Frame(self.win, padding=6)
        bar.pack(fill="x")
        ttk.Label(bar, text="Filter:").pack(side="left")
        self.filter = tk.StringVar()
        self.filter.trace_add("write", lambda *_: self.fill())
        ttk.Entry(bar, textvariable=self.filter).pack(side="left", fill="x", expand=True, padx=4)
        self.lb = tk.Listbox(self.win, font=("Segoe UI", 11))
        self.lb.pack(fill="both", expand=True, padx=6)
        btns = ttk.Frame(self.win, padding=6)
        btns.pack(fill="x")
        for t, fn in [("▶ Starten", self.start), ("🗑 Deinstallieren", self.uninstall),
                      ("💾 APK auf PC sichern", self.backup), ("↻", self.load)]:
            ttk.Button(btns, text=t, command=fn).pack(side="left", padx=3)
        self.pkgs = []
        self.shown = []
        self.load()

    def load(self):
        def job():
            if not self.app.ensure():
                return
            _, out = self.app.adb.run(["shell", "pm list packages -3"])
            pk = sorted(l.replace("package:", "").strip() for l in out.splitlines() if l.startswith("package:"))
            self.pkgs = pk
            self.win.after(0, self.fill)
        self.app.bg(job)

    def fill(self):
        f = self.filter.get().lower()
        self.shown = [p for p in self.pkgs if f in p.lower()]
        self.lb.delete(0, "end")
        for p in self.shown:
            self.lb.insert("end", p)

    def sel(self):
        i = self.lb.curselection()
        return self.shown[i[0]] if i else None

    def start(self):
        p = self.sel()
        if p:
            self.app.bg(lambda: self.app.log(
                "▶ " + p + " gestartet" if self.app.adb.run(
                    ["shell", "monkey", "-p", p, "-c", "android.intent.category.LEANBACK_LAUNCHER", "1"])[0] == 0
                or self.app.adb.run(["shell", "monkey", "-p", p, "-c", "android.intent.category.LAUNCHER", "1"])[0] == 0
                else "✘ " + p + " ließ sich nicht starten"))

    def uninstall(self):
        p = self.sel()
        if not p or not messagebox.askyesno("Deinstallieren", f"{p} wirklich deinstallieren?", parent=self.win):
            return

        def job():
            _, out = self.app.adb.run(["uninstall", p])
            self.app.log(("✔ " + p + " deinstalliert.") if "Success" in out else "✘ " + out)
            self.app.when_free(self.load)
        self.app.bg(job)

    def backup(self):
        p = self.sel()
        if not p:
            return
        folder = filedialog.askdirectory(title="Zielordner auf dem PC", parent=self.win)
        if not folder:
            return

        def job():
            _, out = self.app.adb.run(["shell", "pm", "path", p])
            paths = [l.replace("package:", "").strip() for l in out.splitlines() if l.startswith("package:")]
            if not paths:
                self.app.log("✘ Pfad nicht gefunden.")
                return
            target = os.path.join(folder, p + ".apk")
            code, out = self.app.adb.run(["pull", paths[0], target], timeout=600)
            self.app.log(("✔ gesichert: " + target) if code == 0 else "✘ " + out[-300:])
        self.app.bg(job)


def main():
    files = [f for f in sys.argv[1:] if f.lower().endswith(".apk") and os.path.exists(f)]
    root = tk.Tk()
    App(root, files)
    root.mainloop()


if __name__ == "__main__":
    main()
