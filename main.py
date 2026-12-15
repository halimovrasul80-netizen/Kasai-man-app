import json
import os
from datetime import datetime, timedelta
from kivy.app import App
from kivy.uix.boxlayout import BoxLayout
from kivy.uix.label import Label
from kivy.uix.textinput import TextInput
from kivy.uix.button import Button

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_FILE = os.path.join(BASE_DIR, "kasaiman_data.json")


def load_data():
    base = {
        "expiry_date": (datetime.now() + timedelta(days=30)).strftime("%Y-%m-%d"),
        "used": 0,
        "max_used": 500,
        "sales_total": 0.0,
        "inventory": {},
        "debts": [],
    }
    if os.path.exists(DATA_FILE):
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            loaded = json.load(f)
        base.update(loaded)
        if not isinstance(base.get("inventory"), dict):
            base["inventory"] = {}
        if not isinstance(base.get("debts"), list):
            base["debts"] = []
    save_data(base)
    return base


def save_data(data):
    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


class KasaiManApp(App):
    def build(self):
        self.title = "Касаи ман"
        self.data = load_data()

        box = BoxLayout(orientation="vertical", padding=14, spacing=8)
        self.info_lbl = Label(text="", halign="center")

        self.amt_in = TextInput(
            hint_text="Маблағи фурӯш (масалан 120)",
            multiline=False,
            size_hint_y=None,
            height=42,
        )
        btn_sale = Button(
            text="Сабти фурӯш",
            size_hint_y=None,
            height=44,
            background_color=(0.15, 0.65, 0.35, 1),
        )

        self.inv_name_in = TextInput(
            hint_text="Номи мол дар анбор",
            multiline=False,
            size_hint_y=None,
            height=42,
        )
        self.inv_qty_in = TextInput(
            hint_text="Миқдор (масалан 10)",
            multiline=False,
            size_hint_y=None,
            height=42,
        )
        btn_inv = Button(
            text="Илова ба анбор",
            size_hint_y=None,
            height=44,
            background_color=(0.2, 0.45, 0.85, 1),
        )

        self.debt_person_in = TextInput(
            hint_text="Номи қарздор / эзоҳ",
            multiline=False,
            size_hint_y=None,
            height=42,
        )
        self.debt_amt_in = TextInput(
            hint_text="Маблағи қарз",
            multiline=False,
            size_hint_y=None,
            height=42,
        )
        btn_debt = Button(
            text="Сабти қарз",
            size_hint_y=None,
            height=44,
            background_color=(0.8, 0.45, 0.1, 1),
        )

        btn_sale.bind(on_release=self.add_sale)
        btn_inv.bind(on_release=self.add_inventory)
        btn_debt.bind(on_release=self.add_debt)

        for w in [
            self.info_lbl,
            self.amt_in,
            btn_sale,
            self.inv_name_in,
            self.inv_qty_in,
            btn_inv,
            self.debt_person_in,
            self.debt_amt_in,
            btn_debt,
        ]:
            box.add_widget(w)

        self.refresh_info()
        return box

    def refresh_info(self):
        exp_dt = datetime.strptime(self.data["expiry_date"], "%Y-%m-%d").date()
        days_left = max(0, (exp_dt - datetime.now().date()).days)
        inv_count = len(self.data["inventory"])
        debt_total = sum(float(x.get("amount", 0)) for x in self.data["debts"])
        self.info_lbl.text = (
            f"КАСАИ МАН (Бе ID)\n"
            f"Фурӯш: {self.data['sales_total']:.2f} | Анбор: {inv_count} навъ | Қарз: {debt_total:.2f}\n"
            f"Мӯҳлат: {days_left} рӯз (то {self.data['expiry_date']}) | Сабт: {self.data['used']}/{self.data['max_used']}"
        )

    def add_sale(self, _):
        try:
            val = float(self.amt_in.text.strip())
        except ValueError:
            self.info_lbl.text = "Маблағи фурӯшро бо рақам нависед."
            return
        self.data["sales_total"] += val
        self.data["used"] += 1
        self.amt_in.text = ""
        save_data(self.data)
        self.refresh_info()

    def add_inventory(self, _):
        name = self.inv_name_in.text.strip()
        if not name:
            self.info_lbl.text = "Номи молро нависед."
            return
        try:
            qty = float(self.inv_qty_in.text.strip())
        except ValueError:
            self.info_lbl.text = "Миқдорро бо рақам нависед."
            return
        self.data["inventory"][name] = self.data["inventory"].get(name, 0.0) + qty
        self.data["used"] += 1
        self.inv_name_in.text = ""
        self.inv_qty_in.text = ""
        save_data(self.data)
        self.refresh_info()

    def add_debt(self, _):
        person = self.debt_person_in.text.strip()
        if not person:
            self.info_lbl.text = "Номи қарздорро нависед."
            return
        try:
            amt = float(self.debt_amt_in.text.strip())
        except ValueError:
            self.info_lbl.text = "Маблағи қарзро бо рақам нависед."
            return
        self.data["debts"].append({"person": person, "amount": amt})
        self.data["used"] += 1
        self.debt_person_in.text = ""
        self.debt_amt_in.text = ""
        save_data(self.data)
        self.refresh_info()


if __name__ == "__main__":
    KasaiManApp().run()
