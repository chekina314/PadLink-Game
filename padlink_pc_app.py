"""
PadLink Receiver - application Windows avec fenetre.
Recoit les messages de l'appli Android PadLink (UDP / TCP / WebSocket)
et cree une manette Xbox 360 virtuelle (ViGEmBus) + controle de la souris.
"""
import base64
import ctypes
import hashlib
import json
import subprocess
import socket
import struct
import threading
import time
import tkinter as tk
import os
import sys
import webbrowser
from collections import deque
from tkinter import ttk

try:
    import serial  # pyserial (Bluetooth via port COM)
except Exception:  # noqa
    serial = None

try:
    import vgamepad as vg
    VG_IMPORT_ERROR = None
except Exception as e:  # noqa
    vg = None
    VG_IMPORT_ERROR = str(e)

VIGEM_URL = "https://github.com/nefarius/ViGEmBus/releases"
APP_NAME = "PadLink Receiver"
CONFIG_DIR = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "PadLinkReceiver")
CONFIG_FILE = os.path.join(CONFIG_DIR, "config.json")
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def load_config():
    try:
        with open(CONFIG_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_config(cfg):
    try:
        os.makedirs(CONFIG_DIR, exist_ok=True)
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(cfg, f)
    except Exception:
        pass


def ensure_firewall(port, cfg):
    """Ouvre le port dans le pare-feu Windows (une seule fois, avec confirmation UAC)."""
    if cfg.get("fw_port") == port:
        return
    cmd = (f'netsh advfirewall firewall add rule name="PadLink Receiver TCP {port}" dir=in action=allow '
           f'protocol=TCP localport={port} & netsh advfirewall firewall add rule '
           f'name="PadLink Receiver UDP {port}" dir=in action=allow protocol=UDP localport={port}')
    try:
        if ctypes.windll.shell32.IsUserAnAdmin():
            subprocess.run(cmd, shell=True, capture_output=True)
        else:
            ctypes.windll.shell32.ShellExecuteW(None, "runas", "cmd.exe", f"/c {cmd}", None, 0)
        cfg["fw_port"] = port
        save_config(cfg)
    except Exception:
        pass


def autostart_command():
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}"'
    exe = sys.executable
    pyw = os.path.join(os.path.dirname(exe), "pythonw.exe")
    return f'"{pyw if os.path.exists(pyw) else exe}" "{os.path.abspath(__file__)}"'


def set_autostart(enabled):
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
            if enabled:
                winreg.SetValueEx(k, "PadLinkReceiver", 0, winreg.REG_SZ, autostart_command())
            else:
                try:
                    winreg.DeleteValue(k, "PadLinkReceiver")
                except FileNotFoundError:
                    pass
    except Exception:
        pass


def detect_bt_com():
    """Cherche un port COM Bluetooth (Standard Serial over Bluetooth link)."""
    if serial is None:
        return ""
    try:
        from serial.tools import list_ports
        for p in list_ports.comports():
            if "bluetooth" in (p.description or "").lower():
                return p.device
    except Exception:
        pass
    return ""


