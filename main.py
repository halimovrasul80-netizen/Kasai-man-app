import glob
import hashlib
import hmac
import json
import os
import shutil
import sqlite3
import subprocess
from datetime import datetime, timedelta
from PIL import Image
from kivy.app import App
from kivy.clock import Clock
from kivy.uix.boxlayout import BoxLayout
from kivy.uix.gridlayout import GridLayout
from kivy.uix.scrollview import ScrollView
from kivy.uix.screenmanager import ScreenManager, Screen, FadeTransition
from kivy.uix.label import Label
from kivy.uix.button import Button
from kivy.uix.textinput import TextInput
from kivy.uix.popup import Popup
from kivy.uix.widget import Widget
from kivy.graphics import Color, RoundedRectangle, Line, Ellipse, Rectangle
from kivy.core.window import Window

Window.clearcolor = (0.035, 0.05, 0.09, 1)
Window.softinput_mode = "below_target"

USER_DATA_FILE = "kasai_user_profile.json"
LICENSE_FILE = "kasai_license.json"
DB_FILE = "kasai_store.db"

# Танзимоти шахсии муаллиф
AUTHOR_NAME = "Юсуфҷон"
ADMIN_MASTER_PIN = "2026"
LICENSE_SECRET = b"KASAI_MAN_YUSUFJON_SECRET_KEY_2026"
SESSION_TIMEOUT_SECONDS = 3 * 3600
FREE_TRIAL_DAYS = 7


# ==================== АЛГОРИТМИ ХОНДАНИ ШТРИХ-КОДИ EAN-13 ====================
L_CODES = {
    "0001101": "0", "0011001": "1", "0010011": "2", "0111101": "3", "0100011": "4",
    "0110001": "5", "0101111": "6", "0111011": "7", "0110111": "8", "0001011": "9",
}
G_CODES = {
    "0100111": "0", "0110011": "1", "0011011": "2", "0100001": "3", "0011101": "4",
    "0111001": "5", "0000101": "6", "0010001": "7", "0001001": "8", "0010111": "9",
}
R_CODES = {
    "1110010": "0", "1100110": "1", "1101100": "2", "1000010": "3", "1011100": "4",
    "1001110": "5", "1010000": "6", "1000100": "7", "1001000": "8", "1110100": "9",
}
PARITY_MAP = {
    "LLLLLL": "0", "LLGLGG": "1", "LLGGLG": "2", "LLGGGL": "3", "LGLLGG": "4",
    "LGGLLG": "5", "LGGGLL": "6", "LGLGLG": "7", "LGLGGL": "8", "LGGLGL": "9",
}


def valid_ean13(code):
    if len(code) != 13 or not code.isdigit():
        return False
    total = sum(int(d) * (1 if i % 2 == 0 else 3) for i, d in enumerate(code[:12]))
    check = (10 - (total % 10)) % 10
    return check == int(code[12])


