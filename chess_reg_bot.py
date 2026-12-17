#!/usr/bin/env python3
"""
Telegram-бот для приложения «Шахматы» (v13.1+):
  • Автоматическая выдача кодов регистрации CH-XXXXXX по Email
  • Поддержка игроков (тикеты + ответы от админа прямо в боте)
  • Заявки на разбан (апелляции) + реальный разбан по сети MQTT одной кнопкой!

Работает на чистом Python 3 (никакие сторонние библиотеки через pip не нужны).

Запуск в Termux / на сервере:
    python chess_reg_bot.py
"""
import hashlib
import json
import os
import re
import socket
import ssl
import struct
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime

# ================= НАСТРОЙКИ =================
BOT_TOKEN = "ВСТАВЬ_СЮДА_ТОКЕН_ОТ_BOTFATHER"
ADMIN_ID = 0  # Твой числовой Telegram ID (узнать у @userinfobot) — ОБЯЗАТЕЛЬНО для поддержки и разбана!
MAX_EMAILS_PER_TG = 1  # Сколько разных почт может привязать 1 Telegram-аккаунт (защита от твинков)

SECRET_SALT = "BILLY_CHESS_CLUB_2026_V4"
DB_FILE = "bot_verified_users.json"
EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")

# MQTT-брокеры приложения (те же, что в APK v13.1)
MQTT_BROKERS = [
    ("broker.emqx.io", 8883, True),
    ("broker.hivemq.com", 8883, True),
    ("test.mosquitto.org", 8883, True),
]
# =============================================

HOMOGLYPHS = {
    "а": "a", "в": "b", "с": "c", "е": "e", "н": "h", "к": "k",
    "м": "m", "о": "o", "р": "p", "т": "t", "у": "y", "х": "x",
    "і": "i", "ј": "j", "ѕ": "s", "ё": "e",
    "0": "o", "1": "l", "3": "e", "4": "a", "5": "s", "7": "t",
    "8": "b", "@": "a", "$": "s",
}

# Оперативные состояния диалогов в памяти: uid -> {"step": ..., ...}
STATES = {}


def normalize_nick(raw: str) -> str:
    s = re.sub(r"^@+", "", str(raw or "").strip()).lower()
    out = []
    for ch in s:
        if ch in "_-. " or ch.isspace():
            continue
        out.append(HOMOGLYPHS.get(ch, ch))
    return re.sub(r"(.)\1{2,}", r"\1", "".join(out))


def ban_topic_keys(norm: str, dev_id: str = "") -> list:
    keys = []
    if norm:
        keys.append(norm)
        enc = urllib.parse.quote(norm, safe="")
        if enc != norm:
            keys.append(enc)
    if dev_id:
        keys.append("dev_" + dev_id)
    return keys


def make_code(email: str) -> str:
    norm = email.strip().lower()
    h = hashlib.sha256(f"{norm}:{SECRET_SALT}".encode("utf-8")).hexdigest().upper()
    return "CH-" + h[:6]