def build_button_map():
    B = vg.XUSB_BUTTON
    m = {}

    def add(names, btn):
        for n in names:
            m[n] = btn

    add(["A", "CROSS", "CROIX"], B.XUSB_GAMEPAD_A)
    add(["B", "CIRCLE", "ROND"], B.XUSB_GAMEPAD_B)
    add(["X", "SQUARE", "CARRE"], B.XUSB_GAMEPAD_X)
    add(["Y", "TRIANGLE"], B.XUSB_GAMEPAD_Y)
    add(["LB", "L1", "L"], B.XUSB_GAMEPAD_LEFT_SHOULDER)
    add(["RB", "R1", "R"], B.XUSB_GAMEPAD_RIGHT_SHOULDER)
    add(["L3"], B.XUSB_GAMEPAD_LEFT_THUMB)
    add(["R3"], B.XUSB_GAMEPAD_RIGHT_THUMB)
    add(["START", "MENU", "OPTIONS", "PLUS", "+"], B.XUSB_GAMEPAD_START)
    add(["BACK", "VIEW", "SELECT", "SHARE", "CREATE", "MINUS", "-", "TOUCHPAD"], B.XUSB_GAMEPAD_BACK)
    add(["HOME", "GUIDE", "PS", "XBOX"], B.XUSB_GAMEPAD_GUIDE)
    add(["DPAD_UP", "UP"], B.XUSB_GAMEPAD_DPAD_UP)
    add(["DPAD_DOWN", "DOWN"], B.XUSB_GAMEPAD_DPAD_DOWN)
    add(["DPAD_LEFT", "LEFT"], B.XUSB_GAMEPAD_DPAD_LEFT)
    add(["DPAD_RIGHT", "RIGHT"], B.XUSB_GAMEPAD_DPAD_RIGHT)
    return m


TRIG_L = {"LT", "L2", "ZL"}
TRIG_R = {"RT", "R2", "ZR"}

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_WHEEL = 0x0800


IGNORED = {"DPAD", "LS", "RS", "MUTE", "CAPTURE", "WASD", "MOUSE_AIM", "MOUSE_SCROLL_UP",
           "MOUSE_SCROLL_DOWN"}

VK = {"SPACE": 0x20, "ENTER": 0x0D, "ESC": 0x1B, "TAB": 0x09, "SHIFT": 0xA0, "CTRL": 0xA2,
      "ALT": 0xA4, "ARROW_UP": 0x26, "ARROW_DOWN": 0x28, "ARROW_LEFT": 0x25,
      "ARROW_RIGHT": 0x27, "F5": 0x74, "F9": 0x78, "MEDIA_PLAY": 0xB3, "VOL_UP": 0xAF,
      "VOL_DOWN": 0xAE}
for _c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789":
    VK[_c] = ord(_c)
KEY_COMBOS = {"CTRL_Z": ["CTRL", "Z"], "ALT_TAB": ["ALT", "TAB"]}
MOUSE_FLAGS = {"MOUSE_L": (0x0002, 0x0004), "MOUSE_R": (0x0008, 0x0010),
               "MOUSE_M": (0x0020, 0x0040)}
KEYEVENTF_KEYUP = 0x0002


def set_key(code, down):
    """code : nom sans 'KEY_' (ex: SPACE) ou MOUSE_L..."""
    u = ctypes.windll.user32
    if code in MOUSE_FLAGS:
        u.mouse_event(MOUSE_FLAGS[code][0 if down else 1], 0, 0, 0, 0)
        return
    keys = KEY_COMBOS.get(code, [code])
    for k in (keys if down else reversed(keys)):
        vk = VK.get(k)
        if vk:
            u.keybd_event(vk, 0, 0 if down else KEYEVENTF_KEYUP, 0)


def clamp(v, lo, hi):
    return max(lo, min(hi, v))


