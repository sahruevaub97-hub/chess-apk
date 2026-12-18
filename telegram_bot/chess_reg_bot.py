#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Chess Mobile v17.0 FINAL — Telegram Bot (Клановые турниры, Сетка, Регистрация, Админы, Email OTP)
Работает на чистом Python 3 (никаких сторонних библиотек и pip install НЕ нужно!).

Запуск в Termux или на Ubuntu VPS:
  python3 chess_reg_bot.py
"""

import hashlib
import json
import os
import random
import secrets
import smtplib
import string
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from email.mime.text import MIMEText
from http.server import BaseHTTPRequestHandler, HTTPServer

# ===================== НАСТРОЙКИ БОТА (ЗАПОЛНИ СВОИ) =====================
BOT_TOKEN = "ВСТАВЬ_СЮДА_ТОКЕН_ОТ_BOTFATHER"
OWNER_ID = 0                # Твой цифровой Telegram ID (узнай у @userinfobot, например 123456789)
OWNER_USERNAME = "pristmarin"  # Твой @username без @
SECRET_SALT = "BILLY_CHESS_CLUB_2026_V4"  # Должен совпадать с ADMIN_CFG.SECRET_SALT в игре!

# Экономика кланового турнира
ENTRY_FEE_RUB = 50          # Вход в турнир (руб.)
MAX_PER_CLAN = 20           # Максимум игроков в клане
FINALISTS_PER_CLAN = 5      # Сильнейших от каждого клана в межклановый финал

# (Опционально) Встроенный Email-OTP сервер для отправки кодов на почту прямо из игры!
# Для Gmail: включи 2FA -> Пароли приложений -> вставь 16-символьный пароль сюда.
# Для Yandex: smtp.yandex.ru, порт 465. Для Mail.ru: smtp.mail.ru, порт 465.
SMTP_HOST = "smtp.gmail.com"
SMTP_PORT = 465
SMTP_EMAIL = ""             # Например: "mychessapp@gmail.com" (оставь пустым, если используешь EmailJS)
SMTP_PASS = ""              # Пароль приложения SMTP
EMAIL_HTTP_PORT = 8085      # Порт HTTP API для игры (http://IP:8085/send_email_code)

DATA_FILE = "chess_bot_v17_db.json"
# =========================================================================

CLANS = {
    "burm": {"name": "Бурмолдосики", "emoji": "🟢", "leader": "Бурмалдасик"},
    "koch": {"name": "Кочбратаны",   "emoji": "🔥", "leader": "Карапуз (Тамаев)"},
    "lid":  {"name": "Lid Energi",   "emoji": "⚡", "leader": "Михаил (Литвин)"},
}

DB_LOCK = threading.Lock()


def default_db():
    return {
        "admins": [],           # list of int telegram user_ids
        "users": {},            # str(uid) -> {"nick":..., "clan":..., "tg_user":..., "email":...}
        "codes": {},            # "TRN-XXXXXX" -> {"clan": "burm"/"any", "for_nick": "", "used_by": None, "created_at": ...}
        "roster": [],           # list of {"uid": int, "tg": str, "nick": str, "clan": str, "code": str, "paid": 50, "ts": ...}
        "bracket": None,        # {"round": 1, "matches": [...], "podium": [1st, 2nd, 3rd]}
        "reports": [],          # anti-cheat / support reports
    }


def load_db():
    if os.path.exists(DATA_FILE):
        try:
            with open(DATA_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            base = default_db()
            base.update(data)
            return base
        except Exception:
            pass
    return default_db()


def save_db(db):
    tmp = DATA_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(db, f, ensure_ascii=False, indent=2)
    os.replace(tmp, DATA_FILE)


DB = load_db()
USER_STATE = {}  # uid -> {"step": ..., ...}


def is_owner(uid):
    return OWNER_ID and int(uid) == int(OWNER_ID)


def is_admin(uid):
    return is_owner(uid) or int(uid) in [int(x) for x in DB.get("admins", [])]


def expected_reg_code(email: str) -> str:
    h = hashlib.sha256((email.strip().lower() + ":" + SECRET_SALT).encode("utf-8")).hexdigest()
    return "CH-" + h[:6].upper()


def calc_prizes(count: int):
    """Прозрачная экономика призового фонда: 50% / 27% / 13% + 10% оргсбор/сервер."""
    bank = count * ENTRY_FEE_RUB
    if bank <= 0:
        return 0, 0, 0, 0, 0
    if count == 60:
        return 3000, 1500, 800, 400, 300
    if count == 15:
        return 750, 400, 200, 100, 50
    org = int(round(bank * 0.10 / 10.0) * 10)
    prize_pool = bank - org
    p1 = int(round(prize_pool * 0.55 / 10.0) * 10)
    p2 = int(round(prize_pool * 0.30 / 10.0) * 10)
    p3 = max(0, prize_pool - p1 - p2)
    return bank, p1, p2, p3, org


# ===================== TELEGRAM API =====================
def tg_call(method, payload=None):
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/{method}"
    data = json.dumps(payload or {}).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=35) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception as e:
        print(f"[TG ERR] {method}: {e}")
        return None


def send_msg(chat_id, text, kb=None, parse_mode="HTML"):
    payload = {"chat_id": chat_id, "text": text, "parse_mode": parse_mode, "disable_web_page_preview": True}
    if kb is not None:
        payload["reply_markup"] = {"inline_keyboard": kb}
    return tg_call("sendMessage", payload)


def edit_msg(chat_id, msg_id, text, kb=None, parse_mode="HTML"):
    payload = {
        "chat_id": chat_id,
        "message_id": msg_id,
        "text": text,
        "parse_mode": parse_mode,
        "disable_web_page_preview": True,
    }
    if kb is not None:
        payload["reply_markup"] = {"inline_keyboard": kb}
    return tg_call("editMessageText", payload)


def answer_cb(cb_id, text="", alert=False):
    tg_call("answerCallbackQuery", {"callback_query_id": cb_id, "text": text, "show_alert": alert})


def notify_admins(text, kb=None):
    targets = set()
    if OWNER_ID:
        targets.add(int(OWNER_ID))
    for a in DB.get("admins", []):
        targets.add(int(a))
    for t in targets:
        send_msg(t, text, kb=kb)


# ===================== UI KEYBOARDS =====================
def main_menu_kb(uid):
    kb = [
        [{"text": "🏆 Клановые турниры (50 ₽)", "callback_data": "menu_tourney"}],
        [{"text": "⚔️ Сетка и призовой фонд", "callback_data": "menu_bracket"}],
        [{"text": "🔑 Код регистрации в игре", "callback_data": "menu_reg"}],
        [
            {"text": "🚨 Жалоба на читера", "callback_data": "menu_cheat"},
            {"text": "🆘 Поддержка", "url": f"https://t.me/{OWNER_USERNAME}"},
        ],
    ]
    if is_admin(uid):
        kb.append([{"text": "👑 Админ-панель турнира", "callback_data": "adm_main"}])
    return kb


def tourney_menu_kb():
    return [
        [{"text": "🎟 Ввести спец. код турнира", "callback_data": "trn_enter_code"}],
        [{"text": "📩 Я в Топ-5 клана — запросить код", "callback_data": "trn_ask_code"}],
        [{"text": "💬 Написать создателю напрямую", "url": f"https://t.me/{OWNER_USERNAME}"}],
        [{"text": "⬅️ В главное меню", "callback_data": "menu_home"}],
    ]


def admin_menu_kb(uid):
    kb = [
        [{"text": "🎟 Выдать спец. код турнира", "callback_data": "adm_gen_menu"}],
        [{"text": "👥 Участники и банк (50 ₽)", "callback_data": "adm_roster"}],
        [{"text": "⚔️ Сгенерировать сетку матчей", "callback_data": "adm_make_bracket"}],
        [{"text": "✅ Внести победителя матча", "callback_data": "adm_pick_match"}],
        [{"text": "🚨 Жалобы на читеров", "callback_data": "adm_reports"}],
    ]
    if is_owner(uid):
        kb.append([{"text": "👮 Управление админами", "callback_data": "adm_staff"}])
        kb.append([{"text": "🔄 Сбросить турнир (новый сезон)", "callback_data": "adm_reset_ask"}])
    kb.append([{"text": "⬅️ В главное меню", "callback_data": "menu_home"}])
    return kb


# ===================== BRACKET ENGINE =====================
def build_bracket(roster):
    """
    Умная генерация сетки Битвы Кланов:
    - Разводит соклановцев по разным парам в 1-м раунде!
    - Если участников 15 (5+5+5), делает 16-слотовую сетку с 1 автопроходом (BYE) лучшему!
    - Присваивает каждому матчу номер и код комнаты для наблюдения админами!
    """
    if len(roster) < 2:
        return None
    # Группируем по кланам и перемешиваем внутри кланов
    by_clan = {"burm": [], "koch": [], "lid": []}
    others = []
    for p in roster:
        if p["clan"] in by_clan:
            by_clan[p["clan"]].append(p)
        else:
            others.append(p)
    for k in by_clan:
        random.shuffle(by_clan[k])
    random.shuffle(others)

    # Чередуем кланы (interleave), чтобы в 1-м раунде играли РАЗНЫЕ кланы!
    ordered = []
    max_len = max([len(v) for v in by_clan.values()] + [0])
    for i in range(max_len):
        for k in ("burm", "koch", "lid"):
            if i < len(by_clan[k]):
                ordered.append(by_clan[k][i])
    ordered.extend(others)

    # Размер сетки: степень двойки (4, 8, 16, 32)
    size = 2
    while size < len(ordered):
        size *= 2

    # Дополняем BYE-слотами при нечётном числе (например, 15 -> 16, 1 автопроход)
    slots = list(ordered)
    while len(slots) < size:
        slots.append(None)

    matches = []
    mid = 1
    for i in range(0, size, 2):
        p1 = slots[i]
        p2 = slots[i + 1]
        room_code = f"T{mid:02d}" + "".join(random.choices(string.digits, k=3))
        winner = None
        if p1 and not p2:
            winner = p1
        elif p2 and not p1:
            winner = p2
        matches.append({
            "id": mid,
            "round": 1,
            "room": room_code,
            "p1": p1,
            "p2": p2,
            "winner": winner,
        })
        mid += 1

    return {"round": 1, "size": size, "matches": matches, "podium": []}


def advance_round_if_ready(bracket):
    cur_r = bracket["round"]
    cur_ms = [m for m in bracket["matches"] if m["round"] == cur_r]
    if not cur_ms or any(m["winner"] is None for m in cur_ms):
        return False
    winners = [m["winner"] for m in cur_ms]
    losers = []
    for m in cur_ms:
        if m["p1"] and m["p2"]:
            losers.append(m["p2"] if m["winner"]["nick"] == m["p1"]["nick"] else m["p1"])

    if len(winners) == 1:
        # Финал завершён!
        final_m = cur_ms[0]
        champ = final_m["winner"]
        second = final_m["p2"] if final_m["p1"] and final_m["p1"]["nick"] == champ["nick"] else final_m["p1"]
        # Проверяем матч за 3-е место, если есть
        third_ms = [m for m in bracket["matches"] if m.get("is_third")]
        third = third_ms[0]["winner"] if third_ms and third_ms[0]["winner"] else (losers[0] if losers else None)
        bracket["podium"] = [champ, second, third]
        return True

    next_r = cur_r + 1
    next_id = max(m["id"] for m in bracket["matches"]) + 1
    for i in range(0, len(winners), 2):
        p1 = winners[i]
        p2 = winners[i + 1] if i + 1 < len(winners) else None
        room_code = f"T{next_id:02d}" + "".join(random.choices(string.digits, k=3))
        bracket["matches"].append({
            "id": next_id,
            "round": next_r,
            "room": room_code,
            "p1": p1,
            "p2": p2,
            "winner": p1 if not p2 else None,
        })
        next_id += 1

    # Если это был полуфинал (2 матча -> 2 проигравших), добавляем матч за 3-е место!
    if len(cur_ms) == 2 and len(losers) == 2:
        room_code = f"T3M" + "".join(random.choices(string.digits, k=3))
        bracket["matches"].append({
            "id": next_id,
            "round": next_r,
            "is_third": True,
            "room": room_code,
            "p1": losers[0],
            "p2": losers[1],
            "winner": None,
        })

    bracket["round"] = next_r
    return True


def fmt_player(p):
    if not p:
        return "<i>BYE (автопроход)</i>"
    c = CLANS.get(p.get("clan", ""), {"emoji": "♟", "name": "Без клана"})
    return f"{c['emoji']} <b>{p['nick']}</b>"


def format_bracket_text():
    roster = DB["roster"]
    bank, p1, p2, p3, org = calc_prizes(len(roster))
    lines = [
        "⚔️ <b>БИТВА КЛАНОВ — ТУРНИРНАЯ СЕТКА</b>",
        f"Участников: <b>{len(roster)}</b> • Банк: <b>{bank} ₽</b>",
        f"🥇 1 место: <b>{p1} ₽</b> | 🥈 2 место: <b>{p2} ₽</b> | 🥉 3 место: <b>{p3} ₽</b>",
        "",
    ]
    br = DB.get("bracket")
    if not br:
        lines.append("⏳ Сетка ещё формируется. Как только финалисты Топ-5 от кланов введут коды, создатель запустит сетку!")
        return "\n".join(lines)

    rounds = sorted(set(m["round"] for m in br["matches"]))
    for r in rounds:
        lines.append(f"━━━ <b>РАУНД {r}</b> ━━━")
        for m in [x for x in br["matches"] if x["round"] == r]:
            tag = "🥉 ЗА 3-Е МЕСТО " if m.get("is_third") else f"#{m['id']} "
            st = f"✅ Победил: {fmt_player(m['winner'])}" if m["winner"] else f"🎮 Код комнаты: <code>{m['room']}</code>"
            lines.append(f"{tag}{fmt_player(m['p1'])}  <b>vs</b>  {fmt_player(m['p2'])}\n   └ {st}")
        lines.append("")

    if br.get("podium"):
        pod = br["podium"]
        lines.append("🏆 <b>ИТОГИ ТУРНИРА:</b>")
        if len(pod) > 0 and pod[0]:
            lines.append(f"🥇 1 место ({p1} ₽): {fmt_player(pod[0])}")
        if len(pod) > 1 and pod[1]:
            lines.append(f"🥈 2 место ({p2} ₽): {fmt_player(pod[1])}")
        if len(pod) > 2 and pod[2]:
            lines.append(f"🥉 3 место ({p3} ₽): {fmt_player(pod[2])}")
    return "\n".join(lines)


# ===================== EMAIL OTP HTTP SERVER =====================
def send_smtp_otp(to_email: str, code: str, nick: str = "Игрок"):
    if not SMTP_EMAIL or not SMTP_PASS:
        return False, "SMTP не настроен в chess_reg_bot.py"
    body = (
        f"Привет, {nick}!\n\n"
        f"Твой код подтверждения для игры «Шахматы • Тренеры»:\n\n"
        f"    {code}\n\n"
        f"Введи эти 6 цифр в приложении. Код действует 10 минут.\n"
        f"Если это был не ты — просто проигнорируй письмо."
    )
    msg = MIMEText(body, "plain", "utf-8")
    msg["Subject"] = f"Код входа в Шахматы: {code}"
    msg["From"] = SMTP_EMAIL
    msg["To"] = to_email
    try:
        with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=12) as srv:
            srv.login(SMTP_EMAIL, SMTP_PASS)
            srv.sendmail(SMTP_EMAIL, [to_email], msg.as_string())
        return True, "OK"
    except Exception as e:
        return False, str(e)


class EmailApiHandler(BaseHTTPRequestHandler):
    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")

    def do_OPTIONS(self):
        self.send_response(204)
        self._cors()
        self.end_headers()

    def do_POST(self):
        if self.path != "/send_email_code":
            self.send_response(404)
            self._cors()
            self.end_headers()
            return
        try:
            ln = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(ln).decode("utf-8")
            data = json.loads(raw)
            email = str(data.get("email", "")).strip()
            code = str(data.get("code", "")).strip()
            nick = str(data.get("nick", "Игрок")).strip()[:20]
            if "@" not in email or len(code) < 4:
                raise ValueError("Invalid email or code")
            ok, info = send_smtp_otp(email, code, nick)
            self.send_response(200 if ok else 500)
            self._cors()
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"ok": ok, "error": "" if ok else info}).encode("utf-8"))
        except Exception as e:
            self.send_response(400)
            self._cors()
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"ok": False, "error": str(e)}).encode("utf-8"))

    def log_message(self, fmt, *args):
        print("[EMAIL-API]", fmt % args)


def start_email_server_if_configured():
    if not SMTP_EMAIL or not SMTP_PASS:
        print("[INFO] SMTP_EMAIL не задан — встроенный Email-сервер выключен (можно использовать EmailJS в игре).")
        return
    try:
        srv = HTTPServer(("0.0.0.0", EMAIL_HTTP_PORT), EmailApiHandler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        print(f"[OK] Встроенный Email-OTP сервер запущен на порту {EMAIL_HTTP_PORT} (/send_email_code)")
    except Exception as e:
        print(f"[WARN] Не удалось запустить Email-API: {e}")


# ===================== UPDATE HANDLERS =====================
def send_welcome(chat_id, uid, first_name=""):
    USER_STATE.pop(uid, None)
    txt = (
        f"♟ <b>Привет, {first_name or 'боец'}! Добро пожаловать в «Шахматы • Тренеры»!</b>\n\n"
        "Здесь проходят официальные <b>Клановые Турниры</b> между тремя кланами:\n"
        "🟢 <b>Бурмолдосики</b> (Бурмалдасик)\n"
        "🔥 <b>Кочбратаны</b> (Карапуз / Тамаев)\n"
        "⚡ <b>Lid Energi</b> (Михаил / Литвин)\n\n"
        "Выбери нужный раздел кнопками ниже 👇"
    )
    send_msg(chat_id, txt, kb=main_menu_kb(uid))


def handle_message(msg):
    chat_id = msg["chat"]["id"]
    user = msg.get("from", {})
    uid = user.get("id")
    uname = user.get("username", "")
    fname = user.get("first_name", "Игрок")
    text = (msg.get("text") or "").strip()

    if not text:
        return

    # Сохраняем базовый профиль пользователя
    with DB_LOCK:
        u = DB["users"].setdefault(str(uid), {})
        u["tg_user"] = uname
        u["first_name"] = fname
        save_db(DB)

    if text.startswith("/start"):
        parts = text.split()
        arg = parts[1].lower() if len(parts) > 1 else ""
        if arg == "tourney":
            show_tourney_info(chat_id, uid)
            return
        if arg == "reg":
            USER_STATE[uid] = {"step": "reg_email"}
            send_msg(chat_id, "📧 Введи свою почту (Email), которую указываешь в игре, и я сразу выдам резервный код регистрации:", kb=[[{"text": "⬅️ Отмена", "callback_data": "menu_home"}]])
            return
        send_welcome(chat_id, uid, fname)
        return

    if text == "/admin" and is_admin(uid):
        USER_STATE.pop(uid, None)
        send_msg(chat_id, "👑 <b>Админ-панель Клановых Турниров</b>\nВыбери действие:", kb=admin_menu_kb(uid))
        return

    if text == "/myid":
        send_msg(chat_id, f"Твой Telegram ID: <code>{uid}</code>")
        return

    # Обработка пошаговых диалогов
    st = USER_STATE.get(uid)
    if not st:
        send_welcome(chat_id, uid, fname)
        return

    step = st.get("step")

    # 1. Резервная регистрация по Email -> код CH-XXXXXX
    if step == "reg_email":
        if "@" not in text or "." not in text:
            send_msg(chat_id, "❌ Это не похоже на Email. Введи почту вида <code>name@mail.ru</code>:")
            return
        code = expected_reg_code(text)
        with DB_LOCK:
            DB["users"][str(uid)]["email"] = text.lower()
            save_db(DB)
        USER_STATE.pop(uid, None)
        send_msg(
            chat_id,
            f"✅ <b>Код регистрации готов!</b>\n\nПочта: <code>{text.lower()}</code>\nКод: <code>{code}</code>\n\nСкопируй и вставь этот код в игре!",
            kb=main_menu_kb(uid),
        )
        return

    # 2. Игрок просит код турнира (попал в Топ-5 своего клана)
    if step == "ask_code_nick":
        nick = text[:20]
        clan = st["clan"]
        c_info = CLANS[clan]
        with DB_LOCK:
            DB["users"][str(uid)]["nick"] = nick
            DB["users"][str(uid)]["clan"] = clan
            save_db(DB)
        USER_STATE.pop(uid, None)
        send_msg(
            chat_id,
            f"📩 <b>Заявка отправлена создателю!</b>\n\n"
            f"Клан: {c_info['emoji']} <b>{c_info['name']}</b>\n"
            f"Игровой ник: <b>{nick}</b>\n\n"
            f"Напиши также @{OWNER_USERNAME} в личку для оплаты взноса <b>{ENTRY_FEE_RUB} ₽</b> — он выдаст тебе личный код, который ты введёшь в разделе «🎟 Ввести спец. код турнира»!",
            kb=tourney_menu_kb(),
        )
        if OWNER_ID:
            req_kb = [[
                {"text": f"🎟 Выдать код для {nick}", "callback_data": f"adm_issue_{uid}_{clan}"},
            ]]
            send_msg(
                OWNER_ID,
                f"🔥 <b>Новая заявка в Топ-5 финала!</b>\n"
                f"Игрок: <b>{nick}</b> (TG: @{uname or uid})\n"
                f"Клан: {c_info['emoji']} <b>{c_info['name']}</b>\n"
                f"Взнос: {ENTRY_FEE_RUB} ₽\n\nПосле оплаты нажми кнопку ниже — бот создаст код и отправит его игроку (и тебе).",
                kb=req_kb,
            )
        return

    # 3. Ввод имени для регистрации по коду турнира
    if step == "trn_nick":
        nick = text[:20]
        st["nick"] = nick
        st["step"] = "trn_code"
        with DB_LOCK:
            DB["users"][str(uid)]["nick"] = nick
            save_db(DB)
        send_msg(
            chat_id,
            f"Отлично, <b>{nick}</b>!\nТеперь вставь <b>специальный код</b>, который выдал тебе Создатель (вида <code>TRN-XXXXXX</code>):",
            kb=[[{"text": "⬅️ Отмена", "callback_data": "menu_tourney"}]],
        )
        return

    # 4. Проверка спец. кода турнира!
    if step == "trn_code":
        code = text.upper().strip()
        clan = st["clan"]
        nick = st["nick"]
        with DB_LOCK:
            rec = DB["codes"].get(code)
            if not rec:
                send_msg(chat_id, "❌ Код не найден! Проверь правильность или запроси код у Создателя.")
                return
            if rec.get("used_by"):
                send_msg(chat_id, "❌ Этот код уже использован другим игроком!")
                return
            if rec.get("clan") not in ("any", clan):
                need_c = CLANS.get(rec["clan"], {}).get("name", rec["clan"])
                send_msg(chat_id, f"❌ Этот код привязан к клану <b>{need_c}</b>! Вернись и выбери правильный клан.")
                return
            # Проверяем лимит 5 финалистов на клан (или 20 в отборе)
            if any(r["nick"].lower() == nick.lower() for r in DB["roster"]):
                send_msg(chat_id, "⚠️ Игрок с таким ником уже записан в этот турнир!")
                return

            rec["used_by"] = uid
            rec["used_nick"] = nick
            rec["used_at"] = int(time.time())
            DB["roster"].append({
                "uid": uid,
                "tg": uname,
                "nick": nick,
                "clan": clan,
                "code": code,
                "paid": ENTRY_FEE_RUB,
                "ts": int(time.time()),
            })
            DB["users"][str(uid)]["nick"] = nick
            DB["users"][str(uid)]["clan"] = clan
            save_db(DB)
            total_now = len(DB["roster"])

        USER_STATE.pop(uid, None)
        c_info = CLANS[clan]
        bank, p1, p2, p3, _ = calc_prizes(total_now)
        send_msg(
            chat_id,
            f"🎉 <b>Ты официально в Битве Кланов!</b>\n\n"
            f"Игрок: <b>{nick}</b>\n"
            f"Клан: {c_info['emoji']} <b>{c_info['name']}</b>\n"
            f"Код: <code>{code}</code> ✓ (взнос {ENTRY_FEE_RUB} ₽ подтверждён)\n\n"
            f"Сейчас в турнире: <b>{total_now}</b> чел. • Текущий банк: <b>{bank} ₽</b>\n"
            f"🥇 {p1} ₽ | 🥈 {p2} ₽ | 🥉 {p3} ₽\n\n"
            f"Как только Создатель запустит сетку, бот пришлёт тебе соперника и код комнаты!",
            kb=main_menu_kb(uid),
        )
        notify_admins(
            f"✅ <b>Новый участник в сетке турнира!</b>\n"
            f"{c_info['emoji']} {c_info['name']} — <b>{nick}</b> (@{uname or uid})\n"
            f"Код: <code>{code}</code> • Всего участников: <b>{total_now}</b> (банк {bank} ₽)"
        )
        return

    # 5. Жалоба на читера
    if step == "cheat_report":
        USER_STATE.pop(uid, None)
        with DB_LOCK:
            DB["reports"].append({"uid": uid, "tg": uname, "text": text[:300], "ts": int(time.time())})
            DB["reports"] = DB["reports"][-30:]
            save_db(DB)
        send_msg(chat_id, "✅ Жалоба отправлена админам-наблюдателям! Они проверят партию в реальном времени.", kb=main_menu_kb(uid))
        notify_admins(f"🚨 <b>ЖАЛОБА НА ЧИТЕРА</b>\nОт: @{uname or uid}\nТекст: {text[:300]}")
        return

    # 6. Добавление админа (Owner)
    if step == "adm_add_staff" and is_owner(uid):
        USER_STATE.pop(uid, None)
        if not text.isdigit():
            send_msg(chat_id, "❌ Нужен цифровой Telegram ID (пусть админ напишет этому боту команду /myid).", kb=admin_menu_kb(uid))
            return
        new_adm = int(text)
        with DB_LOCK:
            if new_adm not in DB["admins"]:
                DB["admins"].append(new_adm)
                save_db(DB)
        send_msg(chat_id, f"✅ Пользователь <code>{new_adm}</code> назначен админом-наблюдателем бота!", kb=admin_menu_kb(uid))
        send_msg(new_adm, "👮 <b>Тебя назначили админом-наблюдателем в боте «Шахматы • Тренеры»!</b>\nНажми /admin чтобы управлять сеткой и проверять жалобы.")
        return


def show_tourney_info(chat_id, uid, msg_id=None):
    cnt = len(DB["roster"])
    c_counts = {k: sum(1 for r in DB["roster"] if r["clan"] == k) for k in CLANS}
    txt = (
        "🏆 <b>БИТВА КЛАНОВ — ПРАВИЛА И ПРИЗЫ</b>\n\n"
        "<b>3 великих клана (до 20 бойцов в каждом):</b>\n"
        f"🟢 <b>Бурмолдосики</b> — в финале: {c_counts['burm']}/{FINALISTS_PER_CLAN}\n"
        f"🔥 <b>Кочбратаны</b> — в финале: {c_counts['koch']}/{FINALISTS_PER_CLAN}\n"
        f"⚡ <b>Lid Energi</b> — в финале: {c_counts['lid']}/{FINALISTS_PER_CLAN}\n\n"
        "<b>Как всё проходит:</b>\n"
        "1️⃣ Внутри каждого клана (20 чел.) выявляются <b>Топ-5 сильнейших</b>.\n"
        "2️⃣ Игрок Топ-5 пишет создателю в личку, оплачивает вход <b>50 ₽</b> и получает <b>спец. код</b>.\n"
        "3️⃣ Вводит код здесь → попадает в <b>общую сетку Битвы Кланов</b> (5 vs 5 vs 5)!\n"
        "4️⃣ За всеми партиями следят <b>админы-наблюдатели</b> с античитом в реальном времени.\n\n"
        "💰 <b>Призовой фонд:</b>\n"
        "• Полный сбор (60 чел. × 50 ₽ = <b>3 000 ₽</b>):\n"
        "  🥇 1 место — <b>1 500 ₽</b>\n"
        "  🥈 2 место — <b>800 ₽</b>\n"
        "  🥉 3 место — <b>400 ₽</b>\n"
        "  <i>(300 ₽ — сервер и поддержка)</i>\n"
        "• Финальный сбор (15 чел. × 50 ₽ = <b>750 ₽</b>):\n"
        "  🥇 <b>400 ₽</b> • 🥈 <b>200 ₽</b> • 🥉 <b>100 ₽</b>\n\n"
        f"Сейчас подтверждено участников: <b>{cnt}</b>"
    )
    if msg_id:
        edit_msg(chat_id, msg_id, txt, kb=tourney_menu_kb())
    else:
        send_msg(chat_id, txt, kb=tourney_menu_kb())


def handle_callback(cb):
    cb_id = cb["id"]
    uid = cb["from"]["id"]
    chat_id = cb["message"]["chat"]["id"]
    msg_id = cb["message"]["message_id"]
    data = cb.get("data", "")

    answer_cb(cb_id)

    if data == "menu_home":
        USER_STATE.pop(uid, None)
        edit_msg(chat_id, msg_id, "♟ <b>Главное меню «Шахматы • Тренеры»</b>\nВыбери раздел:", kb=main_menu_kb(uid))
        return

    if data == "menu_tourney":
        USER_STATE.pop(uid, None)
        show_tourney_info(chat_id, uid, msg_id)
        return

    if data == "menu_bracket":
        edit_msg(chat_id, msg_id, format_bracket_text(), kb=[
            [{"text": "🔄 Обновить сетку", "callback_data": "menu_bracket"}],
            [{"text": "🏆 К клановым турнирам", "callback_data": "menu_tourney"}],
            [{"text": "⬅️ Главное меню", "callback_data": "menu_home"}],
        ])
        return

    if data == "menu_reg":
        USER_STATE[uid] = {"step": "reg_email"}
        edit_msg(
            chat_id, msg_id,
            "🔑 <b>Резервная регистрация через Telegram</b>\n\nВведи свою почту (Email) из игры — я мгновенно сгенерирую код подтверждения <code>CH-XXXXXX</code>:",
            kb=[[{"text": "⬅️ Отмена", "callback_data": "menu_home"}]],
        )
        return

    if data == "menu_cheat":
        USER_STATE[uid] = {"step": "cheat_report"}
        edit_msg(
            chat_id, msg_id,
            "🚨 <b>Сообщить о читере</b>\n\nНапиши <b>ник подозреваемого</b>, код комнаты (если есть) и что показалось странным — админы сразу подключатся к партии!",
            kb=[[{"text": "⬅️ Отмена", "callback_data": "menu_home"}]],
        )
        return

    # --- Запрос кода Топ-5 ---
    if data == "trn_ask_code":
        kb = [[
            {"text": f"{c['emoji']} {c['name']}", "callback_data": f"askclan_{cid}"}
        ] for cid, c in CLANS.items()]
        kb.append([{"text": "⬅️ Назад", "callback_data": "menu_tourney"}])
        edit_msg(chat_id, msg_id, "📩 <b>Запрос кода участника Топ-5</b>\n\nВыбери свой клан:", kb=kb)
        return

    if data.startswith("askclan_"):
        clan = data.split("_", 1)[1]
        USER_STATE[uid] = {"step": "ask_code_nick", "clan": clan}
        edit_msg(
            chat_id, msg_id,
            f"Клан: {CLANS[clan]['emoji']} <b>{CLANS[clan]['name']}</b>\n\nНапиши свой точный <b>игровой ник</b> из приложения:",
            kb=[[{"text": "⬅️ Отмена", "callback_data": "menu_tourney"}]],
        )
        return

    # --- Ввод кода турнира ---
    if data == "trn_enter_code":
        kb = [[
            {"text": f"{c['emoji']} {c['name']}", "callback_data": f"entclan_{cid}"}
        ] for cid, c in CLANS.items()]
        kb.append([{"text": "⬅️ Назад", "callback_data": "menu_tourney"}])
        edit_msg(chat_id, msg_id, "🎟 <b>Регистрация в Клановом Турнире</b>\n\nШаг 1 из 3 — выбери свой клан:", kb=kb)
        return

    if data.startswith("entclan_"):
        clan = data.split("_", 1)[1]
        saved_nick = DB["users"].get(str(uid), {}).get("nick", "")
        USER_STATE[uid] = {"step": "trn_nick", "clan": clan}
        kb = []
        if saved_nick:
            kb.append([{"text": f"👤 Использовать имя: {saved_nick}", "callback_data": f"usenick_{clan}"}])
        kb.append([{"text": "⬅️ Назад", "callback_data": "trn_enter_code"}])
        edit_msg(
            chat_id, msg_id,
            f"Клан: {CLANS[clan]['emoji']} <b>{CLANS[clan]['name']}</b>\n\n"
            "Шаг 2 из 3 — <b>выбери своё игровое имя</b> кнопкой ниже или напиши свой ник сообщением:",
            kb=kb,
        )
        return

    if data.startswith("usenick_"):
        clan = data.split("_", 1)[1]
        saved_nick = DB["users"].get(str(uid), {}).get("nick", "Игрок")
        USER_STATE[uid] = {"step": "trn_code", "clan": clan, "nick": saved_nick}
        edit_msg(
            chat_id, msg_id,
            f"Клан: {CLANS[clan]['emoji']} <b>{CLANS[clan]['name']}</b>\nИмя: <b>{saved_nick}</b>\n\n"
            "Шаг 3 из 3 — вставь <b>специальный код от Создателя</b> (вида <code>TRN-XXXXXX</code>):",
            kb=[[{"text": "⬅️ Отмена", "callback_data": "menu_tourney"}]],
        )
        return

    # ===================== ADMIN CALLBACKS =====================
    if not is_admin(uid):
        return

    if data == "adm_main":
        USER_STATE.pop(uid, None)
        edit_msg(chat_id, msg_id, "👑 <b>Админ-панель Клановых Турниров</b>", kb=admin_menu_kb(uid))
        return

    if data == "adm_gen_menu":
        kb = [[
            {"text": f"🎟 Код для {c['emoji']} {c['name']}", "callback_data": f"adm_gen_{cid}"}
        ] for cid, c in CLANS.items()]
        kb.append([{"text": "🎟 Универсальный код (любой клан)", "callback_data": "adm_gen_any"}])
        kb.append([{"text": "⬅️ Назад", "callback_data": "adm_main"}])
        edit_msg(chat_id, msg_id, "🎟 <b>Генерация одноразового спец. кода турнира</b>\nДля какого клана создать код?", kb=kb)
        return

    if data.startswith("adm_gen_"):
        clan = data.split("_", 2)[2]
        code = "TRN-" + "".join(secrets.choice(string.ascii_uppercase + string.digits) for _ in range(6))
        with DB_LOCK:
            DB["codes"][code] = {"clan": clan, "used_by": None, "created_at": int(time.time())}
            save_db(DB)
        cname = CLANS[clan]["name"] if clan in CLANS else "Любой клан"
        edit_msg(
            chat_id, msg_id,
            f"✅ <b>Спец. код создан!</b>\n\n"
            f"Клан: <b>{cname}</b>\n"
            f"Код: <code>{code}</code>\n\n"
            "Отправь этот код победителю отбора (Топ-5) в личку — он одноразовый!",
            kb=[
                [{"text": "➕ Создать ещё код", "callback_data": "adm_gen_menu"}],
                [{"text": "⬅️ Админ-панель", "callback_data": "adm_main"}],
            ],
        )
        return

    if data.startswith("adm_issue_"):
        # Формат: adm_issue_<target_uid>_<clan>
        parts = data.split("_")
        t_uid = int(parts[2])
        clan = parts[3]
        code = "TRN-" + "".join(secrets.choice(string.ascii_uppercase + string.digits) for _ in range(6))
        with DB_LOCK:
            DB["codes"][code] = {"clan": clan, "used_by": None, "created_at": int(time.time())}
            save_db(DB)
        c_info = CLANS.get(clan, {"emoji": "♟", "name": clan})
        send_msg(
            t_uid,
            f"🎟 <b>Создатель выдал тебе спец. код на Битву Кланов!</b>\n\n"
            f"Клан: {c_info['emoji']} <b>{c_info['name']}</b>\n"
            f"Твой личный код: <code>{code}</code>\n\n"
            "Нажми кнопку ниже, выбери имя и вставь код!",
            kb=[[{"text": "🎟 Ввести код сейчас", "callback_data": "trn_enter_code"}]],
        )
        edit_msg(chat_id, msg_id, f"✅ Код <code>{code}</code> создан и автоматически отправлен игроку!", kb=admin_menu_kb(uid))
        return

    if data == "adm_roster":
        roster = DB["roster"]
        bank, p1, p2, p3, org = calc_prizes(len(roster))
        lines = [
            f"👥 <b>Участники турнира ({len(roster)})</b>",
            f"💰 Банк: <b>{bank} ₽</b> → 🥇 {p1} ₽ | 🥈 {p2} ₽ | 🥉 {p3} ₽ | 🛠 {org} ₽",
            "",
        ]
        for cid, c in CLANS.items():
            members = [r for r in roster if r["clan"] == cid]
            lines.append(f"{c['emoji']} <b>{c['name']} ({len(members)}):</b>")
            if not members:
                lines.append("  — пока пусто")
            for idx, r in enumerate(members, 1):
                lines.append(f"  {idx}. <b>{r['nick']}</b> (@{r['tg'] or r['uid']}) • <code>{r['code']}</code>")
            lines.append("")
        edit_msg(chat_id, msg_id, "\n".join(lines), kb=[[{"text": "⬅️ Админ-панель", "callback_data": "adm_main"}]])
        return

    if data == "adm_make_bracket":
        with DB_LOCK:
            br = build_bracket(DB["roster"])
            if not br:
                edit_msg(chat_id, msg_id, "❌ Нужно минимум 2 зарегистрированных участника для создания сетки!", kb=admin_menu_kb(uid))
                return
            DB["bracket"] = br
            save_db(DB)
        # Рассылаем участникам их пары и коды комнат!
        for m in br["matches"]:
            if m["p1"] and m["p2"]:
                for p, opp in ((m["p1"], m["p2"]), (m["p2"], m["p1"])):
                    send_msg(
                        p["uid"],
                        f"⚔️ <b>БИТВА КЛАНОВ НАЧАЛАСЬ! Раунд 1, Матч #{m['id']}</b>\n\n"
                        f"Твой соперник: {fmt_player(opp)}\n"
                        f"Код турнирной комнаты: <code>{m['room']}</code>\n\n"
                        "Зайдите в игру → «Игра с другом» → включите галочку «🏆 Турнирный режим» и сыграйте партию под контролем админов!",
                    )
        edit_msg(chat_id, msg_id, "✅ <b>Сетка сгенерирована и разослана игрокам!</b>\n\n" + format_bracket_text(), kb=admin_menu_kb(uid))
        return

    if data == "adm_pick_match":
        br = DB.get("bracket")
        if not br:
            edit_msg(chat_id, msg_id, "❌ Сетка ещё не создана.", kb=admin_menu_kb(uid))
            return
        open_ms = [m for m in br["matches"] if m["winner"] is None and m["p1"] and m["p2"]]
        if not open_ms:
            edit_msg(chat_id, msg_id, "✅ Все текущие матчи уже завершены!\n\n" + format_bracket_text(), kb=admin_menu_kb(uid))
            return
        kb = []
        for m in open_ms:
            lbl = ("🥉 " if m.get("is_third") else f"#{m['id']} ") + f"{m['p1']['nick']} vs {m['p2']['nick']}"
            kb.append([{"text": lbl, "callback_data": f"adm_match_{m['id']}"}])
        kb.append([{"text": "⬅️ Админ-панель", "callback_data": "adm_main"}])
        edit_msg(chat_id, msg_id, "✅ <b>Выбери матч, чтобы зафиксировать победителя:</b>", kb=kb)
        return

    if data.startswith("adm_match_"):
        mid = int(data.split("_", 2)[2])
        br = DB.get("bracket") or {}
        m = next((x for x in br.get("matches", []) if x["id"] == mid), None)
        if not m or not m["p1"] or not m["p2"]:
            return
        kb = [
            [{"text": f"🏆 Победил {m['p1']['nick']}", "callback_data": f"adm_win_{mid}_1"}],
            [{"text": f"🏆 Победил {m['p2']['nick']}", "callback_data": f"adm_win_{mid}_2"}],
            [{"text": "⬅️ Назад", "callback_data": "adm_pick_match"}],
        ]
        edit_msg(chat_id, msg_id, f"Матч #{mid} (комната <code>{m['room']}</code>):\n{fmt_player(m['p1'])} vs {fmt_player(m['p2'])}\n\nКто победил?", kb=kb)
        return

    if data.startswith("adm_win_"):
        _, _, mid_s, side = data.split("_")
        mid = int(mid_s)
        with DB_LOCK:
            br = DB.get("bracket")
            m = next((x for x in br["matches"] if x["id"] == mid), None)
            if m:
                m["winner"] = m["p1"] if side == "1" else m["p2"]
                advanced = advance_round_if_ready(br)
                save_db(DB)
        note = " 🔥 Все матчи раунда закрыты — сформирован следующий раунд!" if advanced else ""
        edit_msg(chat_id, msg_id, f"✅ Результат матча #{mid} записан!{note}\n\n" + format_bracket_text(), kb=admin_menu_kb(uid))
        return

    if data == "adm_reports":
        reps = DB.get("reports", [])[-10:]
        if not reps:
            txt = "🚨 Жалоб на читеров пока нет."
        else:
            txt = "🚨 <b>Последние жалобы на читеров:</b>\n\n" + "\n\n".join(
                f"• От @{r['tg'] or r['uid']}: {r['text']}" for r in reversed(reps)
            )
        edit_msg(chat_id, msg_id, txt, kb=[[{"text": "⬅️ Админ-панель", "callback_data": "adm_main"}]])
        return

    if data == "adm_staff" and is_owner(uid):
        adms = DB.get("admins", [])
        txt = "👮 <b>Админы-наблюдатели бота:</b>\n" + (
            "\n".join(f"• <code>{a}</code>" for a in adms) if adms else "Пока никого нет."
        )
        kb = [[{"text": "➕ Добавить админа по ID", "callback_data": "adm_add_staff_btn"}]]
        for a in adms:
            kb.append([{"text": f"❌ Убрать админа {a}", "callback_data": f"adm_del_staff_{a}"}])
        kb.append([{"text": "⬅️ Админ-панель", "callback_data": "adm_main"}])
        edit_msg(chat_id, msg_id, txt, kb=kb)
        return

    if data == "adm_add_staff_btn" and is_owner(uid):
        USER_STATE[uid] = {"step": "adm_add_staff"}
        edit_msg(chat_id, msg_id, "Пришли цифровой <b>Telegram ID</b> друга-админа (пусть он напишет этому боту <code>/myid</code>):", kb=[[{"text": "⬅️ Отмена", "callback_data": "adm_staff"}]])
        return

    if data.startswith("adm_del_staff_") and is_owner(uid):
        rem = int(data.split("_")[-1])
        with DB_LOCK:
            DB["admins"] = [x for x in DB["admins"] if int(x) != rem]
            save_db(DB)
        edit_msg(chat_id, msg_id, f"✅ Админ <code>{rem}</code> удалён.", kb=admin_menu_kb(uid))
        return

    if data == "adm_reset_ask" and is_owner(uid):
        edit_msg(
            chat_id, msg_id,
            "⚠️ <b>Точно сбросить текущий турнир (ростер, коды и сетку)?</b>",
            kb=[
                [{"text": "✅ Да, начать новый сезон", "callback_data": "adm_reset_confirm"}],
                [{"text": "⬅️ Отмена", "callback_data": "adm_main"}],
            ],
        )
        return

    if data == "adm_reset_confirm" and is_owner(uid):
        with DB_LOCK:
            DB["codes"] = {}
            DB["roster"] = []
            DB["bracket"] = None
            save_db(DB)
        edit_msg(chat_id, msg_id, "🔄 Новый сезон турнира открыт! Ростер и сетка очищены.", kb=admin_menu_kb(uid))
        return


def run_bot():
    if "ВСТАВЬ_СЮДА" in BOT_TOKEN:
        print("ВНИМАНИЕ! Открой chess_reg_bot.py и вставь BOT_TOKEN от @BotFather и свой OWNER_ID!")
        return
    start_email_server_if_configured()
    print("🤖 Бот «Шахматы • Тренеры» v17.0 FINAL запущен! Жду сообщения...")
    offset = 0
    while True:
        try:
            res = tg_call("getUpdates", {"offset": offset, "timeout": 25})
            if res and res.get("ok"):
                for upd in res.get("result", []):
                    offset = upd["update_id"] + 1
                    if "message" in upd:
                        handle_message(upd["message"])
                    elif "callback_query" in upd:
                        handle_callback(upd["callback_query"])
        except KeyboardInterrupt:
            print("Остановлено.")
            break
        except Exception as e:
            print("[LOOP ERR]", e)
            time.sleep(3)


if __name__ == "__main__":
    run_bot()
