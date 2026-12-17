#!/usr/bin/env python3
"""
Генератор кодов подтверждения для приложения «Шахматы • Тренер Билли» (v4.0).
Запуск в Termux:
    python gen_code.py friend@mail.com
"""
import hashlib, json, os, sys
from datetime import datetime

SECRET_SALT = "BILLY_CHESS_CLUB_2026_V4"
DB_FILE = "verified_registry.json"

def make_code(email: str) -> str:
    norm = email.strip().lower()
    h = hashlib.sha256(f"{norm}:{SECRET_SALT}".encode("utf-8")).hexdigest().upper()
    return "CH-" + h[:6]

def main():
    if len(sys.argv) < 2:
        email = input("Введите Email игрока: ").strip()
    else:
        email = sys.argv[1].strip()
    if "@" not in email:
        print("Ошибка: введите корректный Email.")
        sys.exit(1)

    code = make_code(email)
    db = []
    if os.path.exists(DB_FILE):
        try:
            with open(DB_FILE, "r", encoding="utf-8") as f:
                db = json.load(f)
        except Exception:
            db = []

    db.append({"email": email.lower(), "code": code, "issued_at": datetime.now().isoformat(timespec="seconds")})
    with open(DB_FILE, "w", encoding="utf-8") as f:
        json.dump(db, f, ensure_ascii=False, indent=2)

    print(f"\nEmail: {email.lower()}")
    print(f"Код для отправки в Telegram: {code}")
    print(f"Сохранено в {DB_FILE}\n")

if __name__ == "__main__":
    main()