def esc(s: str) -> str:
    return str(s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


# ================= БАЗА ДАННЫХ (JSON) =================
def load_db() -> dict:
    if os.path.exists(DB_FILE):
        try:
            with open(DB_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    data.setdefault("users", {})
                    data.setdefault("emails", {})
                    data.setdefault("tickets", {})
                    data.setdefault("next_ticket_id", 101)
                    data.setdefault("admin_msg_map", {})
                    return data
        except Exception:
            pass
    return {"users": {}, "emails": {}, "tickets": {}, "next_ticket_id": 101, "admin_msg_map": {}}


def save_db(db: dict) -> None:
    tmp = DB_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(db, f, ensure_ascii=False, indent=2)
    os.replace(tmp, DB_FILE)


# ================= ВСТРОЕННЫЙ MQTT 3.1.1 КЛИЕНТ (БЕЗ PIP) =================
def _mqtt_encode_len(length: int) -> bytes:
    out = bytearray()
    while True:
        byte = length % 128
        length //= 128
        if length > 0:
            byte |= 0x80
        out.append(byte)
        if length == 0:
            break
    return bytes(out)


def _mqtt_str(s: str) -> bytes:
    b = s.encode("utf-8")
    return struct.pack("!H", len(b)) + b


def _mqtt_connect_pkt(client_id: str) -> bytes:
    vh = _mqtt_str("MQTT") + bytes([0x04, 0x02]) + struct.pack("!H", 20)
    pl = _mqtt_str(client_id)
    body = vh + pl
    return bytes([0x10]) + _mqtt_encode_len(len(body)) + body


def _mqtt_publish_pkt(topic: str, payload: bytes, pkt_id: int, retain: bool = True, qos: int = 1) -> bytes:
    flags = (qos << 1) | (1 if retain else 0)
    vh = _mqtt_str(topic) + (struct.pack("!H", pkt_id) if qos else b"")
    body = vh + payload
    return bytes([0x30 | flags]) + _mqtt_encode_len(len(body)) + body


def _mqtt_subscribe_pkt(topics: list, pkt_id: int) -> bytes:
    vh = struct.pack("!H", pkt_id)
    pl = b"".join(_mqtt_str(t) + b"\x00" for t in topics)
    body = vh + pl
    return bytes([0x82]) + _mqtt_encode_len(len(body)) + body


def _mqtt_recv_exact(sock, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise EOFError("socket closed")
        buf.extend(chunk)
    return bytes(buf)


def _mqtt_read_packet(sock):
    first = _mqtt_recv_exact(sock, 1)[0]
    mult = 1
    rem = 0
    while True:
        b = _mqtt_recv_exact(sock, 1)[0]
        rem += (b & 0x7F) * mult
        if (b & 0x80) == 0:
            break
        mult *= 128
    data = _mqtt_recv_exact(sock, rem) if rem > 0 else b""
    return first, data


def _mqtt_parse_publish(first_byte: int, data: bytes):
    qos = (first_byte >> 1) & 0x03
    tlen = struct.unpack("!H", data[:2])[0]
    topic = data[2:2 + tlen].decode("utf-8", errors="replace")
    pos = 2 + tlen
    if qos > 0:
        pos += 2
    payload = data[pos:].decode("utf-8", errors="replace")
    return topic, payload


def _mqtt_open(host: str, port: int, use_tls: bool, timeout: float = 5.0):
    raw = socket.create_connection((host, port), timeout=timeout)
    raw.settimeout(timeout)
    if use_tls:
        ctx = ssl.create_default_context()
        sock = ctx.wrap_socket(raw, server_hostname=host)
        sock.settimeout(timeout)
    else:
        sock = raw
    cid = "chessbot_" + hashlib.md5(f"{time.time()}{host}".encode()).hexdigest()[:10]
    sock.sendall(_mqtt_connect_pkt(cid))
    fb, body = _mqtt_read_packet(sock)
    if (fb >> 4) != 2 or len(body) < 2 or body[1] != 0:
        sock.close()
        raise RuntimeError("CONNACK refused")
    return sock


def mqtt_lookup_device_id(norm: str) -> str:
    """Пробуем найти deviceId игрока в сохранённой карточке профиля или бане на MQTT."""
    sub_topics = [f"shahkk_players_v5/{norm}", f"shahkk_bans_v5/{norm}"]
    for host, port, use_tls in MQTT_BROKERS:
        sock = None
        try:
            sock = _mqtt_open(host, port, use_tls, timeout=4.0)
            sock.sendall(_mqtt_subscribe_pkt(sub_topics, 1))
            sock.settimeout(1.2)
            deadline = time.time() + 1.4
            while time.time() < deadline:
                try:
                    fb, data = _mqtt_read_packet(sock)
                except socket.timeout:
                    break
                if (fb >> 4) == 3:
                    _, txt = _mqtt_parse_publish(fb, data)
                    try:
                        obj = json.loads(txt)
                        dev = obj.get("deviceId") or obj.get("targetDevId") or ""
                        if dev:
                            return str(dev)
                    except Exception:
                        pass
        except Exception:
            pass
        finally:
            if sock:
                try:
                    sock.sendall(b"\xe0\x00")
                    sock.close()
                except Exception:
                    pass
    return ""


def mqtt_publish_all(topics: list, payload_str: str, retain: bool = True) -> tuple:
    """Публикует retained QoS-1 сообщение сразу на все 3 MQTT-брокера."""
    payload = payload_str.encode("utf-8")
    ok = 0
    total = len(MQTT_BROKERS)
    for host, port, use_tls in MQTT_BROKERS:
        sock = None
        try:
            sock = _mqtt_open(host, port, use_tls, timeout=5.0)
            pkt_id = 1
            for t in topics:
                sock.sendall(_mqtt_publish_pkt(t, payload, pkt_id, retain=retain, qos=1))
                # Ждём PUBACK (тип 4)
                deadline = time.time() + 3.0
                got_ack = False
                while time.time() < deadline:
                    fb, data = _mqtt_read_packet(sock)
                    if (fb >> 4) == 4 and len(data) >= 2 and struct.unpack("!H", data[:2])[0] == pkt_id:
                        got_ack = True
                        break
                if not got_ack:
                    raise RuntimeError("No PUBACK")
                pkt_id += 1
            ok += 1
        except Exception as e:
            print(f"[mqtt {host}] {e}")
        finally:
            if sock:
                try:
                    sock.sendall(b"\xe0\x00")
                    sock.close()
                except Exception:
                    pass
    return ok, total


def mqtt_unban_nick(raw_nick: str, by_name: str = "Поддержка") -> tuple:
    clean = re.sub(r"^@+", "", str(raw_nick or "").strip())
    norm = normalize_nick(clean)
    if not norm or len(norm) < 2:
        return 0, len(MQTT_BROKERS), norm
    dev_id = mqtt_lookup_device_id(norm)
    topics = ["shahkk_bans_v5/" + k for k in ban_topic_keys(norm, dev_id)]
    rec_obj = {"banned": False, "nick": clean, "norm": norm, "targetDevId": dev_id, "unbannedAt": int(time.time() * 1000), "by": by_name}
    rec = json.dumps(rec_obj, ensure_ascii=False)
    ok, total = mqtt_publish_all(topics, rec, retain=True)
    live_ev = json.dumps({"type": "ban", "rec": rec_obj}, ensure_ascii=False)
    mqtt_publish_all(["shahkk_live_v14"], live_ev, retain=False)
    return ok, total, norm


def mqtt_ban_nick(raw_nick: str, reason: str, by_name: str = "Создатель") -> tuple:
    clean = re.sub(r"^@+", "", str(raw_nick or "").strip())
    norm = normalize_nick(clean)
    if not norm or len(norm) < 2:
        return 0, len(MQTT_BROKERS), norm
    dev_id = mqtt_lookup_device_id(norm)
    topics = ["shahkk_bans_v5/" + k for k in ban_topic_keys(norm, dev_id)]
    rec_obj = {
        "banned": True,
        "nick": clean,
        "norm": norm,
        "targetDevId": dev_id,
        "reason": (reason or "Нарушение правил").strip(),
        "by": by_name,
        "at": int(time.time() * 1000),
    }
    rec = json.dumps(rec_obj, ensure_ascii=False)
    ok, total = mqtt_publish_all(topics, rec, retain=True)
    live_ev = json.dumps({"type": "ban", "rec": rec_obj}, ensure_ascii=False)
    mqtt_publish_all(["shahkk_live_v14"], live_ev, retain=False)
    return ok, total, norm


# ================= TELEGRAM BOT API =================
def tg_api(method: str, payload: dict = None, timeout: int = 35) -> dict:
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/{method}"
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def send_msg(chat_id: int, text: str, reply_markup: dict = None) -> dict:
    payload = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    if reply_markup:
        payload["reply_markup"] = reply_markup
    try:
        return tg_api("sendMessage", payload, timeout=15)
    except Exception as e:
        print(f"[send_msg err] {e}")
        return {}


def answer_cb(cb_id: str, text: str = "", show_alert: bool = False) -> None:
    try:
        tg_api(
            "answerCallbackQuery",
            {"callback_query_id": cb_id, "text": text, "show_alert": show_alert},
            timeout=10,
        )
    except Exception:
        pass


def main_menu_kb() -> dict:
    return {
        "inline_keyboard": [
            [{"text": "🔑 Получить код регистрации", "callback_data": "m:reg"}],
            [{"text": "🔓 Обжаловать бан (Разбан)", "callback_data": "m:unban"}],
            [{"text": "🆘 Написать в поддержку", "callback_data": "m:support"}],
            [{"text": "📋 Мой код", "callback_data": "m:mycode"}],
        ]
    }


def cancel_kb() -> dict:
    return {"inline_keyboard": [[{"text": "↩️ Отмена / В меню", "callback_data": "m:home"}]]}


def show_main_menu(chat_id: int, is_admin: bool = False) -> None:
    admin_hint = (
        "\n\n👑 <b>Команды Создателя:</b>\n"
        "• <code>/unban ник</code> — разбанить игрока\n"
        "• <code>/ban ник причина</code> — забанить игрока\n"
        "• <code>/reply ID текст</code> — написать игроку\n"
        "• <code>/stats</code> — статистика • <code>/reset ID</code> — сброс лимита"
        if is_admin
        else ""
    )
    send_msg(
        chat_id,
        "♟ <b>Шахматы — Регистрация и Поддержка</b>\n\n"
        "Выбери нужное действие кнопкой ниже (или просто отправь свой Email, чтобы сразу получить код):"
        + admin_hint,
        reply_markup=main_menu_kb(),
    )


# ================= ВЫДАЧА КОДОВ РЕГИСТРАЦИИ =================
def issue_for_email(db: dict, chat_id: int, user: dict, raw_email: str) -> None:
    email = raw_email.strip().lower()
    if not EMAIL_RE.match(email):
        send_msg(
            chat_id,
            "❌ Это не похоже на Email.\n\nОтправь почту в формате <code>name@mail.com</code>",
            reply_markup=cancel_kb(),
        )
        return

    uid = str(user.get("id", chat_id))
    uname = user.get("username") or ""
    fname = user.get("first_name") or "Игрок"
    is_admin = bool(ADMIN_ID and int(uid) == int(ADMIN_ID))

    owner_uid = db["emails"].get(email)
    if owner_uid and owner_uid != uid and not is_admin:
        send_msg(chat_id, "⛔ Эта почта уже зарегистрирована другим Telegram-аккаунтом.", reply_markup=main_menu_kb())
        return

    user_rec = db["users"].get(uid, {"emails": [], "username": uname, "name": fname})
    user_emails = user_rec.get("emails", [])

    if email not in user_emails and len(user_emails) >= MAX_EMAILS_PER_TG and not is_admin:
        prev_email = user_emails[0]
        prev_code = make_code(prev_email)
        send_msg(
            chat_id,
            f"⚠️ На один Telegram-аккаунт можно привязать только <b>{MAX_EMAILS_PER_TG}</b> почту.\n\n"
            f"Твоя почта: <code>{esc(prev_email)}</code>\n"
            f"Твой код (нажми, чтобы скопировать): <code>{prev_code}</code>",
            reply_markup=main_menu_kb(),
        )
        return

    code = make_code(email)
    is_new = email not in user_emails

    if is_new:
        user_emails.append(email)
        user_rec["emails"] = user_emails
        user_rec["username"] = uname
        user_rec["name"] = fname
        user_rec["updated_at"] = datetime.now().isoformat(timespec="seconds")
        db["users"][uid] = user_rec
        db["emails"][email] = uid
        save_db(db)

    send_msg(
        chat_id,
        f"✅ <b>Готово! Код подтверждения создан</b>\n\n"
        f"📧 Почта: <code>{esc(email)}</code>\n"
        f"🔑 Код (нажми, чтобы скопировать): <code>{code}</code>\n\n"
        f"Вставь этот код в игре и жми «Зарегистрироваться и играть».",
        reply_markup=main_menu_kb(),
    )

    if is_new and ADMIN_ID and not is_admin:
        tag = f"@{uname}" if uname else f"id:{uid}"
        send_msg(
            int(ADMIN_ID),
            f"♟ <b>Новая регистрация через бота</b>\n"
            f"👤 {esc(fname)} ({esc(tag)}) • <code>{uid}</code>\n"
            f"📧 <code>{esc(email)}</code>\n"
            f"🔑 <code>{code}</code>",
        )


# ================= ПОДДЕРЖКА И ЗАЯВКИ НА РАЗБАН =================
def create_ticket(db: dict, kind: str, user: dict, chat_id: int, nick: str, text: str) -> None:
    tid = int(db.get("next_ticket_id", 101))
    db["next_ticket_id"] = tid + 1
    uid = str(user.get("id", chat_id))
    uname = user.get("username") or ""
    fname = user.get("first_name") or "Игрок"

    ticket = {
        "id": tid,
        "kind": kind,  # "unban" | "support"
        "uid": uid,
        "chat_id": chat_id,
        "username": uname,
        "name": fname,
        "nick": nick,
        "norm": normalize_nick(nick) if nick else "",
        "text": text,
        "status": "open",
        "created_at": datetime.now().isoformat(timespec="seconds"),
    }
    db["tickets"][str(tid)] = ticket
    save_db(db)

    if kind == "unban":
        send_msg(
            chat_id,
            f"📨 <b>Заявка на разбан #{tid} отправлена!</b>\n\n"
            f"Ник: <code>{esc(nick)}</code>\n"
            f"Администратор рассмотрит обращение, и ответ придёт прямо сюда в бота.",
            reply_markup=main_menu_kb(),
        )
    else:
        send_msg(
            chat_id,
            f"📨 <b>Обращение в поддержку #{tid} отправлено!</b>\n\n"
            f"Ожидай ответа — сообщение от поддержки придёт прямо сюда.",
            reply_markup=main_menu_kb(),
        )

    if not ADMIN_ID:
        print(f"[WARN] ADMIN_ID не задан! Тикет #{tid} сохранён только в {DB_FILE}.")
        return

    tag = f"@{uname}" if uname else f"id:{uid}"
    if kind == "unban":
        admin_text = (
            f"🔓 <b>ЗАЯВКА НА РАЗБАН #{tid}</b>\n"
            f"👤 Telegram: {esc(fname)} ({esc(tag)}) • <code>{uid}</code>\n"
            f"🎮 Игровой ник: <code>{esc(nick)}</code> (@{esc(ticket['norm'])})\n"
            f"📝 Объяснение:\n<blockquote>{esc(text)}</blockquote>"
        )
        kb = {
            "inline_keyboard": [
                [
                    {"text": "✅ Разбанить сейчас", "callback_data": f"a:unban:{tid}"},
                    {"text": "❌ Отклонить", "callback_data": f"a:deny:{tid}"},
                ],
                [{"text": "💬 Ответить игроку", "callback_data": f"a:reply:{tid}"}],
            ]
        }
    else:
        admin_text = (
            f"🆘 <b>ПОДДЕРЖКА #{tid}</b>\n"
            f"👤 Telegram: {esc(fname)} ({esc(tag)}) • <code>{uid}</code>\n"
            f"📝 Сообщение:\n<blockquote>{esc(text)}</blockquote>\n\n"
            f"<i>Нажми кнопку ниже или сделай Reply на это сообщение, чтобы ответить.</i>"
        )
        kb = {
            "inline_keyboard": [
                [{"text": "💬 Ответить игроку", "callback_data": f"a:reply:{tid}"}],
            ]
        }

    resp = send_msg(int(ADMIN_ID), admin_text, reply_markup=kb)
    mid = resp.get("result", {}).get("message_id")
    if mid:
        db["admin_msg_map"][str(mid)] = {"tid": tid, "chat_id": chat_id, "uid": uid}
        if len(db["admin_msg_map"]) > 200:
            for old_k in list(db["admin_msg_map"].keys())[:-200]:
                db["admin_msg_map"].pop(old_k, None)
        save_db(db)


# ================= ОБРАБОТКА КНОПОК (CALLBACKS) =================
def handle_callback(db: dict, cb: dict) -> None:
    cb_id = cb["id"]
    user = cb.get("from") or {}
    uid = str(user.get("id", ""))
    msg = cb.get("message") or {}
    chat_id = msg.get("chat", {}).get("id")
    data = cb.get("data") or ""
    if not chat_id:
        answer_cb(cb_id)
        return

    is_admin = bool(ADMIN_ID and uid == str(ADMIN_ID))

    if data == "m:home":
        STATES.pop(uid, None)
        answer_cb(cb_id)
        show_main_menu(chat_id, is_admin)
        return

    if data == "m:reg":
        STATES[uid] = {"step": "wait_email"}
        answer_cb(cb_id)
        send_msg(
            chat_id,
            "📧 <b>Отправь свой Email</b> (тот же, который вводишь при регистрации в игре), "
            "и я сразу выдам тебе код <code>CH-XXXXXX</code>.",
            reply_markup=cancel_kb(),
        )
        return

    if data == "m:mycode":
        STATES.pop(uid, None)
        answer_cb(cb_id)
        rec = db["users"].get(uid)
        if not rec or not rec.get("emails"):
            send_msg(chat_id, "У тебя ещё нет кода. Нажми «Получить код регистрации» и отправь свой Email.", reply_markup=main_menu_kb())
        else:
            lines = ["🔑 <b>Твои коды подтверждения:</b>"]
            for em in rec["emails"]:
                lines.append(f"• <code>{esc(em)}</code> → <code>{make_code(em)}</code>")
            send_msg(chat_id, "\n".join(lines), reply_markup=main_menu_kb())
        return

    if data == "m:unban":
        STATES[uid] = {"step": "unban_nick"}
        answer_cb(cb_id)
        send_msg(
            chat_id,
            "🔓 <b>Заявка на разбан</b>\n\n"
            "Шаг 1 из 2: напиши свой <b>игровой ник</b> точно так, как он указан в приложении.",
            reply_markup=cancel_kb(),
        )
        return

    if data == "m:support":
        STATES[uid] = {"step": "support_msg"}
        answer_cb(cb_id)
        send_msg(
            chat_id,
            "🆘 <b>Написать в поддержку</b>\n\n"
            "Опиши свой вопрос, баг или проблему одним сообщением — я передам его напрямую создателю.",
            reply_markup=cancel_kb(),
        )
        return

    if data.startswith("a:"):
        if not is_admin:
            answer_cb(cb_id, "Доступно только администратору", show_alert=True)
            return
        parts = data.split(":")
        if len(parts) < 3:
            answer_cb(cb_id)
            return
        action, tid_s = parts[1], parts[2]
        ticket = db["tickets"].get(tid_s)
        if not ticket:
            answer_cb(cb_id, "Заявка не найдена", show_alert=True)
            return

        if action == "reply":
            STATES[uid] = {"step": "admin_reply", "tid": tid_s, "target_chat": ticket["chat_id"]}
            answer_cb(cb_id)
            send_msg(
                chat_id,
                f"💬 <b>Ответ по обращению #{tid_s}</b> ({esc(ticket.get('name', 'Игрок'))})\n"
                f"Напиши текст ответа следующим сообщением:",
                reply_markup=cancel_kb(),
            )
            return

        if action == "unban":
            answer_cb(cb_id, "Отправляю разбан на серверы…")
            nick = ticket.get("nick", "")
            ok, total, norm = mqtt_unban_nick(nick, by_name="Создатель (Telegram)")
            ticket["status"] = "approved"
            save_db(db)
            if ok > 0:
                send_msg(
                    chat_id,
                    f"✅ <b>Заявка #{tid_s} одобрена!</b>\n"
                    f"Игрок <code>{esc(nick)}</code> (@{esc(norm)}) разбанен глобально (серверов: {ok}/{total}).",
                )
                send_msg(
                    ticket["chat_id"],
                    f"🎉 <b>Твоя заявка на разбан #{tid_s} одобрена!</b>\n\n"
                    f"Бан с ника <code>{esc(nick)}</code> снят. Открой игру (или нажми «Проверить снятие бана») — доступ восстановлен!",
                    reply_markup=main_menu_kb(),
                )
            else:
                send_msg(
                    chat_id,
                    f"⚠️ Не удалось подключиться к MQTT-серверам для авторазбана <code>{esc(nick)}</code>.\n"
                    f"Разбань игрока вручную в Панели Создателя в приложении.",
                )
            return

        if action == "deny":
            ticket["status"] = "denied"
            save_db(db)
            answer_cb(cb_id, "Заявка отклонена")
            send_msg(chat_id, f"❌ Заявка на разбан #{tid_s} (<code>{esc(ticket.get('nick', ''))}</code>) отклонена.")
            send_msg(
                ticket["chat_id"],
                f"❌ <b>Заявка на разбан #{tid_s} отклонена</b>\n\n"
                f"Администратор оставил блокировку в силе. Если есть дополнительные детали — напиши в поддержку.",
                reply_markup=main_menu_kb(),
            )
            return

    answer_cb(cb_id)


# ================= ОБРАБОТКА СООБЩЕНИЙ =================
def handle_message(db: dict, msg: dict) -> None:
    chat_id = msg["chat"]["id"]
    user = msg.get("from") or {}
    uid = str(user.get("id", chat_id))
    text = (msg.get("text") or msg.get("caption") or "").strip()
    if not text:
        return

    is_admin = bool(ADMIN_ID and uid == str(ADMIN_ID))

    if text.startswith("/start"):
        STATES.pop(uid, None)
        parts = text.split(maxsplit=1)
        if len(parts) > 1:
            arg = parts[1].strip()
            if arg == "reg":
                STATES[uid] = {"step": "wait_email"}
                send_msg(
                    chat_id,
                    "🔑 <b>Регистрация в Шахматах</b>\n\n"
                    "Отправь свой <b>Email</b> (тот же, что вводишь в игре) — я сразу выдам код <code>CH-XXXXXX</code>.",
                    reply_markup=cancel_kb(),
                )
                return
            if arg == "unban":
                STATES[uid] = {"step": "unban_nick"}
                send_msg(
                    chat_id,
                    "🔓 <b>Заявка на разбан</b>\n\n"
                    "Шаг 1 из 2: напиши свой <b>игровой ник</b> точно так, как в приложении.",
                    reply_markup=cancel_kb(),
                )
                return
            if arg == "support":
                STATES[uid] = {"step": "support_msg"}
                send_msg(chat_id, "🆘 <b>Поддержка</b>\n\nНапиши свой вопрос или проблему:", reply_markup=cancel_kb())
                return
            if "@" in arg:
                issue_for_email(db, chat_id, user, arg)
                return
        show_main_menu(chat_id, is_admin)
        return

    if text == "/cancel":
        STATES.pop(uid, None)
        show_main_menu(chat_id, is_admin)
        return

    if text == "/mycode":
        STATES.pop(uid, None)
        rec = db["users"].get(uid)
        if not rec or not rec.get("emails"):
            send_msg(chat_id, "У тебя ещё нет кода. Отправь свой Email сюда.", reply_markup=main_menu_kb())
            return
        lines = ["🔑 <b>Твои коды:</b>"]
        for em in rec["emails"]:
            lines.append(f"• <code>{esc(em)}</code> → <code>{make_code(em)}</code>")
        send_msg(chat_id, "\n".join(lines), reply_markup=main_menu_kb())
        return

    if text == "/support":
        STATES[uid] = {"step": "support_msg"}
        send_msg(chat_id, "🆘 Напиши свой вопрос или сообщение для поддержки:", reply_markup=cancel_kb())
        return

    if text == "/unban" and not is_admin:
        STATES[uid] = {"step": "unban_nick"}
        send_msg(chat_id, "🔓 Напиши свой <b>игровой ник</b> для подачи заявки на разбан:", reply_markup=cancel_kb())
        return

    if is_admin:
        if text == "/stats":
            open_t = sum(1 for t in db["tickets"].values() if t.get("status") == "open")
            send_msg(
                chat_id,
                f"📊 <b>Статистика бота</b>\n"
                f"👤 Пользователей: <b>{len(db['users'])}</b>\n"
                f"🔑 Выдано кодов: <b>{len(db['emails'])}</b>\n"
                f"🎫 Всего обращений: <b>{len(db['tickets'])}</b> (открыто: <b>{open_t}</b>)",
            )
            return

        if text.startswith("/reset "):
            target_uid = text.split(maxsplit=1)[1].strip()
            rec = db["users"].pop(target_uid, None)
            if rec:
                for em in rec.get("emails", []):
                    db["emails"].pop(em, None)
                save_db(db)
                send_msg(chat_id, f"✅ Сброшен лимит регистраций для <code>{esc(target_uid)}</code>.")
            else:
                send_msg(chat_id, "Пользователь с таким Telegram ID не найден.")
            return

        if text.startswith("/unban "):
            nick = text.split(maxsplit=1)[1].strip()
            send_msg(chat_id, f"⏳ Снимаю бан с <code>{esc(nick)}</code> на всех серверах…")
            ok, total, norm = mqtt_unban_nick(nick, by_name="Создатель (Telegram)")
            if ok > 0:
                send_msg(chat_id, f"✅ Игрок <code>{esc(nick)}</code> (@{esc(norm)}) разбанен! (серверов: {ok}/{total})")
            else:
                send_msg(chat_id, "⚠️ Не удалось связаться с MQTT-серверами.")
            return

        if text.startswith("/ban "):
            rest = text.split(maxsplit=2)
            nick = rest[1].strip()
            reason = rest[2].strip() if len(rest) > 2 else "Нарушение правил"
            send_msg(chat_id, f"⏳ Отправляю бан для <code>{esc(nick)}</code>…")
            ok, total, norm = mqtt_ban_nick(nick, reason, by_name="Создатель (Telegram)")
            if ok > 0:
                send_msg(chat_id, f"🔨 Игрок <code>{esc(nick)}</code> (@{esc(norm)}) забанен!\nПричина: {esc(reason)}\nСерверов: {ok}/{total}")
            else:
                send_msg(chat_id, "⚠️ Не удалось связаться с MQTT-серверами.")
            return

        if text.startswith("/reply "):
            parts = text.split(maxsplit=2)
            if len(parts) < 3:
                send_msg(chat_id, "Формат: <code>/reply Telegram_ID текст ответа</code>")
                return
            try:
                target_chat = int(parts[1])
            except ValueError:
                send_msg(chat_id, "ID должен быть числом.")
                return
            send_msg(
                target_chat,
                f"💬 <b>Ответ от поддержки:</b>\n\n{esc(parts[2])}",
                reply_markup={"inline_keyboard": [[{"text": "✍️ Написать ещё в поддержку", "callback_data": "m:support"}]]},
            )
            send_msg(chat_id, f"✅ Ответ отправлен пользователю <code>{target_chat}</code>.")
            return

        rep_msg = msg.get("reply_to_message")
        if rep_msg:
            rmid = str(rep_msg.get("message_id", ""))
            mapped = db.get("admin_msg_map", {}).get(rmid)
            if mapped:
                tid_s = str(mapped["tid"])
                send_msg(
                    mapped["chat_id"],
                    f"💬 <b>Ответ от поддержки (обращение #{tid_s}):</b>\n\n{esc(text)}",
                    reply_markup={"inline_keyboard": [[{"text": "✍️ Ответить в поддержку", "callback_data": "m:support"}]]},
                )
                if tid_s in db["tickets"]:
                    db["tickets"][tid_s]["status"] = "answered"
                    save_db(db)
                send_msg(chat_id, f"✅ Ответ по обращению #{tid_s} отправлен игроку.")
                return

    st = STATES.get(uid)
    if st:
        step = st.get("step")

        if step == "admin_reply" and is_admin:
            tid_s = st["tid"]
            target_chat = st["target_chat"]
            STATES.pop(uid, None)
            send_msg(
                target_chat,
                f"💬 <b>Ответ от поддержки (обращение #{tid_s}):</b>\n\n{esc(text)}",
                reply_markup={"inline_keyboard": [[{"text": "✍️ Ответить в поддержку", "callback_data": "m:support"}]]},
            )
            if tid_s in db["tickets"]:
                db["tickets"][tid_s]["status"] = "answered"
                save_db(db)
            send_msg(chat_id, f"✅ Ответ по обращению #{tid_s} доставлен игроку!")
            return

        if step == "wait_email":
            STATES.pop(uid, None)
            issue_for_email(db, chat_id, user, text)
            return

        if step == "unban_nick":
            nick = text.strip().replace("@", "")[:20]
            if len(nick) < 2:
                send_msg(chat_id, "Слишком короткий ник. Напиши свой игровой ник:", reply_markup=cancel_kb())
                return
            STATES[uid] = {"step": "unban_reason", "nick": nick}
            send_msg(
                chat_id,
                f"Ник: <code>{esc(nick)}</code>\n\n"
                f"Шаг 2 из 2: напиши, <b>за что тебя забанили и почему стоит снять бан</b>.",
                reply_markup=cancel_kb(),
            )
            return

        if step == "unban_reason":
            nick = st.get("nick", "")
            STATES.pop(uid, None)
            create_ticket(db, "unban", user, chat_id, nick, text[:600])
            return

        if step == "support_msg":
            STATES.pop(uid, None)
            create_ticket(db, "support", user, chat_id, "", text[:800])
            return

    if EMAIL_RE.match(text):
        issue_for_email(db, chat_id, user, text)
        return

    show_main_menu(chat_id, is_admin)


def main() -> None:
    if not BOT_TOKEN or "ВСТАВЬ_СЮДА" in BOT_TOKEN:
        print("ОШИБКА: Открой chess_reg_bot.py и вставь свой BOT_TOKEN от @BotFather!")
        return

    db = load_db()
    me = tg_api("getMe", timeout=15)
    bot_user = me.get("result", {}).get("username", "unknown")
    print(f"[OK] Бот @{bot_user} запущен! Пользователей: {len(db['users'])}, тикетов: {len(db['tickets'])}")
    if not ADMIN_ID:
        print("[ВНИМАНИЕ] ADMIN_ID = 0 — впиши свой Telegram ID, чтобы получать заявки на разбан и поддержку!")

    offset = 0
    while True:
        try:
            res = tg_api(
                "getUpdates",
                {"offset": offset, "timeout": 25, "allowed_updates": ["message", "callback_query"]},
                timeout=35,
            )
            for upd in res.get("result", []):
                offset = upd["update_id"] + 1
                if "callback_query" in upd:
                    handle_callback(db, upd["callback_query"])
                elif "message" in upd:
                    handle_message(db, upd["message"])
        except KeyboardInterrupt:
            print("\nБот остановлен.")
            break
        except Exception as e:
            print(f"[poll err] {e}")
            time.sleep(3)


if __name__ == "__main__":
    main()