class Receiver:
    def __init__(self):
        self.running = False
        self.port = 5555
        self.invert_y = True
        self.mouse_sens = 1.5
        self.pad = None
        self.button_map = {}
        self.lock = threading.Lock()
        self.current = set()
        self.unknown = set()
        self.kb_held = set()
        self.mx = 0.0
        self.my = 0.0
        self.logs = deque(maxlen=200)
        self.last_msg = 0.0
        self.last_client = ""
        self.preview = {"lx": 0, "ly": 0, "rx": 0, "ry": 0, "lt": 0, "rt": 0, "btns": []}
        self.udp = None
        self.tcp = None
        self.name = socket.gethostname()

    def log(self, text):
        self.logs.append(time.strftime("%H:%M:%S ") + text)

    # ----- demarrage / arret -----
    def start(self, port, invert_y, com=""):
        if self.running:
            return None
        if vg is None:
            return f"Module vgamepad indisponible : {VG_IMPORT_ERROR}"
        try:
            self.pad = vg.VX360Gamepad()
        except Exception as e:
            return ("Pilote ViGEmBus introuvable. Installez-le puis redemarrez le PC.\n"
                    f"({e})")
        self.button_map = build_button_map()
        self.port = port
        self.invert_y = invert_y
        try:
            u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            u.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            u.bind(("0.0.0.0", port))
            t = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            t.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            t.bind(("0.0.0.0", port))
            t.listen(5)
        except OSError as e:
            return f"Impossible d'ouvrir le port {port} : {e}"
        self.udp, self.tcp = u, t
        self.running = True
        threading.Thread(target=self.udp_loop, args=(u,), daemon=True).start()
        threading.Thread(target=self.tcp_loop, args=(t,), daemon=True).start()
        self.log(f"Demarre sur le port {port} (UDP + TCP + WebSocket)")
        if com:
            if serial is None:
                self.log("Bluetooth : module pyserial absent")
            else:
                threading.Thread(target=self.bt_loop, args=(com,), daemon=True).start()
        return None

    def stop(self):
        self.running = False
        for s in (self.udp, self.tcp):
            try:
                s and s.close()
            except Exception:
                pass
        self.udp = self.tcp = None
        with self.lock:
            if self.pad:
                try:
                    self.pad.reset()
                    self.pad.update()
                except Exception:
                    pass
            self.pad = None
            self.current.clear()
        for k in list(self.kb_held):
            set_key(k, False)
        self.kb_held = set()
        self.log("Arrete")

    # ----- traitement -----
    def handle_state(self, d):
        btns = {str(x).upper() for x in d.get("btns", [])}
        want = set()
        kb_want = set()
        lt_b = rt_b = False
        for raw in btns:
            n = raw[3:] if raw.startswith("GP_") else raw
            if n in IGNORED or raw in IGNORED:
                continue
            if raw.startswith("KEY_") or raw.startswith("MOUSE_"):
                kb_want.add(raw[4:] if raw.startswith("KEY_") else raw)
            elif n in self.button_map:
                want.add(self.button_map[n])
            elif n in TRIG_L:
                lt_b = True
            elif n in TRIG_R:
                rt_b = True
            elif raw not in self.unknown:
                self.unknown.add(raw)
                self.log(f"Bouton inconnu : {raw}")
        for k in kb_want - self.kb_held:
            set_key(k, True)
        for k in self.kb_held - kb_want:
            set_key(k, False)
        self.kb_held = kb_want
        dp = d.get("dpad", {})
        B = vg.XUSB_BUTTON
        if dp.get("u"): want.add(B.XUSB_GAMEPAD_DPAD_UP)
        if dp.get("d"): want.add(B.XUSB_GAMEPAD_DPAD_DOWN)
        if dp.get("l"): want.add(B.XUSB_GAMEPAD_DPAD_LEFT)
        if dp.get("r"): want.add(B.XUSB_GAMEPAD_DPAD_RIGHT)

        sign = -1.0 if self.invert_y else 1.0
        lx = clamp(float(d.get("lx", 0)), -1, 1)
        ly = clamp(float(d.get("ly", 0)) * sign, -1, 1)
        rx = clamp(float(d.get("rx", 0)), -1, 1)
        ry = clamp(float(d.get("ry", 0)) * sign, -1, 1)
        lt = 1.0 if lt_b else clamp(float(d.get("lt", 0)), 0, 1)
        rt = 1.0 if rt_b else clamp(float(d.get("rt", 0)), 0, 1)
        self.preview = {"lx": lx, "ly": ly, "rx": rx, "ry": ry, "lt": lt, "rt": rt,
                        "btns": sorted(btns)}
        with self.lock:
            if not self.pad:
                return
            for b in self.current - want:
                self.pad.release_button(button=b)
            for b in want - self.current:
                self.pad.press_button(button=b)
            self.current = want
            self.pad.left_joystick_float(x_value_float=lx, y_value_float=ly)
            self.pad.right_joystick_float(x_value_float=rx, y_value_float=ry)
            self.pad.left_trigger_float(value_float=lt)
            self.pad.right_trigger_float(value_float=rt)
            self.pad.update()

    def handle_message(self, d, reply=None):
        self.last_msg = time.time()
        t = d.get("type")
        if t == "state":
            self.handle_state(d)
        elif t == "mouse_move":
            # on garde les fractions de pixel : plus de perte ni de saccades
            self.mx += float(d.get("dx", 0)) * self.mouse_sens
            self.my += float(d.get("dy", 0)) * self.mouse_sens
            ix, iy = int(self.mx), int(self.my)
            self.mx -= ix
            self.my -= iy
            if ix or iy:
                ctypes.windll.user32.mouse_event(MOUSEEVENTF_MOVE, ix, iy, 0, 0)
        elif t == "mouse_scroll":
            ctypes.windll.user32.mouse_event(
                MOUSEEVENTF_WHEEL, 0, 0, int(-float(d.get("dy", 0)) * 120), 0)
        elif t == "key":
            code = str(d.get("code", "")).upper()
            if code.startswith("KEY_"):
                set_key(code[4:], bool(d.get("down")))
            elif code.startswith("MOUSE_"):
                set_key(code, bool(d.get("down")))
        elif t == "hello":
            self.last_client = str(d.get("client", "PadLink"))
            self.log(f"Telephone connecte : {self.last_client}")
        elif t == "ping" and reply:
            reply(json.dumps({"type": "pong", "ts": d.get("ts")}).encode())

    def handle_line(self, line, reply=None):
        line = line.strip()
        if not line:
            return
        try:
            self.handle_message(json.loads(line), reply)
        except Exception as e:
            self.log(f"Message ignore : {e}")

    # ----- Bluetooth (port COM entrant de Windows) -----
    def bt_loop(self, com):
        warned = False
        while self.running:
            try:
                ser = serial.Serial(com, 115200, timeout=1)
            except Exception as e:
                if not warned:
                    self.log(f"Bluetooth : impossible d'ouvrir {com} ({e})")
                    warned = True
                time.sleep(3)
                continue
            warned = False
            self.log(f"Bluetooth : {com} ouvert, en attente du telephone")
            buf = b""
            try:
                while self.running:
                    data = ser.read(256)
                    if not data:
                        continue
                    buf += data
                    while b"\n" in buf:
                        line, buf = buf.split(b"\n", 1)
                        self.handle_line(line.decode("utf-8", "ignore"),
                                         lambda b: ser.write(b + b"\n"))
            except Exception as e:
                self.log(f"Bluetooth coupe : {e}")
            finally:
                try:
                    ser.close()
                except Exception:
                    pass
                time.sleep(1)

    # ----- UDP -----
    def udp_loop(self, s):
        while self.running:
            try:
                data, addr = s.recvfrom(4096)
            except OSError:
                break
            for line in data.decode("utf-8", "ignore").splitlines():
                try:
                    d = json.loads(line)
                except Exception:
                    continue
                if d.get("type") == "discover":
                    resp = {"name": f"PadLink PC ({self.name})", "port": self.port,
                            "protocol": "UDP", "platform": "PC"}
                    try:
                        s.sendto(json.dumps(resp).encode(), addr)
                    except OSError:
                        pass
                else:
                    self.handle_message(d, lambda b, a=addr: s.sendto(b, a))

    # ----- TCP / WebSocket -----
    @staticmethod
    def recv_exact(c, n):
        buf = b""
        while len(buf) < n:
            chunk = c.recv(n - len(buf))
            if not chunk:
                raise ConnectionError
            buf += chunk
        return buf

    def ws_loop(self, c, first):
        data = first
        while b"\r\n\r\n" not in data:
            data += c.recv(1024)
        key = ""
        for l in data.split(b"\r\n\r\n")[0].decode("latin1").split("\r\n"):
            if l.lower().startswith("sec-websocket-key:"):
                key = l.split(":", 1)[1].strip()
        acc = base64.b64encode(hashlib.sha1(
            (key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
        c.sendall(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                   f"Connection: Upgrade\r\nSec-WebSocket-Accept: {acc}\r\n\r\n").encode())
        while self.running:
            h = self.recv_exact(c, 2)
            op = h[0] & 0x0F
            masked = h[1] & 0x80
            ln = h[1] & 0x7F
            if ln == 126:
                ln = struct.unpack(">H", self.recv_exact(c, 2))[0]
            elif ln == 127:
                ln = struct.unpack(">Q", self.recv_exact(c, 8))[0]
            mask = self.recv_exact(c, 4) if masked else b"\0\0\0\0"
            p = bytearray(self.recv_exact(c, ln))
            if masked:
                for i in range(ln):
                    p[i] ^= mask[i % 4]
            if op == 8:
                return
            if op == 1:
                self.handle_line(p.decode("utf-8", "ignore"))

    def tcp_client(self, c, addr):
        self.log(f"Connexion TCP de {addr[0]}")
        try:
            first = c.recv(4096)
            if first.startswith(b"GET "):
                self.ws_loop(c, first)
            else:
                buf = first
                while self.running:
                    while b"\n" in buf:
                        line, buf = buf.split(b"\n", 1)
                        self.handle_line(line.decode("utf-8", "ignore"),
                                         lambda b: c.sendall(b + b"\n"))
                    chunk = c.recv(4096)
                    if not chunk:
                        break
                    buf += chunk
        except Exception:
            pass
        finally:
            try:
                c.close()
            except Exception:
                pass
            self.log(f"Deconnexion de {addr[0]}")

    def tcp_loop(self, s):
        while self.running:
            try:
                c, addr = s.accept()
            except OSError:
                break
            c.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            threading.Thread(target=self.tcp_client, args=(c, addr), daemon=True).start()


def local_ips():
    ips = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ips.append(s.getsockname()[0])
        s.close()
    except Exception:
        pass
    try:
        for ip in socket.gethostbyname_ex(socket.gethostname())[2]:
            if ip not in ips and not ip.startswith("127."):
                ips.append(ip)
    except Exception:
        pass
    return ips or ["Aucune connexion reseau"]


class App(tk.Tk):
    BG = "#0B0E14"
    PANEL = "#121722"
    CYAN = "#00E5FF"
    TEXT = "#F1F5F9"
    MUTED = "#94A3B8"

    def __init__(self):
        super().__init__()
        self.title(APP_NAME)
        try:  # icone de la fenetre (icon.ico a cote du programme)
            base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
            ico = os.path.join(base, "icon.ico")
            if os.path.exists(ico):
                self.iconbitmap(ico)
        except Exception:
            pass
        self.configure(bg=self.BG)
        self.geometry("460x740")
        self.resizable(False, False)
        self.rx = Receiver()
        self.cfg = load_config()
        self.shown_logs = 0

        tk.Label(self, text="PADLINK RECEIVER", bg=self.BG, fg=self.CYAN,
                 font=("Segoe UI", 18, "bold")).pack(pady=(16, 2))
        tk.Label(self, text="Manette virtuelle pour PC", bg=self.BG, fg=self.MUTED,
                 font=("Segoe UI", 10)).pack()

        if vg is None:
            self.warn("Le module vgamepad est absent de cette version.")
        # carte IP
        card = tk.Frame(self, bg=self.PANEL, padx=14, pady=12)
        card.pack(fill="x", padx=16, pady=12)
        tk.Label(card, text="Entrez cette adresse dans PadLink :", bg=self.PANEL,
                 fg=self.MUTED, font=("Segoe UI", 9)).pack(anchor="w")
        self.ip_var = tk.StringVar(value="   ".join(local_ips()))
        tk.Label(card, textvariable=self.ip_var, bg=self.PANEL, fg=self.CYAN,
                 font=("Consolas", 16, "bold")).pack(anchor="w", pady=(2, 8))
        row = tk.Frame(card, bg=self.PANEL)
        row.pack(fill="x")
        tk.Label(row, text="Port :", bg=self.PANEL, fg=self.TEXT).pack(side="left")
        self.port_var = tk.StringVar(value=str(self.cfg.get("port", 5555)))
        tk.Entry(row, textvariable=self.port_var, width=7, bg=self.BG, fg=self.TEXT,
                 insertbackground=self.TEXT, relief="flat").pack(side="left", padx=8)
        self.inv_var = tk.BooleanVar(value=self.cfg.get("invert", True))
        tk.Checkbutton(row, text="Inverser stick haut/bas", variable=self.inv_var,
                       bg=self.PANEL, fg=self.TEXT, selectcolor=self.BG,
                       activebackground=self.PANEL, activeforeground=self.TEXT
                       ).pack(side="right")

        brow = tk.Frame(card, bg=self.PANEL)
        brow.pack(fill="x", pady=(8, 0))
        tk.Label(brow, text="Bluetooth - port COM (ex: COM5) :", bg=self.PANEL,
                 fg=self.TEXT).pack(side="left")
        self.com_var = tk.StringVar(value=self.cfg.get("com", "") or detect_bt_com())
        tk.Entry(brow, textvariable=self.com_var, width=8, bg=self.BG, fg=self.TEXT,
                 insertbackground=self.TEXT, relief="flat").pack(side="left", padx=8)

        self.auto_var = tk.BooleanVar(value=self.cfg.get("windows_start", False))
        orow = tk.Frame(card, bg=self.PANEL)
        orow.pack(fill="x", pady=(8, 0))
        tk.Checkbutton(orow, text="Lancer avec Windows", variable=self.auto_var, command=self.on_autostart,
                       bg=self.PANEL, fg=self.TEXT, selectcolor=self.BG, activebackground=self.PANEL,
                       activeforeground=self.TEXT).pack(side="left")
        tk.Button(orow, text="Reglages Bluetooth", relief="flat", bg=self.BG, fg=self.CYAN,
                  command=lambda: os.startfile("ms-settings:bluetooth")).pack(side="right")
        tk.Button(orow, text="Detecter COM", relief="flat", bg=self.BG, fg=self.CYAN,
                  command=self.on_detect_com).pack(side="right", padx=6)

        self.btn = tk.Button(self, text="DEMARRER", command=self.toggle, bg=self.CYAN,
                             fg="#001018", font=("Segoe UI", 12, "bold"), relief="flat",
                             height=2)
        self.btn.pack(fill="x", padx=16)

        self.status = tk.Label(self, text="Arrete", bg=self.BG, fg=self.MUTED,
                               font=("Segoe UI", 11, "bold"))
        self.status.pack(pady=8)

        self.canvas = tk.Canvas(self, width=428, height=150, bg=self.PANEL,
                                highlightthickness=0)
        self.canvas.pack(padx=16)
        self.btn_label = tk.Label(self, text="", bg=self.BG, fg=self.TEXT,
                                  font=("Consolas", 10), wraplength=420)
        self.btn_label.pack(pady=4)

        self.logbox = tk.Text(self, height=9, bg=self.PANEL, fg=self.MUTED,
                              font=("Consolas", 9), relief="flat", state="disabled")
        self.logbox.pack(fill="both", padx=16, pady=(4, 12), expand=True)

        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.after(100, self.tick)
        if self.cfg.get("auto_start", True):
            self.after(400, self.toggle)  # demarrage automatique

    def warn(self, text):
        tk.Label(self, text=text, bg="#3B1114", fg="#FF8A80",
                 font=("Segoe UI", 9)).pack(fill="x", padx=16, pady=4)

    def on_autostart(self):
        set_autostart(self.auto_var.get())
        self.cfg["windows_start"] = self.auto_var.get()
        save_config(self.cfg)

    def on_detect_com(self):
        com = detect_bt_com()
        if com:
            self.com_var.set(com)
            self.rx.log(f"Port COM Bluetooth detecte : {com}")
        else:
            self.rx.log("Aucun port COM Bluetooth : creez-le dans Reglages Bluetooth > Plus de parametres > Ports COM > Ajouter > Entrant")

    def toggle(self):
        if self.rx.running:
            self.rx.stop()
            self.btn.config(text="DEMARRER", bg=self.CYAN)
            return
        try:
            port = int(self.port_var.get())
            if not 1 <= port <= 65535:
                raise ValueError
        except ValueError:
            self.status.config(text="Port invalide (1 a 65535)", fg="#FF8A80")
            return
        self.cfg.update({"port": port, "invert": self.inv_var.get(), "com": self.com_var.get().strip().upper()})
        save_config(self.cfg)
        ensure_firewall(port, self.cfg)
        err = self.rx.start(port, self.inv_var.get(), self.com_var.get().strip().upper())
        if err:
            self.status.config(text="Erreur : voir ci-dessous", fg="#FF8A80")
            self.rx.log(err)
            if "ViGEmBus" in err:
                webbrowser.open(VIGEM_URL)
            return
        self.ip_var.set("   ".join(local_ips()))
        self.btn.config(text="ARRETER", bg="#FF5252")

    def draw_stick(self, cx, cy, x, y):
        r = 42
        self.canvas.create_oval(cx - r, cy - r, cx + r, cy + r, outline="#2A354B", width=2)
        # affichage ecran : y positif vers le bas comme envoye par Android
        raw_y = -y if self.rx.invert_y else y
        self.canvas.create_oval(cx + x * r - 7, cy + raw_y * r - 7,
                                cx + x * r + 7, cy + raw_y * r + 7,
                                fill=self.CYAN, outline="")

    def tick(self):
        rx = self.rx
        if rx.running:
            active = time.time() - rx.last_msg < 2.0
            self.status.config(
                text="Telephone actif" if active else "En attente du telephone...",
                fg="#76FF03" if active else "#FFC107")
        else:
            self.status.config(text="Arrete", fg=self.MUTED) if "Erreur" not in self.status.cget("text") else None
        p = rx.preview
        c = self.canvas
        c.delete("all")
        self.draw_stick(80, 85, p["lx"], p["ly"])
        self.draw_stick(348, 85, p["rx"], p["ry"])
        c.create_rectangle(20, 10, 20 + 100 * p["lt"], 20, fill="#FF8A80", outline="")
        c.create_rectangle(308, 10, 308 + 100 * p["rt"], 20, fill="#FF8A80", outline="")
        c.create_text(214, 85, text="LT / RT en haut", fill=self.MUTED, font=("Segoe UI", 8))
        self.btn_label.config(text="Boutons : " + (", ".join(p["btns"]) or "-"))
        if self.shown_logs != len(rx.logs):
            self.logbox.config(state="normal")
            self.logbox.delete("1.0", "end")
            self.logbox.insert("end", "\n".join(rx.logs))
            self.logbox.see("end")
            self.logbox.config(state="disabled")
            self.shown_logs = len(rx.logs)
        self.after(100, self.tick)

    def on_close(self):
        self.rx.stop()
        self.destroy()


if __name__ == "__main__":
    try:  # horloge Windows plus precise + priorite un peu plus haute (moins de latence)
        ctypes.windll.winmm.timeBeginPeriod(1)
        ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), 0x8000)
    except Exception:
        pass
    App().mainloop()