def decode_scanline_ean13(gray_row):
    n = len(gray_row)
    if n < 120:
        return None
    win = max(14, n // 12)
    runs = []
    cur_bit = None
    cur_len = 0

    for i in range(n):
        s = max(0, i - win)
        e = min(n, i + win + 1)
        local_avg = sum(gray_row[s:e]) / (e - s)
        bit = 1 if gray_row[i] < local_avg * 0.90 else 0
        if bit == cur_bit:
            cur_len += 1
        else:
            if cur_bit is not None:
                runs.append((cur_bit, cur_len))
            cur_bit = bit
            cur_len = 1
    if cur_bit is not None:
        runs.append((cur_bit, cur_len))

    if len(runs) < 59:
        return None

    for start in range(len(runs) - 58):
        seg = runs[start:start + 59]
        if seg[0][0] != 1 or seg[1][0] != 0 or seg[2][0] != 1:
            continue
        total_w = sum(x[1] for x in seg)
        unit = total_w / 95.0
        if unit < 1.2:
            continue

        if not (0.5 * unit <= seg[0][1] <= 1.8 * unit and 0.5 * unit <= seg[2][1] <= 1.8 * unit):
            continue
        if not (0.5 * unit <= seg[56][1] <= 1.8 * unit and 0.5 * unit <= seg[58][1] <= 1.8 * unit):
            continue

        bits = "".join(str(b) * max(1, min(4, round(w / unit))) for b, w in seg)
        if len(bits) != 95:
            continue
        if bits[:3] != "101" or bits[45:50] != "01010" or bits[92:] != "101":
            continue

        left_bits = bits[3:45]
        right_bits = bits[50:92]

        parity_seq = ""
        digits = []
        ok = True
        for i in range(6):
            chunk = left_bits[i * 7:(i + 1) * 7]
            if chunk in L_CODES:
                parity_seq += "L"
                digits.append(L_CODES[chunk])
            elif chunk in G_CODES:
                parity_seq += "G"
                digits.append(G_CODES[chunk])
            else:
                ok = False
                break
        if not ok or parity_seq not in PARITY_MAP:
            continue

        first_digit = PARITY_MAP[parity_seq]
        for i in range(6):
            chunk = right_bits[i * 7:(i + 1) * 7]
            if chunk in R_CODES:
                digits.append(R_CODES[chunk])
            else:
                ok = False
                break
        if not ok:
            continue

        candidate = first_digit + "".join(digits)
        if valid_ean13(candidate):
            return candidate
    return None


def scan_image_file_for_barcode(filepath):
    img = Image.open(filepath).convert("L")
    if max(img.size) > 950:
        img.thumbnail((950, 950))

    for orientation in (img, img.rotate(90, expand=True)):
        w, h = orientation.size
        for step in range(25, 76, 3):
            y = int(h * (step / 100.0))
            row = [orientation.getpixel((x, y)) for x in range(w)]
            code = decode_scanline_ean13(row)
            if code:
                return code
            code_rev = decode_scanline_ean13(row[::-1])
            if code_rev:
                return code_rev
    return None


def get_latest_camera_photo():
    cam_dirs = [
        "/storage/emulated/0/DCIM/Camera",
        "/storage/emulated/0/Pictures",
    ]
    latest_file = None
    latest_time = 0
    for d in cam_dirs:
        if os.path.exists(d):
            for ext in ("*.jpg", "*.jpeg", "*.png", "*.JPG", "*.JPEG", "*.PNG"):
                for fp in glob.glob(os.path.join(d, ext)):
                    mt = os.path.getmtime(fp)
                    if mt > latest_time:
                        latest_time = mt
                        latest_file = fp
    return latest_file, latest_time


# ==================== СЕСИЯ (3 СОАТ) ВА ЛИМИТИ ОБУНА ====================
def load_user_profile():
    if os.path.exists(USER_DATA_FILE):
        with open(USER_DATA_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return None


def save_user_profile(data):
    with open(USER_DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)


def touch_session():
    prof = load_user_profile()
    if prof:
        prof["last_active_ts"] = datetime.now().timestamp()
        save_user_profile(prof)


def is_session_valid():
    prof = load_user_profile()
    if not prof:
        return False
    if not prof.get("password"):
        return True
    last_ts = prof.get("last_active_ts", 0)
    return (datetime.now().timestamp() - last_ts) <= SESSION_TIMEOUT_SECONDS


def generate_client_id():
    raw = f"{datetime.now().timestamp()}-{os.getpid()}-{os.urandom(4).hex()}"
    num = int(hashlib.sha256(raw.encode()).hexdigest(), 16) % 9000 + 1000
    return f"KM-{num}"


def generate_activation_key(client_id, days):
    clean_id = client_id.strip().upper()
    msg = f"{clean_id}:{int(days)}".encode("utf-8")
    sig = hmac.new(LICENSE_SECRET, msg, hashlib.sha256).hexdigest()[:6].upper()
    return f"KM{int(days)}D-{sig}"


def verify_activation_key(client_id, key_str):
    clean_key = key_str.strip().upper()
    if not clean_key.startswith("KM") or "D-" not in clean_key:
        return None
    try:
        prefix, sig_part = clean_key.split("D-", 1)
        days = int(prefix[2:])
        if days <= 0 or days > 3650:
            return None
        expected = generate_activation_key(client_id, days).split("D-", 1)[1]
        if hmac.compare_digest(sig_part, expected):
            return days
    except Exception:
        return None
    return None


def init_or_get_license():
    now = datetime.now()
    if os.path.exists(LICENSE_FILE):
        with open(LICENSE_FILE, "r", encoding="utf-8") as f:
            lic = json.load(f)
    else:
        lic = {
            "client_id": generate_client_id(),
            "plan_name": f"Санҷиши ройгон ({FREE_TRIAL_DAYS} рӯз)",
            "expires_at": (now + timedelta(days=FREE_TRIAL_DAYS)).isoformat(),
            "history": [
                {
                    "date": now.strftime("%d.%m.%Y %H:%M"),
                    "plan": f"Санҷиши ройгон ({FREE_TRIAL_DAYS} рӯз)",
                    "days": FREE_TRIAL_DAYS,
                }
            ],
        }
        with open(LICENSE_FILE, "w", encoding="utf-8") as f:
            json.dump(lic, f, ensure_ascii=False)
    return lic


def activate_license_days(days, label_plan=None):
    lic = init_or_get_license()
    now = datetime.now()
    try:
        current_exp = datetime.fromisoformat(lic.get("expires_at", now.isoformat()))
    except Exception:
        current_exp = now

    base_dt = current_exp if current_exp > now else now
    new_exp = base_dt + timedelta(days=int(days))
    plan_txt = label_plan or f"Обунаи фаъол ({int(days)} рӯз)"

    lic["plan_name"] = plan_txt
    lic["expires_at"] = new_exp.isoformat()
    lic.setdefault("history", []).insert(0, {
        "date": now.strftime("%d.%m.%Y %H:%M"),
        "plan": plan_txt,
        "days": int(days),
    })

    with open(LICENSE_FILE, "w", encoding="utf-8") as f:
        json.dump(lic, f, ensure_ascii=False)
    return lic


def get_license_status():
    lic = init_or_get_license()
    now = datetime.now()
    try:
        exp_dt = datetime.fromisoformat(lic["expires_at"])
    except Exception:
        exp_dt = now

    rem = exp_dt - now
    total_secs = rem.total_seconds()
    active = total_secs > 0
    days_left = max(0, int((total_secs + 86399) // 86400)) if active else 0
    return {
        "active": active,
        "days_left": days_left,
        "client_id": lic.get("client_id", "KM-1000"),
        "plan_name": lic.get("plan_name", "Обуна"),
        "expires_str": exp_dt.strftime("%d.%m.%Y"),
        "history": lic.get("history", []),
    }


# ==================== ЗАХИРА ВА БАРҚАРОРСОЗИИ МАЪЛУМОТ (1 ПАХШ) ====================
def get_backup_folder():
    dl_dir = "/storage/emulated/0/Download"
    if os.path.exists(dl_dir) and os.access(dl_dir, os.W_OK):
        return dl_dir
    return "."


def create_backup_file():
    folder = get_backup_folder()
    ts = datetime.now().strftime("%Y%m%d_%H%M")
    target_path = os.path.join(folder, f"KasaiMan_Backup_{ts}.db")
    latest_path = os.path.join(folder, "KasaiMan_Backup_LATEST.db")

    conn_src = sqlite3.connect(DB_FILE)
    conn_dst = sqlite3.connect(target_path)
    conn_src.backup(conn_dst)
    conn_dst.close()
    conn_src.close()

    shutil.copy2(target_path, latest_path)
    return latest_path, target_path


def find_latest_backup_file():
    candidates = []
    folder = get_backup_folder()
    latest_direct = os.path.join(folder, "KasaiMan_Backup_LATEST.db")
    if os.path.exists(latest_direct):
        candidates.append(latest_direct)
    for fp in glob.glob(os.path.join(folder, "KasaiMan_Backup_*.db")):
        candidates.append(fp)
    if not candidates:
        return None
    candidates.sort(key=lambda p: os.path.getmtime(p), reverse=True)
    return candidates[0]


def restore_from_backup_file(backup_path):
    conn_src = sqlite3.connect(backup_path)
    conn_dst = sqlite3.connect(DB_FILE)
    conn_src.backup(conn_dst)
    conn_dst.close()
    conn_src.close()


# ==================== БАЗАИ МАЪЛУМОТ (SQLite) ====================
def init_db():
    conn = sqlite3.connect(DB_FILE)
    cur = conn.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS products (
            barcode TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            buy_price REAL NOT NULL,
            sell_price REAL NOT NULL,
            qty INTEGER NOT NULL
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS sales (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            barcode TEXT,
            name TEXT,
            qty INTEGER,
            total REAL,
            profit REAL,
            created_at TEXT
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS debts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            customer TEXT NOT NULL,
            phone TEXT,
            note TEXT,
            amount REAL NOT NULL,
            created_at TEXT
        )
    """)
    conn.commit()
    conn.close()


def get_product_by_barcode(barcode):
    conn = sqlite3.connect(DB_FILE)
    cur = conn.cursor()
    cur.execute("SELECT barcode, name, buy_price, sell_price, qty FROM products WHERE barcode=?", (barcode,))
    row = cur.fetchone()
    conn.close()
    return row


def get_all_products(search_text=""):
    conn = sqlite3.connect(DB_FILE)
    cur = conn.cursor()
    if search_text.strip():
        q = f"%{search_text.strip()}%"
        cur.execute(
            "SELECT barcode, name, buy_price, sell_price, qty FROM products WHERE name LIKE ? OR barcode LIKE ? ORDER BY qty ASC",
            (q, q)
        )
    else:
        cur.execute("SELECT barcode, name, buy_price, sell_price, qty FROM products ORDER BY qty ASC")
    rows = cur.fetchall()
    conn.close()
    return rows


def save_or_update_product(barcode, name, buy_price, sell_price, qty):
    conn = sqlite3.connect(DB_FILE)
    cur = conn.cursor()
    existing = get_product_by_barcode(barcode)
    if existing:
        new_qty = existing[4] + qty
        cur.execute(
            "UPDATE products SET name=?, buy_price=?, sell_price=?, qty=? WHERE barcode=?",
            (name, buy_price, sell_price, new_qty, barcode)
        )
    else:
        cur.execute(
            "INSERT INTO products (barcode, name, buy_price, sell_price, qty) VALUES (?, ?, ?, ?, ?)",
            (barcode, name, buy_price, sell_price, qty)
        )
    conn.commit()
    conn.close()


def edit_product_exact(barcode, name, buy_price, sell_price, qty):
    conn = sqlite3.connect(DB_FILE)
    cur = conn.cursor()
    cur.execute(
        "UPDATE products SET name=?, buy_price=?, sell_price=?, qty=? WHERE barcode=?",
        (name, buy_price, sell_price, qty, barcode)
    )
    conn.commit()
    conn.close()


def quick_add_stock(barcode, delta=1):
    conn = sqlite3.connect(DB_FILE)
    cur = conn.cursor()
    cur.execute("UPDATE products SET qty = MAX(0, qty + ?) WHERE barcode=?", (delta, barcode))
    conn.commit()
    conn.close()


def delete_product(barcode):
    conn = sqlite3.connect(DB_FILE)
    cur = conn.cursor()
    cur.execute("DELETE FROM products WHERE barcode=?", (barcode,))
    conn.commit()
    conn.close()


def record_sale(barcode, name, qty, sell_price, buy_price):
    conn = sqlite3.connect(DB_FILE)
    cur = conn.cursor()
    total = round(sell_price * qty, 2)
    profit = round((sell_price - buy_price) * qty, 2)
    now_str = datetime.now().strftime("%d.%m, %H:%M")
    cur.execute("UPDATE products SET qty = MAX(0, qty - ?) WHERE barcode=?", (qty, barcode))
    cur.execute(
        "INSERT INTO sales (barcode, name, qty, total, profit, created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (barcode, name, qty, total, profit, now_str)
    )
    conn.commit()
    conn.close()


def add_debt_record(customer, phone, note, amount):
    conn = sqlite3.connect(DB_FILE)
    cur = conn.cursor()
    now_str = datetime.now().strftime("%d.%m.%Y")
    cur.execute(
        "INSERT INTO debts (customer, phone, note, amount, created_at) VALUES (?, ?, ?, ?, ?)",
        (customer, phone, note, round(amount, 2), now_str)
    )
    conn.commit()
    conn.close()


def get_all_debts(search_text=""):
    conn = sqlite3.connect(DB_FILE)
    cur = conn.cursor()
    if search_text.strip():
        q = f"%{search_text.strip()}%"
        cur.execute(
            "SELECT id, customer, phone, note, amount, created_at FROM debts WHERE amount > 0 AND (customer LIKE ? OR phone LIKE ?) ORDER BY id DESC",
            (q, q)
        )
    else:
        cur.execute("SELECT id, customer, phone, note, amount, created_at FROM debts WHERE amount > 0 ORDER BY id DESC")
    rows = cur.fetchall()
    conn.close()
    return rows


def pay_debt_amount(debt_id, paid_sum):
    conn = sqlite3.connect(DB_FILE)
    cur = conn.cursor()
    cur.execute("UPDATE debts SET amount = MAX(0, ROUND(amount - ?, 2)) WHERE id=?", (paid_sum, debt_id))
    conn.commit()
    conn.close()


def get_dashboard_stats():
    conn = sqlite3.connect(DB_FILE)
    cur = conn.cursor()
    cur.execute("SELECT COALESCE(SUM(total), 0), COALESCE(SUM(profit), 0), COUNT(id) FROM sales")
    total_sales, total_profit, checks_count = cur.fetchone()
    cur.execute("SELECT COUNT(barcode) FROM products")
    prod_count = cur.fetchone()[0]
    cur.execute("SELECT COALESCE(SUM(amount), 0) FROM debts WHERE amount > 0")
    total_debt = cur.fetchone()[0]
    cur.execute("SELECT name, created_at, qty, total FROM sales ORDER BY id DESC LIMIT 5")
    recent = cur.fetchall()
    conn.close()
    return total_sales, total_profit, checks_count, prod_count, total_debt, recent


def get_analytics_report():
    conn = sqlite3.connect(DB_FILE)
    cur = conn.cursor()
    cur.execute("SELECT COALESCE(SUM(total), 0), COALESCE(SUM(profit), 0), COALESCE(SUM(qty), 0), COUNT(id) FROM sales")
    rev, prof, items_sold, checks = cur.fetchone()
    cur.execute("SELECT COALESCE(SUM(buy_price * qty), 0), COALESCE(SUM(sell_price * qty), 0) FROM products")
    stock_cost, stock_retail = cur.fetchone()
    cur.execute("""
        SELECT name, SUM(qty) as sq, SUM(total) as st, SUM(profit) as sp
        FROM sales
        GROUP BY name
        ORDER BY sq DESC
        LIMIT 8
    """)
    top_products = cur.fetchall()
    conn.close()
    return rev, prof, items_sold, checks, stock_cost, stock_retail, top_products


# ==================== ЭЛЕМЕНТҲОИ ДИЗАЙНИ ПРЕМИУМ ====================
def make_label(text, font_size='14sp', bold=False, color=(1, 1, 1, 1), halign='left', **kwargs):
    lbl = Label(
        text=text,
        font_size=font_size,
        bold=bold,
        color=color,
        halign=halign,
        valign='middle',
        **kwargs
    )
    lbl.bind(size=lambda inst, val: setattr(inst, 'text_size', val))
    return lbl


class PremiumCard(BoxLayout):
    def __init__(self, bg=(0.08, 0.11, 0.18, 1), border=(0.18, 0.24, 0.36, 0.9), radius=22, **kwargs):
        super().__init__(**kwargs)
        self.radius = radius
        with self.canvas.before:
            Color(0, 0, 0, 0.35)
            self.shadow = RoundedRectangle(pos=(self.x, self.y - 6), size=self.size, radius=[radius])
            Color(*bg)
            self.rect = RoundedRectangle(pos=self.pos, size=self.size, radius=[radius])
            Color(*border)
            self.frame_line = Line(rounded_rectangle=(self.x, self.y, self.width, self.height, radius), width=1.2)
        self.bind(pos=self.update_gfx, size=self.update_gfx)

    def update_gfx(self, *args):
        self.shadow.pos = (self.x, self.y - 6)
        self.shadow.size = self.size
        self.rect.pos = self.pos
        self.rect.size = self.size
        self.frame_line.rounded_rectangle = (self.x, self.y, self.width, self.height, self.radius)


class ModernInput(TextInput):
    def __init__(self, hint="", password=False, input_filter=None, **kwargs):
        super().__init__(
            hint_text=hint,
            password=password,
            password_mask="*",
            input_filter=input_filter,
            multiline=False,
            write_tab=False,
            font_size='14sp',
            foreground_color=(1, 1, 1, 1),
            hint_text_color=(0.48, 0.56, 0.68, 1),
            cursor_color=(0.06, 0.73, 0.51, 1),
            background_normal='',
            background_active='',
            background_color=(0.06, 0.09, 0.15, 1),
            padding=[18, 22, 18, 18],
            size_hint_y=None,
            height=96,
            **kwargs
        )


class BellButton(Button):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.background_normal = ''
        self.background_color = (0, 0, 0, 0)
        self.size_hint = (None, None)
        self.size = (72, 72)
        self.has_unread = True
        self.bind(pos=self.redraw, size=self.redraw)

    def redraw(self, *args):
        self.canvas.before.clear()
        cx, cy = self.center_x, self.center_y
        with self.canvas.before:
            Color(0.10, 0.14, 0.23, 1)
            RoundedRectangle(pos=self.pos, size=self.size, radius=[18])
            Color(0.22, 0.30, 0.45, 0.9)
            Line(rounded_rectangle=(self.x, self.y, self.width, self.height, 18), width=1.1)
            Color(0.92, 0.95, 1, 1)
            Line(points=[cx - 12, cy - 6, cx - 10, cy + 7, cx, cy + 13, cx + 10, cy + 7, cx + 12, cy - 6, cx - 12, cy - 6], width=2.1)
            Ellipse(pos=(cx - 3, cy - 12), size=(6, 6))
            if self.has_unread:
                Color(0.96, 0.24, 0.24, 1)
                Ellipse(pos=(self.right - 22, self.top - 22), size=(14, 14))


class VectorIcon(Widget):
    def __init__(self, icon_type, accent=(0.06, 0.73, 0.51, 1), **kwargs):
        super().__init__(**kwargs)
        self.icon_type = icon_type
        self.accent = accent
        self.size_hint = (None, None)
        self.size = (72, 72)
        self.bind(pos=self.redraw, size=self.redraw)

    def redraw(self, *args):
        self.canvas.clear()
        cx, cy = self.center_x, self.center_y
        with self.canvas:
            Color(self.accent[0], self.accent[1], self.accent[2], 0.16)
            RoundedRectangle(pos=self.pos, size=self.size, radius=[18])
            Color(*self.accent)
            if self.icon_type == "cart":
                Line(points=[cx - 17, cy + 11, cx - 11, cy + 11, cx - 6, cy - 6, cx + 13, cy - 6, cx + 17, cy + 5, cx - 9, cy + 5], width=2.3)
                Ellipse(pos=(cx - 9, cy - 14), size=(6, 6))
                Ellipse(pos=(cx + 7, cy - 14), size=(6, 6))
            elif self.icon_type == "box":
                Line(rectangle=(cx - 14, cy - 13, 28, 24), width=2.3)
                Line(points=[cx - 14, cy + 4, cx + 14, cy + 4], width=2.1)
                Line(points=[cx - 5, cy - 3, cx + 5, cy - 3], width=2.4)
            elif self.icon_type == "debt":
                Line(rectangle=(cx - 12, cy - 15, 24, 30), width=2.3)
                Line(points=[cx - 6, cy + 6, cx + 6, cy + 6], width=2.1)
                Line(points=[cx - 6, cy, cx + 6, cy], width=2.1)
                Line(points=[cx - 6, cy - 6, cx + 3, cy - 6], width=2.1)
            elif self.icon_type == "chart":
                Rectangle(pos=(cx - 13, cy - 13), size=(6, 13))
                Rectangle(pos=(cx - 3, cy - 13), size=(6, 23))
                Rectangle(pos=(cx + 7, cy - 13), size=(6, 18))


class ActionTile(Button):
    def __init__(self, title, subtitle, icon_type, accent, **kwargs):
        super().__init__(**kwargs)
        self.background_normal = ''
        self.background_color = (0, 0, 0, 0)
        self.bg_normal = (0.08, 0.11, 0.18, 1)
        self.bg_down = (0.12, 0.17, 0.27, 1)

        with self.canvas.before:
            self.col = Color(*self.bg_normal)
            self.rect = RoundedRectangle(pos=self.pos, size=self.size, radius=[22])
            Color(0.18, 0.24, 0.36, 0.85)
            self.frame_line = Line(rounded_rectangle=(self.x, self.y, self.width, self.height, 22), width=1.1)

        self.layout = BoxLayout(orientation='vertical', padding=22, spacing=8)
        self.icon_w = VectorIcon(icon_type=icon_type, accent=accent)
        self.lbl_title = make_label(title, font_size='15sp', bold=True, color=(1, 1, 1, 1), halign='left')
        self.lbl_sub = make_label(subtitle, font_size='12sp', color=(0.58, 0.65, 0.76, 1), halign='left')

        self.layout.add_widget(self.icon_w)
        self.layout.add_widget(self.lbl_title)
        self.layout.add_widget(self.lbl_sub)
        self.add_widget(self.layout)

        self.bind(pos=self.sync, size=self.sync, state=self.on_press_effect)

    def sync(self, *args):
        self.rect.pos = self.pos
        self.rect.size = self.size
        self.frame_line.rounded_rectangle = (self.x, self.y, self.width, self.height, 22)
        self.layout.pos = self.pos
        self.layout.size = self.size

    def on_press_effect(self, instance, value):
        self.col.rgba = self.bg_down if value == 'down' else self.bg_normal


class GradientBannerBtn(Button):
    def __init__(self, text, bg_rgb=(0.05, 0.68, 0.47), font_size='16sp', radius=20, **kwargs):
        super().__init__(**kwargs)
        self.text = text
        self.font_size = font_size
        self.bold = True
        self.color = (1, 1, 1, 1)
        self.bg_rgb = bg_rgb
        self.radius = radius
        self.background_normal = ''
        self.background_color = (0, 0, 0, 0)
        with self.canvas.before:
            Color(bg_rgb[0], bg_rgb[1], bg_rgb[2], 0.25)
            self.glow = RoundedRectangle(pos=(self.x - 3, self.y - 3), size=(self.width + 6, self.height + 6), radius=[radius + 2])
            self.col = Color(bg_rgb[0], bg_rgb[1], bg_rgb[2], 1)
            self.rect = RoundedRectangle(pos=self.pos, size=self.size, radius=[radius])
            Color(1, 1, 1, 0.32)
            self.frame_line = Line(rounded_rectangle=(self.x, self.y, self.width, self.height, radius), width=1.1)
        self.bind(pos=self.sync, size=self.sync, state=self.on_state)

    def sync(self, *args):
        self.glow.pos = (self.x - 3, self.y - 3)
        self.glow.size = (self.width + 6, self.height + 6)
        self.rect.pos = self.pos
        self.rect.size = self.size
        self.frame_line.rounded_rectangle = (self.x, self.y, self.width, self.height, self.radius)

    def on_state(self, instance, value):
        r, g, b = self.bg_rgb
        self.col.rgba = (r * 0.75, g * 0.75, b * 0.75, 1) if value == 'down' else (r, g, b, 1)


# ==================== СКАНЕРИ КАМЕРА / ШТРИХ-КОД ====================
class DirectCameraScanPopup(Popup):
    def __init__(self, on_detected_callback, **kwargs):
        super().__init__(
            title="Скани штрих-код бо Камера",
            title_size='16sp',
            size_hint=(0.94, 0.65),
            pos_hint={'top': 0.96},
            background_color=(0.04, 0.06, 0.11, 0.98),
            **kwargs
        )
        self.on_detected_callback = on_detected_callback
        _, self.initial_photo_time = get_latest_camera_photo()
        self.watch_event = None

        scroll = ScrollView(do_scroll_x=False)
        layout = BoxLayout(orientation='vertical', padding=22, spacing=16, size_hint_y=None)
        layout.bind(minimum_height=layout.setter('height'))

        self.status_lbl = make_label(
            "Камераро ба штрих-код равона кунед ё рақами штрих-кодро нависед:",
            font_size='13sp',
            color=(0.85, 0.90, 0.98, 1),
            halign='center',
            size_hint_y=None,
            height=90
        )
        layout.add_widget(self.status_lbl)

        open_cam_btn = GradientBannerBtn(
            text="[ КАМЕРА ]  Скан кардан",
            bg_rgb=(0.14, 0.45, 0.85),
            size_hint_y=None,
            height=92
        )
        open_cam_btn.bind(on_release=self.launch_phone_camera)
        layout.add_widget(open_cam_btn)

        manual_row = BoxLayout(size_hint_y=None, height=96, spacing=10)
        self.manual_input = ModernInput(hint="Рақами штрих-код...")
        ok_manual_btn = GradientBannerBtn(text="OK", size_hint_x=None, width=125, height=96)
        ok_manual_btn.bind(on_release=self.submit_manual)
        manual_row.add_widget(self.manual_input)
        manual_row.add_widget(ok_manual_btn)
        layout.add_widget(manual_row)

        close_btn = GradientBannerBtn(text="Бекор кардан", bg_rgb=(0.35, 0.18, 0.22), size_hint_y=None, height=82)
        close_btn.bind(on_release=self.dismiss)
        layout.add_widget(close_btn)

        scroll.add_widget(layout)
        self.content = scroll
        self.watch_event = Clock.schedule_interval(self.check_for_new_photo, 1.0)

    def launch_phone_camera(self, instance):
        _, self.initial_photo_time = get_latest_camera_photo()
        self.status_lbl.text = "Камера фаъол шуд — штрих-кодро акс гиред..."
        self.status_lbl.color = (0.20, 0.90, 0.65, 1)
        try:
            subprocess.Popen(["am", "start", "-a", "android.media.action.STILL_IMAGE_CAMERA"])
        except Exception:
            pass

    def check_for_new_photo(self, dt):
        latest_path, latest_time = get_latest_camera_photo()
        if latest_path and latest_time > self.initial_photo_time:
            self.initial_photo_time = latest_time
            try:
                code = scan_image_file_for_barcode(latest_path)
                if code:
                    self.dismiss()
                    self.on_detected_callback(code)
            except Exception:
                pass

    def submit_manual(self, instance):
        code = self.manual_input.text.strip()
        if code:
            self.dismiss()
            self.on_detected_callback(code)

    def on_dismiss(self):
        if self.watch_event:
            self.watch_event.cancel()
        super().on_dismiss()


# ==================== ЭКРАНИ МУАРРИФИИ МУАЛЛИФ ВА ЗАХИРА ====================
class AuthorAboutScreen(Screen):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        scroll = ScrollView(do_scroll_x=False)
        root = BoxLayout(orientation='vertical', padding=[24, 24, 24, 34], spacing=18, size_hint_y=None)
        root.bind(minimum_height=root.setter('height'))

        top = BoxLayout(size_hint_y=None, height=78, spacing=18)
        back_btn = GradientBannerBtn(text="< Бозгашт", bg_rgb=(0.14, 0.19, 0.29), font_size='14sp', size_hint=(None, None), size=(175, 72))
        back_btn.bind(on_release=self.go_back)
        title = make_label("Дар бораи муаллиф", font_size='19sp', bold=True, halign='left')
        top.add_widget(back_btn)
        top.add_widget(title)
        root.add_widget(top)

        author_card = PremiumCard(
            orientation='vertical',
            bg=(0.07, 0.13, 0.21, 1),
            border=(0.06, 0.73, 0.51, 0.75),
            padding=[24, 22, 24, 24],
            spacing=10,
            size_hint_y=None,
            height=340
        )
        author_card.add_widget(make_label(AUTHOR_NAME, font_size='24sp', bold=True, color=(0.15, 0.85, 0.58, 1), halign='center', size_hint_y=None, height=56))
        author_card.add_widget(make_label("Таҳиягар ва Созандаи барнома", font_size='14sp', bold=True, color=(0.92, 0.95, 1, 1), halign='center', size_hint_y=None, height=42))
        author_card.add_widget(make_label("KASAI MAN PRO  •  v1.0", font_size='12sp', bold=True, color=(0.22, 0.74, 0.97, 1), halign='center', size_hint_y=None, height=36))
        author_card.add_widget(make_label(
            "Ёрдамчии рақамии тиҷорати шумо барои идоракунии қулайи касса, анбор, дафтари қарзҳо ва ҳисоботи молиявӣ.",
            font_size='13sp',
            color=(0.75, 0.82, 0.92, 1),
            halign='center',
            size_hint_y=None,
            height=135
        ))
        root.add_widget(author_card)

        lic_card = PremiumCard(
            orientation='vertical',
            bg=(0.09, 0.12, 0.19, 1),
            border=(0.96, 0.62, 0.04, 0.65),
            padding=[22, 18, 22, 18],
            spacing=8,
            size_hint_y=None,
            height=190
        )
        self.lic_id_lbl = make_label("ID муштарӣ: KM-1000", font_size='15sp', bold=True, color=(0.96, 0.62, 0.04, 1), size_hint_y=None, height=40)
        self.lic_status_lbl = make_label("Ҳолат: Фаъол", font_size='14sp', bold=True, color=(0.15, 0.85, 0.58, 1), size_hint_y=None, height=38)
        self.lic_exp_lbl = make_label("Мӯҳлат то: —", font_size='13sp', color=(0.78, 0.84, 0.94, 1), size_hint_y=None, height=42)
        lic_card.add_widget(self.lic_id_lbl)
        lic_card.add_widget(self.lic_status_lbl)
        lic_card.add_widget(self.lic_exp_lbl)
        root.add_widget(lic_card)

        root.add_widget(make_label("Нусхаи эҳтиётӣ (Backup)", font_size='15sp', bold=True, color=(0.92, 0.95, 1, 1), size_hint_y=None, height=44))

        backup_btn = GradientBannerBtn(
            text="Захира кардани маълумот (1-клик)",
            bg_rgb=(0.18, 0.30, 0.52),
            size_hint_y=None,
            height=88
        )
        backup_btn.bind(on_release=self.do_backup)

        restore_btn = GradientBannerBtn(
            text="Барқарор кардани маълумот (1-клик)",
            bg_rgb=(0.14, 0.48, 0.38),
            size_hint_y=None,
            height=88
        )
        restore_btn.bind(on_release=self.do_restore)

        self.action_msg = make_label("", font_size='13sp', bold=True, color=(0.15, 0.85, 0.58, 1), halign='center', size_hint_y=None, height=74)

        root.add_widget(backup_btn)
        root.add_widget(restore_btn)
        root.add_widget(self.action_msg)

        admin_btn = GradientBannerBtn(
            text="Панели Соҳибмулк / Лимит (Админ)",
            bg_rgb=(0.45, 0.22, 0.14),
            font_size='14sp',
            size_hint_y=None,
            height=84
        )
        admin_btn.bind(on_release=self.open_admin_pin_popup)
        root.add_widget(admin_btn)

        root.add_widget(make_label(
            f"© 2026 Kasai man PRO. Ҳамаи ҳуқуқҳо ҳифз шудаанд.\nТаҳия ва тарҳрезӣ: {AUTHOR_NAME}",
            font_size='12sp',
            color=(0.56, 0.64, 0.76, 1),
            halign='center',
            size_hint_y=None,
            height=72
        ))

        scroll.add_widget(root)
        self.add_widget(scroll)

    def on_pre_enter(self):
        self.refresh_license_ui()

    def refresh_license_ui(self):
        st = get_license_status()
        self.lic_id_lbl.text = f"ID муштарӣ: {st['client_id']}"
        if st["active"]:
            self.lic_status_lbl.text = f"Ҳолат: Фаъол ({st['days_left']} рӯз боқӣ монд)"
            self.lic_status_lbl.color = (0.15, 0.85, 0.58, 1)
        else:
            self.lic_status_lbl.text = "Ҳолат: Мӯҳлат ба охир расид"
            self.lic_status_lbl.color = (0.96, 0.30, 0.30, 1)
        self.lic_exp_lbl.text = f"Нақша: {st['plan_name']}  •  То: {st['expires_str']}"

    def go_back(self, instance):
        st = get_license_status()
        if st["active"]:
            self.manager.current = "dashboard"
        else:
            self.manager.current = "license_lock"

    def do_backup(self, instance):
        try:
            latest_fp, _ = create_backup_file()
            self.action_msg.text = f"Нусха сабт шуд:\n{latest_fp}"
            self.action_msg.color = (0.15, 0.85, 0.58, 1)
        except Exception as e:
            self.action_msg.text = f"Хатои захира: {e}"
            self.action_msg.color = (0.96, 0.30, 0.30, 1)

    def do_restore(self, instance):
        bp = find_latest_backup_file()
        if not bp:
            self.action_msg.text = "Файли нусхаи эҳтиётӣ дар Download ёфт нашуд!"
            self.action_msg.color = (0.96, 0.62, 0.04, 1)
            return
        try:
            restore_from_backup_file(bp)
            self.action_msg.text = "Маълумот бомуваффақият барқарор шуд!"
            self.action_msg.color = (0.15, 0.85, 0.58, 1)
        except Exception as e:
            self.action_msg.text = f"Хатои барқарорсозӣ: {e}"
            self.action_msg.color = (0.96, 0.30, 0.30, 1)

    def open_admin_pin_popup(self, instance):
        scroll = ScrollView(do_scroll_x=False)
        box = BoxLayout(orientation='vertical', padding=22, spacing=14, size_hint_y=None)
        box.bind(minimum_height=box.setter('height'))

        box.add_widget(make_label("Рамзи Админ-ро ворид кунед:", font_size='14sp', size_hint_y=None, height=44))
        pin_in = ModernInput(hint="Рамзи Админ", password=True)
        err_l = make_label("", font_size='12sp', color=(0.96, 0.30, 0.30, 1), size_hint_y=None, height=34)

        btns = BoxLayout(size_hint_y=None, height=84, spacing=10)
        cancel_b = GradientBannerBtn(text="Бекор", bg_rgb=(0.30, 0.20, 0.24), font_size='14sp')
        ok_b = GradientBannerBtn(text="Ворид", font_size='14sp')
        btns.add_widget(cancel_b)
        btns.add_widget(ok_b)

        box.add_widget(pin_in)
        box.add_widget(err_l)
        box.add_widget(btns)
        scroll.add_widget(box)

        popup = Popup(
            title="Дастрасии Соҳибмулк",
            title_size='15sp',
            content=scroll,
            size_hint=(0.92, 0.52),
            pos_hint={'top': 0.96},
            background_color=(0.04, 0.06, 0.11, 0.98)
        )

        def check_pin(inst):
            if pin_in.text.strip() == ADMIN_MASTER_PIN:
                popup.dismiss()
                self.manager.current = "admin_panel"
            else:
                err_l.text = "Рамзи махфӣ нодуруст аст!"

        cancel_b.bind(on_release=popup.dismiss)
        ok_b.bind(on_release=check_pin)
        popup.open()


# ==================== ЭКРАНИ ҚУЛФИ ЛИМИТ ВА ФАЪОЛСОЗӢ ====================
class LicenseLockScreen(Screen):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        scroll = ScrollView(do_scroll_x=False)
        root = BoxLayout(orientation='vertical', padding=[26, 32, 26, 28], spacing=18, size_hint_y=None)
        root.bind(minimum_height=root.setter('height'))

        root.add_widget(make_label("Мӯҳлати лимит ба охир расид", font_size='22sp', bold=True, color=(0.96, 0.30, 0.30, 1), halign='center', size_hint_y=None, height=62))
        root.add_widget(make_label(
            "Барои идомаи кор бо «Kasai man PRO», ID-и худро истифода баред ва калиди фаъолсозиро ворид кунед.",
            font_size='13sp',
            color=(0.78, 0.84, 0.94, 1),
            halign='center',
            size_hint_y=None,
            height=84
        ))

        id_card = PremiumCard(
            orientation='vertical',
            bg=(0.12, 0.09, 0.14, 1),
            border=(0.96, 0.62, 0.04, 0.75),
            padding=[22, 18, 22, 18],
            spacing=8,
            size_hint_y=None,
            height=135
        )
        id_card.add_widget(make_label("ID-И ШАХСИИ МУШТАРӢ", font_size='11sp', bold=True, color=(0.75, 0.68, 0.58, 1), halign='center', size_hint_y=None, height=30))
        self.client_id_lbl = make_label("KM-1000", font_size='24sp', bold=True, color=(0.96, 0.62, 0.04, 1), halign='center', size_hint_y=None, height=58)
        id_card.add_widget(self.client_id_lbl)
        root.add_widget(id_card)

        key_card = PremiumCard(orientation='vertical', padding=[20, 18, 20, 18], spacing=12, size_hint_y=None, height=235)
        key_card.add_widget(make_label("Калиди фаъолсозӣ:", font_size='13sp', bold=True, size_hint_y=None, height=34))
        self.key_input = ModernInput(hint="Масалан: KM30D-A1B2C3")
        self.key_msg = make_label("", font_size='12sp', bold=True, color=(0.96, 0.30, 0.30, 1), halign='center', size_hint_y=None, height=40)
        key_card.add_widget(self.key_input)
        key_card.add_widget(self.key_msg)
        root.add_widget(key_card)

        act_btn = GradientBannerBtn(text="Фаъол кардани лимит", size_hint_y=None, height=96)
        act_btn.bind(on_release=self.activate_with_key)
        root.add_widget(act_btn)

        adm_btn = GradientBannerBtn(text="Панели Соҳибмулк / Дар бораи муаллиф", bg_rgb=(0.22, 0.25, 0.34), font_size='13sp', size_hint_y=None, height=80)
        adm_btn.bind(on_release=lambda inst: setattr(self.manager, 'current', 'author_about'))
        root.add_widget(adm_btn)

        scroll.add_widget(root)
        self.add_widget(scroll)

    def on_pre_enter(self):
        st = get_license_status()
        self.client_id_lbl.text = st["client_id"]
        self.key_msg.text = ""

    def activate_with_key(self, instance):
        st = get_license_status()
        days = verify_activation_key(st["client_id"], self.key_input.text)
        if not days:
            self.key_msg.text = "Калиди фаъолсозӣ барои ин ID нодуруст аст!"
            self.key_msg.color = (0.96, 0.30, 0.30, 1)
            return

        activate_license_days(days, f"Обунаи тасдиқшуда ({days} рӯз)")
        self.key_msg.text = f"Лимит барои {days} рӯз фаъол шуд!"
        self.key_msg.color = (0.15, 0.85, 0.58, 1)
        self.key_input.text = ""
        self.manager.current = "dashboard"


# ==================== ПАНЕЛИ МАХФИИ СОҲИБМУЛК (ADMIN ЛИМИТ ВА ИСТИФОДАБАРАНДАГОН) ====================
class AdminPanelScreen(Screen):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        scroll = ScrollView(do_scroll_x=False)
        root = BoxLayout(orientation='vertical', padding=[24, 24, 24, 28], spacing=16, size_hint_y=None)
        root.bind(minimum_height=root.setter('height'))

        top = BoxLayout(size_hint_y=None, height=78, spacing=18)
        back_btn = GradientBannerBtn(text="< Бозгашт", bg_rgb=(0.14, 0.19, 0.29), font_size='14sp', size_hint=(None, None), size=(175, 72))
        back_btn.bind(on_release=lambda inst: setattr(self.manager, 'current', 'author_about'))
        title = make_label("Панели Соҳибмулк", font_size='19sp', bold=True, halign='left')
        top.add_widget(back_btn)
        top.add_widget(title)
        root.add_widget(top)

        info_card = PremiumCard(
            orientation='vertical',
            bg=(0.08, 0.13, 0.21, 1),
            border=(0.22, 0.74, 0.97, 0.65),
            padding=[20, 16, 20, 16],
            spacing=6,
            size_hint_y=None,
            height=195
        )
        self.adm_user_lbl = make_label("Истифодабаранда: —", font_size='14sp', bold=True, size_hint_y=None, height=34)
        self.adm_cid_lbl = make_label("ID муштарӣ: KM-1000", font_size='15sp', bold=True, color=(0.96, 0.62, 0.04, 1), size_hint_y=None, height=38)
        self.adm_status_lbl = make_label("Лимит: —", font_size='13sp', bold=True, color=(0.15, 0.85, 0.58, 1), size_hint_y=None, height=36)
        self.adm_exp_lbl = make_label("То: —", font_size='12sp', color=(0.75, 0.82, 0.92, 1), size_hint_y=None, height=34)
        info_card.add_widget(self.adm_user_lbl)
        info_card.add_widget(self.adm_cid_lbl)
        info_card.add_widget(self.adm_status_lbl)
        info_card.add_widget(self.adm_exp_lbl)
        root.add_widget(info_card)

        gen_card = PremiumCard(orientation='vertical', padding=[20, 18, 20, 18], spacing=12, size_hint_y=None, height=330)
        gen_card.add_widget(make_label("Додани лимит барои шумораи рӯзҳои дилхоҳ:", font_size='14sp', bold=True, size_hint_y=None, height=38))

        self.days_input = ModernInput(hint="Чанд рӯз лимит диҳем (масалан: 30)", input_filter='int')
        self.days_input.text = "30"
        gen_card.add_widget(self.days_input)

        gen_btn = GradientBannerBtn(text="Сохтани калиди лимит", bg_rgb=(0.14, 0.45, 0.85), size_hint_y=None, height=82)
        gen_btn.bind(on_release=self.create_key_for_days)
        gen_card.add_widget(gen_btn)

        self.generated_key_lbl = make_label("Калид: —", font_size='15sp', bold=True, color=(0.96, 0.62, 0.04, 1), halign='center', size_hint_y=None, height=50)
        gen_card.add_widget(self.generated_key_lbl)
        root.add_widget(gen_card)

        direct_grant_btn = GradientBannerBtn(
            text="Фаъолсозии фаврии ҳамин рӯзҳо",
            size_hint_y=None,
            height=88
        )
        direct_grant_btn.bind(on_release=self.grant_days_directly)
        root.add_widget(direct_grant_btn)

        root.add_widget(make_label("Таърихи лимит ва фаъолсозиҳо", font_size='14sp', bold=True, size_hint_y=None, height=40))
        self.hist_box = BoxLayout(orientation='vertical', spacing=10, size_hint_y=None)
        self.hist_box.bind(minimum_height=self.hist_box.setter('height'))
        root.add_widget(self.hist_box)

        scroll.add_widget(root)
        self.add_widget(scroll)

    def on_pre_enter(self):
        self.refresh_admin_ui()

    def refresh_admin_ui(self):
        prof = load_user_profile() or {}
        st = get_license_status()
        uname = prof.get("name", "Сабт нашудааст")
        ulogin = prof.get("login", "—")
        self.adm_user_lbl.text = f"Истифодабаранда: {uname}  ({ulogin})"
        self.adm_cid_lbl.text = f"ID муштарӣ: {st['client_id']}"
        if st["active"]:
            self.adm_status_lbl.text = f"Лимит: Фаъол ({st['days_left']} рӯз боқӣ монд)"
            self.adm_status_lbl.color = (0.15, 0.85, 0.58, 1)
        else:
            self.adm_status_lbl.text = "Лимит: Анҷом ёфтааст"
            self.adm_status_lbl.color = (0.96, 0.30, 0.30, 1)
        self.adm_exp_lbl.text = f"Нақша: {st['plan_name']}  •  Мӯҳлат то: {st['expires_str']}"

        self.hist_box.clear_widgets()
        for item in st.get("history", [])[:8]:
            h_card = PremiumCard(padding=[18, 12, 18, 12], spacing=4, size_hint_y=None, height=92)
            l_box = BoxLayout(orientation='vertical')
            l_box.add_widget(make_label(item.get("plan", "Лимит"), font_size='13sp', bold=True))
            l_box.add_widget(make_label(item.get("date", ""), font_size='11sp', color=(0.60, 0.68, 0.80, 1)))
            r_lbl = make_label(f"+{item.get('days', 0)} рӯз", font_size='13sp', bold=True, color=(0.15, 0.85, 0.58, 1), halign='right', size_hint_x=None, width=135)
            h_card.add_widget(l_box)
            h_card.add_widget(r_lbl)
            self.hist_box.add_widget(h_card)

    def create_key_for_days(self, instance):
        if not self.days_input.text.strip():
            return
        days = int(self.days_input.text.strip())
        if days <= 0:
            return
        st = get_license_status()
        key = generate_activation_key(st["client_id"], days)
        self.generated_key_lbl.text = f"Калид ({days} рӯз): {key}"

    def grant_days_directly(self, instance):
        if not self.days_input.text.strip():
            return
        days = int(self.days_input.text.strip())
        if days <= 0:
            return
        activate_license_days(days, f"Иҷозати соҳибмулк ({days} рӯз)")
        self.refresh_admin_ui()
        self.generated_key_lbl.text = f"Лимит +{days} рӯз фаъол шуд!"


# ==================== ЭКРАНИ АМБОР ====================
class InventoryScreen(Screen):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        root = BoxLayout(orientation='vertical', padding=[24, 24, 24, 20], spacing=16)

        top = BoxLayout(size_hint_y=None, height=78, spacing=18)
        back_btn = GradientBannerBtn(text="< Бозгашт", bg_rgb=(0.14, 0.19, 0.29), font_size='14sp', size_hint=(None, None), size=(175, 72))
        back_btn.bind(on_release=lambda x: setattr(self.manager, 'current', 'dashboard'))
        title = make_label("Анбор", font_size='20sp', bold=True, halign='left')
        add_small = GradientBannerBtn(text="+ Нав", font_size='14sp', size_hint=(None, None), size=(135, 72))
        add_small.bind(on_release=lambda x: setattr(self.manager, 'current', 'add_product'))
        top.add_widget(back_btn)
        top.add_widget(title)
        top.add_widget(add_small)
        root.add_widget(top)

        summary_card = PremiumCard(
            bg=(0.09, 0.13, 0.22, 1),
            border=(0.96, 0.62, 0.04, 0.55),
            padding=[22, 16, 22, 16],
            size_hint_y=None,
            height=115
        )
        left_s = BoxLayout(orientation='vertical')
        left_s.add_widget(make_label("АРЗИШИ УМУМИИ АМБОР", font_size='11sp', bold=True, color=(0.60, 0.68, 0.80, 1)))
        self.total_val_lbl = make_label("0.00 TJS", font_size='20sp', bold=True, color=(0.96, 0.62, 0.04, 1))
        left_s.add_widget(self.total_val_lbl)

        self.count_badge = make_label("0 мол", font_size='14sp', bold=True, color=(0.20, 0.90, 0.65, 1), halign='right', size_hint_x=None, width=165)
        summary_card.add_widget(left_s)
        summary_card.add_widget(self.count_badge)
        root.add_widget(summary_card)

        self.search_in = ModernInput(hint="Ҷустуҷӯ бо ном ё штрих-код...")
        self.search_in.bind(text=lambda inst, val: self.load_inventory(val))
        root.add_widget(self.search_in)

        scroll = ScrollView(do_scroll_x=False)
        self.list_box = BoxLayout(orientation='vertical', spacing=14, size_hint_y=None)
        self.list_box.bind(minimum_height=self.list_box.setter('height'))
        scroll.add_widget(self.list_box)
        root.add_widget(scroll)

        self.add_widget(root)

    def on_pre_enter(self):
        touch_session()
        self.search_in.text = ""
        self.load_inventory("")

    def load_inventory(self, query=""):
        self.list_box.clear_widgets()
        items = get_all_products(query)

        total_stock_value = sum(sell_p * qty for _, _, _, sell_p, qty in items)
        self.total_val_lbl.text = f"{total_stock_value:,.2f} TJS"
        self.count_badge.text = f"{len(items)} намуд"

        if not items:
            self.list_box.add_widget(
                make_label(
                    "Дар анбор мол ёфт нашуд.\nТугмаи «+ Нав»-ро пахш карда мол илова кунед.",
                    font_size='14sp',
                    color=(0.55, 0.63, 0.75, 1),
                    halign='center',
                    size_hint_y=None,
                    height=130
                )
            )
            return

        for bc, name, buy_p, sell_p, qty in items:
            is_low = qty <= 5
            border_col = (0.94, 0.27, 0.27, 0.85) if is_low else (0.18, 0.24, 0.36, 0.9)
            stock_col = (0.96, 0.30, 0.30, 1) if is_low else (0.15, 0.85, 0.58, 1)
            stock_txt = f"КАМ: {qty} дона" if is_low else f"{qty} дона"

            card = PremiumCard(
                orientation='vertical',
                border=border_col,
                padding=[22, 16, 22, 16],
                spacing=10,
                size_hint_y=None,
                height=215
            )

            row1 = BoxLayout(size_hint_y=None, height=48, spacing=10)
            row1.add_widget(make_label(name, font_size='15sp', bold=True))
            row1.add_widget(make_label(stock_txt, font_size='13sp', bold=True, color=stock_col, halign='right', size_hint_x=None, width=190))

            row2 = BoxLayout(size_hint_y=None, height=40)
            row2.add_widget(make_label(f"Фурӯш: {sell_p} TJS  |  Харид: {buy_p} TJS", font_size='12sp', color=(0.65, 0.74, 0.86, 1)))
            row2.add_widget(make_label(f"#{bc}", font_size='11sp', color=(0.48, 0.56, 0.68, 1), halign='right', size_hint_x=None, width=190))

            actions = BoxLayout(size_hint_y=None, height=66, spacing=10)
            btn_plus = GradientBannerBtn(text="+1 дона", bg_rgb=(0.05, 0.62, 0.43), font_size='13sp', radius=14)
            btn_plus.bind(on_release=lambda inst, b=bc: self.add_one(b))

            btn_edit = GradientBannerBtn(text="Тағйир", bg_rgb=(0.16, 0.35, 0.65), font_size='13sp', radius=14)
            btn_edit.bind(on_release=lambda inst, item=(bc, name, buy_p, sell_p, qty): self.open_edit_popup(item))

            btn_del = GradientBannerBtn(text="Ҳазф", bg_rgb=(0.55, 0.16, 0.20), font_size='13sp', radius=14, size_hint_x=None, width=140)
            btn_del.bind(on_release=lambda inst, b=bc, n=name: self.confirm_delete(b, n))

            actions.add_widget(btn_plus)
            actions.add_widget(btn_edit)
            actions.add_widget(btn_del)

            card.add_widget(row1)
            card.add_widget(row2)
            card.add_widget(actions)
            self.list_box.add_widget(card)

    def add_one(self, barcode):
        touch_session()
        quick_add_stock(barcode, 1)
        self.load_inventory(self.search_in.text)

    def open_edit_popup(self, item):
        bc, name, buy_p, sell_p, qty = item
        scroll = ScrollView(do_scroll_x=False)
        box = BoxLayout(orientation='vertical', padding=20, spacing=12, size_hint_y=None)
        box.bind(minimum_height=box.setter('height'))

        in_name = ModernInput(hint="Номи мол")
        in_name.text = name
        in_buy = ModernInput(hint="Нархи харид", input_filter='float')
        in_buy.text = str(buy_p)
        in_sell = ModernInput(hint="Нархи фурӯш", input_filter='float')
        in_sell.text = str(sell_p)
        in_qty = ModernInput(hint="Шумора дар анбор", input_filter='int')
        in_qty.text = str(qty)

        box.add_widget(make_label("Номи мол:", font_size='13sp', size_hint_y=None, height=34))
        box.add_widget(in_name)
        box.add_widget(make_label("Нархи харид (TJS):", font_size='13sp', size_hint_y=None, height=34))
        box.add_widget(in_buy)
        box.add_widget(make_label("Нархи фурӯш (TJS):", font_size='13sp', size_hint_y=None, height=34))
        box.add_widget(in_sell)
        box.add_widget(make_label("Шумораи нав:", font_size='13sp', size_hint_y=None, height=34))
        box.add_widget(in_qty)

        btns = BoxLayout(size_hint_y=None, height=86, spacing=12)
        save_b = GradientBannerBtn(text="Сабт", font_size='15sp')
        cancel_b = GradientBannerBtn(text="Бекор", bg_rgb=(0.30, 0.20, 0.24), font_size='15sp')
        btns.add_widget(cancel_b)
        btns.add_widget(save_b)
        box.add_widget(btns)

        scroll.add_widget(box)
        popup = Popup(
            title=f"Таҳрири мол (#{bc})",
            title_size='15sp',
            content=scroll,
            size_hint=(0.94, 0.82),
            pos_hint={'top': 0.96},
            background_color=(0.04, 0.06, 0.11, 0.98)
        )

        def do_save(inst):
            if in_name.text.strip() and in_buy.text and in_sell.text and in_qty.text:
                touch_session()
                edit_product_exact(
                    bc,
                    in_name.text.strip(),
                    float(in_buy.text),
                    float(in_sell.text),
                    int(in_qty.text)
                )
                popup.dismiss()
                self.load_inventory(self.search_in.text)

        save_b.bind(on_release=do_save)
        cancel_b.bind(on_release=popup.dismiss)
        popup.open()

    def confirm_delete(self, barcode, name):
        box = BoxLayout(orientation='vertical', padding=22, spacing=18)
        box.add_widget(make_label(f"Оё мутмаин ҳастед, ки моли «{name}»-ро аз анбор ҳазф мекунед?", halign='center'))
        btns = BoxLayout(size_hint_y=None, height=82, spacing=12)
        no_b = GradientBannerBtn(text="Не, монад", bg_rgb=(0.16, 0.22, 0.34), font_size='14sp')
        yes_b = GradientBannerBtn(text="Бале, ҳазф", bg_rgb=(0.75, 0.18, 0.22), font_size='14sp')
        btns.add_widget(no_b)
        btns.add_widget(yes_b)
        box.add_widget(btns)

        popup = Popup(
            title="Тасдиқи ҳазф",
            title_size='15sp',
            content=box,
            size_hint=(0.90, 0.44),
            background_color=(0.04, 0.06, 0.11, 0.98)
        )

        def do_del(inst):
            touch_session()
            delete_product(barcode)
            popup.dismiss()
            self.load_inventory(self.search_in.text)

        no_b.bind(on_release=popup.dismiss)
        yes_b.bind(on_release=do_del)
        popup.open()


# ==================== ЭКРАНИ ДАФТАРИ ҚАРЗҲО ====================
class DebtScreen(Screen):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        root = BoxLayout(orientation='vertical', padding=[24, 24, 24, 20], spacing=16)

        top = BoxLayout(size_hint_y=None, height=78, spacing=18)
        back_btn = GradientBannerBtn(text="< Бозгашт", bg_rgb=(0.14, 0.19, 0.29), font_size='14sp', size_hint=(None, None), size=(175, 72))
        back_btn.bind(on_release=lambda x: setattr(self.manager, 'current', 'dashboard'))
        title = make_label("Қарзҳо", font_size='20sp', bold=True, halign='left')
        add_debt_btn = GradientBannerBtn(text="+ Қарз", bg_rgb=(0.85, 0.24, 0.24), font_size='14sp', size_hint=(None, None), size=(145, 72))
        add_debt_btn.bind(on_release=self.open_add_debt_popup)
        top.add_widget(back_btn)
        top.add_widget(title)
        top.add_widget(add_debt_btn)
        root.add_widget(top)

        summary_card = PremiumCard(
            bg=(0.14, 0.09, 0.12, 1),
            border=(0.94, 0.27, 0.27, 0.65),
            padding=[22, 16, 22, 16],
            size_hint_y=None,
            height=115
        )
        left_s = BoxLayout(orientation='vertical')
        left_s.add_widget(make_label("ҶАМЪИ ҚАРЗҲОИ МИЗОҶОН", font_size='11sp', bold=True, color=(0.75, 0.62, 0.65, 1)))
        self.total_debt_lbl = make_label("0.00 TJS", font_size='21sp', bold=True, color=(0.96, 0.30, 0.30, 1))
        left_s.add_widget(self.total_debt_lbl)

        self.debtors_badge = make_label("0 нафар", font_size='14sp', bold=True, color=(0.95, 0.70, 0.70, 1), halign='right', size_hint_x=None, width=165)
        summary_card.add_widget(left_s)
        summary_card.add_widget(self.debtors_badge)
        root.add_widget(summary_card)

        self.search_in = ModernInput(hint="Ҷустуҷӯ бо ном ё телефон...")
        self.search_in.bind(text=lambda inst, val: self.load_debts(val))
        root.add_widget(self.search_in)

        scroll = ScrollView(do_scroll_x=False)
        self.list_box = BoxLayout(orientation='vertical', spacing=14, size_hint_y=None)
        self.list_box.bind(minimum_height=self.list_box.setter('height'))
        scroll.add_widget(self.list_box)
        root.add_widget(scroll)

        self.add_widget(root)

    def on_pre_enter(self):
        touch_session()
        self.search_in.text = ""
        self.load_debts("")

    def load_debts(self, query=""):
        self.list_box.clear_widgets()
        rows = get_all_debts(query)

        total_sum = sum(r[4] for r in rows)
        self.total_debt_lbl.text = f"{total_sum:,.2f} TJS"
        self.debtors_badge.text = f"{len(rows)} нафар"

        if not rows:
            self.list_box.add_widget(
                make_label(
                    "Ҳоло ягон қарздор сабт нашудааст.\nТугмаи «+ Қарз»-ро пахш карда қарзи навро сабт кунед.",
                    font_size='14sp',
                    color=(0.55, 0.63, 0.75, 1),
                    halign='center',
                    size_hint_y=None,
                    height=130
                )
            )
            return

        for debt_id, customer, phone, note, amount, dt_str in rows:
            card = PremiumCard(
                orientation='vertical',
                border=(0.94, 0.27, 0.27, 0.55),
                padding=[22, 16, 22, 16],
                spacing=10,
                size_hint_y=None,
                height=215
            )

            row1 = BoxLayout(size_hint_y=None, height=48, spacing=10)
            row1.add_widget(make_label(customer, font_size='15sp', bold=True))
            row1.add_widget(make_label(f"{amount:.2f} TJS", font_size='15sp', bold=True, color=(0.96, 0.30, 0.30, 1), halign='right', size_hint_x=None, width=200))

            meta_txt = f"Тел: {phone or '—'}  •  {dt_str}"
            if note:
                meta_txt += f"  ({note})"
            row2 = make_label(meta_txt, font_size='12sp', color=(0.65, 0.74, 0.86, 1), size_hint_y=None, height=38)

            actions = BoxLayout(size_hint_y=None, height=66, spacing=12)
            btn_part = GradientBannerBtn(text="Қисман пардохт", bg_rgb=(0.16, 0.35, 0.65), font_size='13sp', radius=14)
            btn_part.bind(on_release=lambda inst, d=(debt_id, customer, amount): self.open_pay_popup(d))

            btn_full = GradientBannerBtn(text="Пурра пардохт", bg_rgb=(0.05, 0.62, 0.43), font_size='13sp', radius=14)
            btn_full.bind(on_release=lambda inst, did=debt_id, amt=amount: self.pay_full(did, amt))

            actions.add_widget(btn_part)
            actions.add_widget(btn_full)

            card.add_widget(row1)
            card.add_widget(row2)
            card.add_widget(actions)
            self.list_box.add_widget(card)

    def pay_full(self, debt_id, amount):
        touch_session()
        pay_debt_amount(debt_id, amount)
        self.load_debts(self.search_in.text)

    def open_pay_popup(self, debt_info):
        debt_id, customer, amount = debt_info
        scroll = ScrollView(do_scroll_x=False)
        box = BoxLayout(orientation='vertical', padding=22, spacing=14, size_hint_y=None)
        box.bind(minimum_height=box.setter('height'))

        box.add_widget(make_label(f"Мизоҷ: {customer}\nҚарзи боқимонда: {amount:.2f} TJS", font_size='14sp', size_hint_y=None, height=75))

        in_pay = ModernInput(hint="Маблағи супорида (TJS)", input_filter='float')
        box.add_widget(in_pay)

        btns = BoxLayout(size_hint_y=None, height=86, spacing=10)
        cancel_b = GradientBannerBtn(text="Бекор", bg_rgb=(0.30, 0.20, 0.24), font_size='14sp')
        ok_b = GradientBannerBtn(text="Қабули пул", font_size='14sp')
        btns.add_widget(cancel_b)
        btns.add_widget(ok_b)
        box.add_widget(btns)

        scroll.add_widget(box)
        popup = Popup(
            title="Пардохти қарз",
            title_size='15sp',
            content=scroll,
            size_hint=(0.92, 0.55),
            pos_hint={'top': 0.96},
            background_color=(0.04, 0.06, 0.11, 0.98)
        )

        def confirm_pay(inst):
            if in_pay.text.strip():
                val = float(in_pay.text)
                if val > 0:
                    touch_session()
                    pay_debt_amount(debt_id, val)
                    popup.dismiss()
                    self.load_debts(self.search_in.text)

        cancel_b.bind(on_release=popup.dismiss)
        ok_b.bind(on_release=confirm_pay)
        popup.open()

    def open_add_debt_popup(self, instance):
        scroll = ScrollView(do_scroll_x=False)
        box = BoxLayout(orientation='vertical', padding=20, spacing=12, size_hint_y=None)
        box.bind(minimum_height=box.setter('height'))

        in_cust = ModernInput(hint="Номи мизоҷ (масалан: Аҳмадов С.)")
        in_phone = ModernInput(hint="Телефон (ихтиёрӣ)")
        in_note = ModernInput(hint="Кадом мол (масалан: 1 халта орд)")
        in_amt = ModernInput(hint="Маблағи қарз (TJS)", input_filter='float')

        box.add_widget(make_label("Номи қарздор:", font_size='13sp', size_hint_y=None, height=34))
        box.add_widget(in_cust)
        box.add_widget(make_label("Телефон:", font_size='13sp', size_hint_y=None, height=34))
        box.add_widget(in_phone)
        box.add_widget(make_label("Тавсиф / Мол:", font_size='13sp', size_hint_y=None, height=34))
        box.add_widget(in_note)
        box.add_widget(make_label("Маблағ (TJS):", font_size='13sp', size_hint_y=None, height=34))
        box.add_widget(in_amt)

        btns = BoxLayout(size_hint_y=None, height=86, spacing=12)
        cancel_b = GradientBannerBtn(text="Бекор", bg_rgb=(0.30, 0.20, 0.24), font_size='14sp')
        save_b = GradientBannerBtn(text="Сабти қарз", bg_rgb=(0.85, 0.24, 0.24), font_size='14sp')
        btns.add_widget(cancel_b)
        btns.add_widget(save_b)
        box.add_widget(btns)

        scroll.add_widget(box)
        popup = Popup(
            title="Сабти қарзи нав",
            title_size='15sp',
            content=scroll,
            size_hint=(0.94, 0.84),
            pos_hint={'top': 0.96},
            background_color=(0.04, 0.06, 0.11, 0.98)
        )

        def save_debt(inst):
            if in_cust.text.strip() and in_amt.text.strip():
                touch_session()
                add_debt_record(
                    in_cust.text.strip(),
                    in_phone.text.strip(),
                    in_note.text.strip(),
                    float(in_amt.text)
                )
                popup.dismiss()
                self.load_debts(self.search_in.text)

        cancel_b.bind(on_release=popup.dismiss)
        save_b.bind(on_release=save_debt)
        popup.open()


# ==================== ЭКРАНИ ҲИСОБОТ ВА ОМОР ====================
class ReportsScreen(Screen):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        scroll = ScrollView(do_scroll_x=False)
        root = BoxLayout(orientation='vertical', padding=[24, 24, 24, 24], spacing=18, size_hint_y=None)
        root.bind(minimum_height=root.setter('height'))

        top = BoxLayout(size_hint_y=None, height=78, spacing=18)
        back_btn = GradientBannerBtn(text="< Бозгашт", bg_rgb=(0.14, 0.19, 0.29), font_size='14sp', size_hint=(None, None), size=(175, 72))
        back_btn.bind(on_release=lambda x: setattr(self.manager, 'current', 'dashboard'))
        title = make_label("Ҳисобот", font_size='20sp', bold=True, halign='left')
        top.add_widget(back_btn)
        top.add_widget(title)
        root.add_widget(top)

        main_card = PremiumCard(
            orientation='vertical',
            bg=(0.07, 0.14, 0.22, 1),
            border=(0.22, 0.74, 0.97, 0.7),
            padding=[24, 20, 24, 20],
            spacing=12,
            size_hint_y=None,
            height=295
        )
        main_card.add_widget(make_label("ФОИДАИ СОФИ УМУМӢ", font_size='12sp', bold=True, color=(0.58, 0.72, 0.88, 1), size_hint_y=None, height=36))
        self.net_profit_lbl = make_label("+0.00 TJS", font_size='26sp', bold=True, color=(0.15, 0.85, 0.58, 1), size_hint_y=None, height=72)
        main_card.add_widget(self.net_profit_lbl)

        self.rev_line_lbl = make_label("Савдои умумӣ: 0.00 TJS", font_size='14sp', color=(0.90, 0.94, 1, 1), size_hint_y=None, height=42)
        self.margin_line_lbl = make_label("Фоизи фоида (Маржа): 0.0%", font_size='13sp', bold=True, color=(0.22, 0.74, 0.97, 1), size_hint_y=None, height=40)
        main_card.add_widget(self.rev_line_lbl)
        main_card.add_widget(self.margin_line_lbl)
        root.add_widget(main_card)

        stats_grid = GridLayout(cols=2, spacing=14, size_hint_y=None, height=165)

        c1 = PremiumCard(orientation='vertical', padding=[18, 14, 18, 14], spacing=6)
        c1.add_widget(make_label("ЧЕКҲО / МОЛҲО", font_size='11sp', bold=True, color=(0.60, 0.68, 0.80, 1)))
        self.checks_items_lbl = make_label("0 чек / 0 дона", font_size='15sp', bold=True)
        c1.add_widget(self.checks_items_lbl)

        c2 = PremiumCard(orientation='vertical', padding=[18, 14, 18, 14], spacing=6)
        c2.add_widget(make_label("ФОИДАИ ИНТИЗОРИИ АМБОР", font_size='11sp', bold=True, color=(0.60, 0.68, 0.80, 1)))
        self.stock_potential_lbl = make_label("+0.00 TJS", font_size='15sp', bold=True, color=(0.96, 0.62, 0.04, 1))
        c2.add_widget(self.stock_potential_lbl)

        stats_grid.add_widget(c1)
        stats_grid.add_widget(c2)
        root.add_widget(stats_grid)

        root.add_widget(make_label("Молҳои серфурӯштарин (ТОП)", font_size='15sp', bold=True, color=(0.92, 0.95, 1, 1), size_hint_y=None, height=45))
        self.top_box = BoxLayout(orientation='vertical', spacing=12, size_hint_y=None)
        self.top_box.bind(minimum_height=self.top_box.setter('height'))
        root.add_widget(self.top_box)

        scroll.add_widget(root)
        self.add_widget(scroll)

    def on_pre_enter(self):
        touch_session()
        self.load_report()

    def load_report(self):
        rev, prof, items_sold, checks, stock_cost, stock_retail, top_products = get_analytics_report()
        margin = (prof / rev * 100.0) if rev > 0 else 0.0
        potential_profit = max(0.0, stock_retail - stock_cost)

        self.net_profit_lbl.text = f"+{prof:,.2f} TJS"
        self.rev_line_lbl.text = f"Савдои умумӣ: {rev:,.2f} TJS"
        self.margin_line_lbl.text = f"Фоизи фоида (Маржа): {margin:.1f}%"
        self.checks_items_lbl.text = f"{checks} чек  •  {items_sold} дона"
        self.stock_potential_lbl.text = f"+{potential_profit:,.2f} TJS"

        self.top_box.clear_widgets()
        if not top_products:
            self.top_box.add_widget(make_label("Ҳоло маълумоти фурӯш нест", font_size='13sp', color=(0.55, 0.63, 0.75, 1), size_hint_y=None, height=60))
            return

        for idx, (name, sq, st, sp) in enumerate(top_products, start=1):
            row = PremiumCard(padding=[20, 14, 20, 14], spacing=10, size_hint_y=None, height=115)
            left = BoxLayout(orientation='vertical', spacing=4)
            left.add_widget(make_label(f"{idx}. {name}", font_size='14sp', bold=True))
            left.add_widget(make_label(f"Фурӯхта шуд: {sq} дона  •  Маблағ: {st:.2f} TJS", font_size='11sp', color=(0.60, 0.68, 0.80, 1)))
            right = make_label(f"+{sp:.2f} TJS", font_size='14sp', bold=True, color=(0.15, 0.85, 0.58, 1), halign='right', size_hint_x=None, width=190)
            row.add_widget(left)
            row.add_widget(right)
            self.top_box.add_widget(row)


# ==================== ЭКРАНИ ИЛОВАИ МОЛ БА АМБОР ====================
class AddProductScreen(Screen):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        scroll = ScrollView(do_scroll_x=False)
        root = BoxLayout(orientation='vertical', padding=[26, 26, 26, 26], spacing=18, size_hint_y=None)
        root.bind(minimum_height=root.setter('height'))

        top = BoxLayout(size_hint_y=None, height=80, spacing=18)
        back_btn = GradientBannerBtn(text="< Бозгашт", bg_rgb=(0.14, 0.19, 0.29), font_size='14sp', size_hint=(None, None), size=(175, 72))
        back_btn.bind(on_release=lambda x: setattr(self.manager, 'current', 'dashboard'))
        title = make_label("Иловаи мол", font_size='20sp', bold=True, halign='left')
        top.add_widget(back_btn)
        top.add_widget(title)
        root.add_widget(top)

        scan_btn = GradientBannerBtn(text="[ КАМЕРА ]  Скан кардани штрих-код", bg_rgb=(0.14, 0.45, 0.85), size_hint_y=None, height=95)
        scan_btn.bind(on_release=self.open_scanner)
        root.add_widget(scan_btn)

        form = PremiumCard(orientation='vertical', padding=[22, 22, 22, 22], spacing=14, size_hint_y=None, height=820)

        self.barcode_in = ModernInput(hint="Штрих-код")
        self.name_in = ModernInput(hint="Номи мол (масалан: Шири 1л)")
        self.buy_in = ModernInput(hint="Нархи харид (TJS)", input_filter='float')
        self.sell_in = ModernInput(hint="Нархи фурӯш (TJS)", input_filter='float')
        self.qty_in = ModernInput(hint="Шумора (дона/кг)", input_filter='int')

        form.add_widget(make_label("Штрих-код:", font_size='13sp', color=(0.65, 0.73, 0.85, 1), size_hint_y=None, height=32))
        form.add_widget(self.barcode_in)
        form.add_widget(make_label("Номи мол:", font_size='13sp', color=(0.65, 0.73, 0.85, 1), size_hint_y=None, height=32))
        form.add_widget(self.name_in)
        form.add_widget(make_label("Нархи харид (TJS):", font_size='13sp', color=(0.65, 0.73, 0.85, 1), size_hint_y=None, height=32))
        form.add_widget(self.buy_in)
        form.add_widget(make_label("Нархи фурӯш (TJS):", font_size='13sp', color=(0.65, 0.73, 0.85, 1), size_hint_y=None, height=32))
        form.add_widget(self.sell_in)
        form.add_widget(make_label("Миқдор (Шумора):", font_size='13sp', color=(0.65, 0.73, 0.85, 1), size_hint_y=None, height=32))
        form.add_widget(self.qty_in)
        root.add_widget(form)

        self.msg_lbl = make_label("", font_size='13sp', bold=True, color=(0.15, 0.85, 0.58, 1), halign='center', size_hint_y=None, height=44)
        root.add_widget(self.msg_lbl)

        save_btn = GradientBannerBtn(text="Сабт кардан ба анбор", size_hint_y=None, height=98)
        save_btn.bind(on_release=self.save_product)
        root.add_widget(save_btn)

        scroll.add_widget(root)
        self.add_widget(scroll)

    def on_pre_enter(self):
        touch_session()

    def open_scanner(self, instance):
        DirectCameraScanPopup(on_detected_callback=self.on_barcode_scanned).open()

    def on_barcode_scanned(self, code):
        self.barcode_in.text = code
        existing = get_product_by_barcode(code)
        if existing:
            self.name_in.text = existing[1]
            self.buy_in.text = str(existing[2])
            self.sell_in.text = str(existing[3])
            self.msg_lbl.text = f"Мол ёфт шуд (дар анбор: {existing[4]}). Миқдори навро илова кунед!"
            self.msg_lbl.color = (0.22, 0.74, 0.97, 1)
        else:
            self.msg_lbl.text = f"Штрих-код хонда шуд: {code}"
            self.msg_lbl.color = (0.15, 0.85, 0.58, 1)

    def save_product(self, instance):
        bc = self.barcode_in.text.strip()
        nm = self.name_in.text.strip()
        if not bc or not nm or not self.buy_in.text or not self.sell_in.text or not self.qty_in.text:
            self.msg_lbl.text = "Лутфан ҳамаи майдонҳоро пур кунед!"
            self.msg_lbl.color = (0.96, 0.30, 0.30, 1)
            return

        touch_session()
        buy_p = float(self.buy_in.text)
        sell_p = float(self.sell_in.text)
        qty_v = int(self.qty_in.text)

        save_or_update_product(bc, nm, buy_p, sell_p, qty_v)
        self.msg_lbl.text = f"Сабт шуд: {nm} (+{qty_v} дона)!"
        self.msg_lbl.color = (0.15, 0.85, 0.58, 1)

        self.barcode_in.text = ""
        self.name_in.text = ""
        self.buy_in.text = ""
        self.sell_in.text = ""
        self.qty_in.text = ""


# ==================== ЭКРАНИ ФУРӮШ (КАССА БО ШТРИХ-КОД) ====================
class SalesScreen(Screen):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.cart = {}

        root = BoxLayout(orientation='vertical', padding=[24, 24, 24, 24], spacing=16)

        top = BoxLayout(size_hint_y=None, height=80, spacing=18)
        back_btn = GradientBannerBtn(text="< Бозгашт", bg_rgb=(0.14, 0.19, 0.29), font_size='14sp', size_hint=(None, None), size=(175, 72))
        back_btn.bind(on_release=lambda x: setattr(self.manager, 'current', 'dashboard'))
        title = make_label("Касса", font_size='20sp', bold=True, halign='left')
        top.add_widget(back_btn)
        top.add_widget(title)
        root.add_widget(top)

        scan_sell_btn = GradientBannerBtn(text="[ КАМЕРА ]  Скан кардани мол ба чек", bg_rgb=(0.14, 0.45, 0.85), size_hint_y=None, height=95)
        scan_sell_btn.bind(on_release=self.open_scanner)
        root.add_widget(scan_sell_btn)

        self.info_lbl = make_label("Барои оғози чек штрих-кодро скан кунед", font_size='13sp', color=(0.65, 0.73, 0.85, 1), halign='center', size_hint_y=None, height=40)
        root.add_widget(self.info_lbl)

        scroll = ScrollView(do_scroll_x=False)
        self.cart_box = BoxLayout(orientation='vertical', spacing=12, size_hint_y=None)
        self.cart_box.bind(minimum_height=self.cart_box.setter('height'))
        scroll.add_widget(self.cart_box)
        root.add_widget(scroll)

        footer = PremiumCard(orientation='vertical', padding=[22, 18, 22, 18], spacing=12, size_hint_y=None, height=205)
        self.total_lbl = make_label("Ҷамъи чек:  0.00 TJS", font_size='21sp', bold=True, color=(1, 1, 1, 1), size_hint_y=None, height=55)
        pay_btn = GradientBannerBtn(text="Тасдиқи фурӯш (Пардохт шуд)", size_hint_y=None, height=92)
        pay_btn.bind(on_release=self.complete_checkout)
        footer.add_widget(self.total_lbl)
        footer.add_widget(pay_btn)
        root.add_widget(footer)

        self.add_widget(root)

    def on_pre_enter(self):
        touch_session()

    def open_scanner(self, instance):
        DirectCameraScanPopup(on_detected_callback=self.add_barcode_to_cart).open()

    def add_barcode_to_cart(self, code):
        touch_session()
        prod = get_product_by_barcode(code)
        if not prod:
            self.info_lbl.text = f"Штрих-коди {code} дар анбор нест! Аввал илова кунед."
            self.info_lbl.color = (0.96, 0.30, 0.30, 1)
            return

        bc, name, buy_p, sell_p, stock = prod
        current_in_cart = self.cart[bc][3] if bc in self.cart else 0
        if current_in_cart + 1 > stock:
            self.info_lbl.text = f"Дар анбор танҳо {stock} дона «{name}» мондааст!"
            self.info_lbl.color = (0.96, 0.62, 0.04, 1)
            return

        if bc in self.cart:
            self.cart[bc][3] += 1
        else:
            self.cart[bc] = [name, buy_p, sell_p, 1]

        self.info_lbl.text = f"Илова шуд: {name} ({sell_p} TJS)"
        self.info_lbl.color = (0.15, 0.85, 0.58, 1)
        self.refresh_cart_ui()

    def refresh_cart_ui(self):
        self.cart_box.clear_widgets()
        total_sum = 0.0
        for bc, (name, buy_p, sell_p, qty) in self.cart.items():
            line_sum = round(sell_p * qty, 2)
            total_sum += line_sum

            card = PremiumCard(padding=[20, 14, 20, 14], spacing=10, size_hint_y=None, height=110)
            left = BoxLayout(orientation='vertical')
            left.add_widget(make_label(name, font_size='14sp', bold=True))
            left.add_widget(make_label(f"{qty} дона  x  {sell_p} TJS", font_size='12sp', color=(0.6, 0.68, 0.8, 1)))
            right = make_label(f"{line_sum} TJS", font_size='15sp', bold=True, color=(0.15, 0.85, 0.58, 1), halign='right', size_hint_x=None, width=180)
            card.add_widget(left)
            card.add_widget(right)
            self.cart_box.add_widget(card)

        self.total_lbl.text = f"Ҷамъи чек:  {total_sum:.2f} TJS"

    def complete_checkout(self, instance):
        if not self.cart:
            self.info_lbl.text = "Чек холӣ аст!"
            self.info_lbl.color = (0.96, 0.30, 0.30, 1)
            return

        touch_session()
        for bc, (name, buy_p, sell_p, qty) in self.cart.items():
            record_sale(bc, name, qty, sell_p, buy_p)

        self.cart.clear()
        self.refresh_cart_ui()
        self.info_lbl.text = "Фурӯш бомуваффақият сабт шуд ва аз анбор кам гардид!"
        self.info_lbl.color = (0.15, 0.85, 0.58, 1)


# ==================== ЭКРАНИ ВУРУД, СЕСИЯИ 3-СОАТА ВА БАРҚАРОРКУНИИ ПАРОЛ ====================
class AuthScreen(Screen):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        scroll = ScrollView(do_scroll_x=False)
        root = BoxLayout(orientation='vertical', padding=[28, 42, 28, 30], spacing=18, size_hint_y=None)
        root.bind(minimum_height=root.setter('height'))

        title = make_label("Kasai man", font_size='28sp', bold=True, color=(0.06, 0.73, 0.51, 1), halign='center', size_hint_y=None, height=64)
        self.sub_lbl = make_label("Ба ҳисоби худ ворид шавед", font_size='14sp', color=(0.65, 0.72, 0.85, 1), halign='center', size_hint_y=None, height=72)
        root.add_widget(title)
        root.add_widget(self.sub_lbl)

        self.card = PremiumCard(orientation='vertical', padding=[24, 24, 24, 24], spacing=14, size_hint_y=None, height=620)
        self.name_box = BoxLayout(orientation='vertical', spacing=6, size_hint_y=None, height=135)
        self.name_box.add_widget(make_label("Номи шумо:", font_size='13sp', color=(0.75, 0.82, 0.92, 1), size_hint_y=None, height=30))
        self.name_input = ModernInput(hint="Масалан: Мағозаи Орзу")
        self.name_box.add_widget(self.name_input)

        self.login_input = ModernInput(hint="Логин ё телефон")
        self.pass_input = ModernInput(hint="Парол / PIN", password=True)

        self.secret_box = BoxLayout(orientation='vertical', spacing=6, size_hint_y=None, height=135)
        self.secret_box.add_widget(make_label("Калимаи махфӣ (барои барқароркунии парол):", font_size='12sp', color=(0.75, 0.82, 0.92, 1), size_hint_y=None, height=30))
        self.secret_input = ModernInput(hint="Масалан: номи деҳа ё рақам")
        self.secret_box.add_widget(self.secret_input)

        self.card.add_widget(self.name_box)
        self.card.add_widget(make_label("Логин:", font_size='13sp', color=(0.75, 0.82, 0.92, 1), size_hint_y=None, height=30))
        self.card.add_widget(self.login_input)
        self.card.add_widget(make_label("Парол:", font_size='13sp', color=(0.75, 0.82, 0.92, 1), size_hint_y=None, height=30))
        self.card.add_widget(self.pass_input)
        self.card.add_widget(self.secret_box)
        root.add_widget(self.card)

        self.error_lbl = make_label("", font_size='13sp', color=(0.96, 0.30, 0.30, 1), halign='center', size_hint_y=None, height=44)
        root.add_widget(self.error_lbl)

        self.submit_btn = GradientBannerBtn(text="Ворид шудан", size_hint_y=None, height=96)
        self.submit_btn.bind(on_release=self.handle_auth)
        root.add_widget(self.submit_btn)

        self.forgot_btn = GradientBannerBtn(
            text="Паролро фаромӯш кардам?",
            bg_rgb=(0.16, 0.24, 0.38),
            font_size='13sp',
            size_hint_y=None,
            height=78
        )
        self.forgot_btn.bind(on_release=self.open_reset_password_popup)
        root.add_widget(self.forgot_btn)

        root.add_widget(make_label(
            f"Таҳиягар: {AUTHOR_NAME}  •  Kasai man PRO",
            font_size='12sp',
            color=(0.55, 0.63, 0.75, 1),
            halign='center',
            size_hint_y=None,
            height=44
        ))

        scroll.add_widget(root)
        self.add_widget(scroll)

    def on_pre_enter(self):
        prof = load_user_profile()
        is_reg = bool(prof and prof.get("login") and prof.get("password"))
        self.name_box.height = 0 if is_reg else 135
        self.name_box.opacity = 0 if is_reg else 1
        self.secret_box.height = 0 if is_reg else 135
        self.secret_box.opacity = 0 if is_reg else 1
        self.card.height = 360 if is_reg else 620
        self.forgot_btn.opacity = 1 if is_reg else 0
        self.forgot_btn.disabled = not is_reg

        if is_reg:
            self.sub_lbl.text = f"Хуш омадед, {prof.get('name', '')}!"
            self.submit_btn.text = "Ворид шудан ба касса"
        else:
            self.sub_lbl.text = "Ҳисоби нави соҳибкорро созед"
            self.submit_btn.text = "Сабти ном ва оғози кор"

    def handle_auth(self, instance):
        login_val = self.login_input.text.strip()
        pass_val = self.pass_input.text.strip()

        if not login_val or not pass_val:
            self.error_lbl.text = "Лутфан логин ва паролро пур кунед!"
            return

        prof = load_user_profile()
        is_reg = bool(prof and prof.get("login") and prof.get("password"))

        if not is_reg:
            full_name = self.name_input.text.strip() or login_val
            secret_word = self.secret_input.text.strip().lower()
            user_info = {
                "name": full_name,
                "login": login_val,
                "password": pass_val,
                "secret": secret_word,
                "last_active_ts": datetime.now().timestamp(),
            }
            save_user_profile(user_info)
            self.proceed_after_login(full_name)
        else:
            if login_val == prof.get("login") and pass_val == prof.get("password"):
                prof["last_active_ts"] = datetime.now().timestamp()
                save_user_profile(prof)
                self.proceed_after_login(prof.get("name", login_val))
            else:
                self.error_lbl.text = "Логин ё парол нодуруст аст!"

    def proceed_after_login(self, username):
        dash = self.manager.get_screen("dashboard")
        dash.set_username(username)
        st = get_license_status()
        if st["active"]:
            self.manager.current = "dashboard"
        else:
            self.manager.current = "license_lock"

    def open_reset_password_popup(self, instance):
        prof = load_user_profile() or {}
        if not prof.get("secret"):
            self.error_lbl.text = "Калимаи махфӣ сабт нашудааст!"
            return

        scroll = ScrollView(do_scroll_x=False)
        box = BoxLayout(orientation='vertical', padding=20, spacing=12, size_hint_y=None)
        box.bind(minimum_height=box.setter('height'))

        box.add_widget(make_label("Калимаи махфӣ ва пароли навро ворид кунед:", font_size='13sp', size_hint_y=None, height=48))
        in_sec = ModernInput(hint="Калимаи махфии шумо")
        in_new_p = ModernInput(hint="Пароли нав", password=True)
        msg_l = make_label("", font_size='12sp', color=(0.96, 0.30, 0.30, 1), size_hint_y=None, height=36)

        btns = BoxLayout(size_hint_y=None, height=84, spacing=10)
        cancel_b = GradientBannerBtn(text="Бекор", bg_rgb=(0.30, 0.20, 0.24), font_size='14sp')
        save_b = GradientBannerBtn(text="Ивази парол", font_size='14sp')
        btns.add_widget(cancel_b)
        btns.add_widget(save_b)

        box.add_widget(in_sec)
        box.add_widget(in_new_p)
        box.add_widget(msg_l)
        box.add_widget(btns)
        scroll.add_widget(box)

        popup = Popup(
            title="Барқарорсозии парол",
            title_size='15sp',
            content=scroll,
            size_hint=(0.92, 0.62),
            pos_hint={'top': 0.96},
            background_color=(0.04, 0.06, 0.11, 0.98)
        )

        def do_reset(inst):
            if in_sec.text.strip().lower() != prof.get("secret", "").strip().lower():
                msg_l.text = "Калимаи махфӣ нодуруст аст!"
                return
            if not in_new_p.text.strip():
                msg_l.text = "Пароли навро ворид кунед!"
                return
            prof["password"] = in_new_p.text.strip()
            prof["last_active_ts"] = datetime.now().timestamp()
            save_user_profile(prof)
            popup.dismiss()
            self.error_lbl.text = "Парол навсозӣ шуд! Акнун ворид шавед."
            self.error_lbl.color = (0.15, 0.85, 0.58, 1)

        cancel_b.bind(on_release=popup.dismiss)
        save_b.bind(on_release=do_reset)
        popup.open()


# ==================== ЭКРАНИ АСОСӢ (DASHBOARD) ====================
class DashboardScreen(Screen):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        scroll = ScrollView(do_scroll_x=False)
        content = BoxLayout(orientation='vertical', padding=[26, 28, 26, 26], spacing=22, size_hint_y=None)
        content.bind(minimum_height=content.setter('height'))

        header = BoxLayout(size_hint_y=None, height=110, spacing=12)
        logo_box = BoxLayout(orientation='vertical', spacing=2)
        app_name = make_label("Kasai man", font_size='21sp', bold=True, color=(1, 1, 1, 1), halign='left', size_hint_y=None, height=52)
        self.user_lbl = make_label("Соҳибкор", font_size='13sp', bold=True, color=(0.15, 0.85, 0.58, 1), halign='left', size_hint_y=None, height=40)
        logo_box.add_widget(app_name)
        logo_box.add_widget(self.user_lbl)

        self.bell_btn = BellButton(pos_hint={'center_y': 0.5})
        self.bell_btn.bind(on_release=self.show_notifications)

        pro_badge = Button(
            text="PRO",
            font_size='12sp',
            bold=True,
            color=(0.20, 0.90, 0.65, 1),
            background_normal='',
            background_color=(0.06, 0.25, 0.20, 1),
            size_hint=(None, None),
            size=(120, 62),
            pos_hint={'center_y': 0.5}
        )
        pro_badge.bind(on_release=lambda inst: setattr(self.manager, 'current', 'author_about'))

        header.add_widget(logo_box)
        header.add_widget(self.bell_btn)
        header.add_widget(pro_badge)
        content.add_widget(header)

        finance_card = PremiumCard(
            orientation='vertical',
            bg=(0.09, 0.13, 0.22, 1),
            border=(0.22, 0.32, 0.50, 0.9),
            padding=[26, 24, 26, 22],
            spacing=14,
            size_hint_y=None,
            height=330
        )

        top_row = BoxLayout(size_hint_y=None, height=46)
        lbl_today = make_label("САВДОИ УМУМӢ", font_size='12sp', bold=True, color=(0.58, 0.66, 0.78, 1), halign='left')
        self.growth_pill = PremiumCard(
            bg=(0.06, 0.28, 0.20, 1),
            border=(0.06, 0.73, 0.51, 0.6),
            radius=12,
            size_hint=(None, None),
            size=(185, 42)
        )
        self.limit_pill_lbl = Label(text="7 рӯз", font_size='11sp', bold=True, color=(0.20, 0.92, 0.65, 1))
        self.growth_pill.add_widget(self.limit_pill_lbl)
        top_row.add_widget(lbl_today)
        top_row.add_widget(self.growth_pill)

        self.lbl_amount = make_label("0.00 TJS", font_size='26sp', bold=True, color=(1, 1, 1, 1), halign='left', size_hint_y=None, height=85)

        divider = Widget(size_hint_y=None, height=2)
        with divider.canvas:
            Color(0.20, 0.27, 0.40, 0.7)
            div_rect = Rectangle(pos=divider.pos, size=divider.size)
        divider.bind(pos=lambda i, v: setattr(div_rect, 'pos', v), size=lambda i, v: setattr(div_rect, 'size', v))

        bottom_stats = BoxLayout(size_hint_y=None, height=65, spacing=10)
        self.profit_lbl = make_label("Фоидаи соф: +0.00 TJS", font_size='14sp', bold=True, color=(0.15, 0.85, 0.58, 1), halign='left')
        self.checks_lbl = make_label("0 чек", font_size='13sp', color=(0.60, 0.68, 0.80, 1), halign='right', size_hint_x=None, width=130)
        bottom_stats.add_widget(self.profit_lbl)
        bottom_stats.add_widget(self.checks_lbl)

        finance_card.add_widget(top_row)
        finance_card.add_widget(self.lbl_amount)
        finance_card.add_widget(divider)
        finance_card.add_widget(bottom_stats)
        content.add_widget(finance_card)

        add_product_btn = GradientBannerBtn(text="+  Иловаи мол бо штрих-код", size_hint_y=None, height=100)
        add_product_btn.bind(on_release=lambda x: setattr(self.manager, 'current', 'add_product'))
        content.add_widget(add_product_btn)

        grid = GridLayout(cols=2, spacing=18, size_hint_y=None, height=480)

        tile_sell = ActionTile("Фурӯш (Касса)", "Бо штрих-код", "cart", (0.06, 0.73, 0.51, 1))
        tile_sell.bind(on_release=lambda x: setattr(self.manager, 'current', 'sales'))

        self.tile_stock = ActionTile("Анбор", "0 намуд мол", "box", (0.96, 0.62, 0.04, 1))
        self.tile_stock.bind(on_release=lambda x: setattr(self.manager, 'current', 'inventory'))

        self.tile_debt = ActionTile("Дафтари қарзҳо", "0.00 TJS қарз", "debt", (0.94, 0.27, 0.27, 1))
        self.tile_debt.bind(on_release=lambda x: setattr(self.manager, 'current', 'debts'))

        tile_rep = ActionTile("Ҳисобот", "Фоида ва омор", "chart", (0.22, 0.74, 0.97, 1))
        tile_rep.bind(on_release=lambda x: setattr(self.manager, 'current', 'reports'))

        grid.add_widget(tile_sell)
        grid.add_widget(self.tile_stock)
        grid.add_widget(self.tile_debt)
        grid.add_widget(tile_rep)
        content.add_widget(grid)

        sec_title = make_label("Фурӯшҳои охирин", font_size='15sp', bold=True, color=(0.9, 0.94, 1, 1), halign='left', size_hint_y=None, height=48)
        content.add_widget(sec_title)

        self.recent_box = BoxLayout(orientation='vertical', spacing=12, size_hint_y=None)
        self.recent_box.bind(minimum_height=self.recent_box.setter('height'))
        content.add_widget(self.recent_box)

        scroll.add_widget(content)
        self.add_widget(scroll)

    def on_pre_enter(self):
        st = get_license_status()
        if not st["active"]:
            self.manager.current = "license_lock"
            return
        touch_session()
        prof = load_user_profile()
        if prof and prof.get("name"):
            self.set_username(prof["name"])
        self.limit_pill_lbl.text = f"Лимит: {st['days_left']} рӯз"
        self.refresh_stats()

    def refresh_stats(self):
        total_s, total_p, checks, prod_cnt, total_debt, recent = get_dashboard_stats()
        self.lbl_amount.text = f"{total_s:.2f} TJS"
        self.profit_lbl.text = f"Фоидаи соф: +{total_p:.2f} TJS"
        self.checks_lbl.text = f"{checks} чек"
        self.tile_stock.lbl_sub.text = f"{prod_cnt} намуд мол"
        self.tile_debt.lbl_sub.text = f"{total_debt:.2f} TJS қарз"

        self.recent_box.clear_widgets()
        if not recent:
            self.recent_box.add_widget(make_label("Ҳоло фурӯше сабт нашудааст", font_size='13sp', color=(0.55, 0.63, 0.75, 1), size_hint_y=None, height=60))
        else:
            for name, dt_str, qty, total in recent:
                row_card = PremiumCard(padding=[22, 16, 22, 16], spacing=10, size_hint_y=None, height=120)
                left_info = BoxLayout(orientation='vertical', spacing=4)
                left_info.add_widget(make_label(name, font_size='14sp', bold=True))
                left_info.add_widget(make_label(f"{dt_str}  •  {qty} дона", font_size='11sp', color=(0.55, 0.63, 0.75, 1)))
                p_lbl = make_label(f"+{total:.2f} TJS", font_size='14sp', bold=True, color=(0.15, 0.85, 0.58, 1), halign='right', size_hint_x=None, width=195)
                row_card.add_widget(left_info)
                row_card.add_widget(p_lbl)
                self.recent_box.add_widget(row_card)

    def set_username(self, username):
        self.user_lbl.text = f"Соҳибкор: {username}"

    def show_notifications(self, instance):
        self.bell_btn.has_unread = False
        self.bell_btn.redraw()
        st = get_license_status()

        box = BoxLayout(orientation='vertical', padding=24, spacing=16)
        n_card = PremiumCard(orientation='vertical', padding=[18, 14, 18, 14], spacing=6, size_hint_y=None, height=160)
        n_card.add_widget(make_label("Ҳолати лимити обуна", font_size='14sp', bold=True, color=(0.06, 0.73, 0.51, 1), size_hint_y=None, height=40))
        n_card.add_widget(make_label(f"Дар лимит {st['days_left']} рӯз боқӣ монд ({st['plan_name']}).", font_size='12sp', color=(0.82, 0.87, 0.95, 1), size_hint_y=None, height=80))
        box.add_widget(n_card)

        close_btn = GradientBannerBtn(text="Фаҳмо, пӯшидан", size_hint_y=None, height=85)
        box.add_widget(close_btn)

        popup = Popup(
            title="Огоҳиномаҳо",
            title_size='16sp',
            content=box,
            size_hint=(0.92, 0.56),
            background_color=(0.04, 0.06, 0.11, 0.98)
        )
        close_btn.bind(on_release=popup.dismiss)
        popup.open()


class KasaiManProApp(App):
    def build(self):
        init_db()
        init_or_get_license()
        sm = ScreenManager(transition=FadeTransition())
        sm.add_widget(AuthScreen(name="auth"))
        sm.add_widget(DashboardScreen(name="dashboard"))
        sm.add_widget(AddProductScreen(name="add_product"))
        sm.add_widget(SalesScreen(name="sales"))
        sm.add_widget(InventoryScreen(name="inventory"))
        sm.add_widget(DebtScreen(name="debts"))
        sm.add_widget(ReportsScreen(name="reports"))
        sm.add_widget(AuthorAboutScreen(name="author_about"))
        sm.add_widget(LicenseLockScreen(name="license_lock"))
        sm.add_widget(AdminPanelScreen(name="admin_panel"))

        if is_session_valid():
            st = get_license_status()
            sm.current = "dashboard" if st["active"] else "license_lock"
        else:
            sm.current = "auth"
        return sm


KasaiManProApp().run()
