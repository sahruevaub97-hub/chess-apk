#!/usr/bin/env python3
"""
Привязка @username Telegram-бота по умолчанию перед сборкой APK v14.
Запуск в Termux:
    python set_bot.py @ИмяТвоегоБота
"""
import re, sys

INDEX_PATH = "app/src/main/assets/index.html"

def main():
    raw = sys.argv[1].strip() if len(sys.argv) > 1 else input("Введите @username Telegram-бота: ").strip()
    bot = re.sub(r"[^A-Za-z0-9_]", "", re.sub(r"^https?://t\.me/", "", raw, flags=re.I).lstrip("@"))
    if not bot:
        print("Некорректный @username бота.")
        sys.exit(1)
    with open(INDEX_PATH, "r", encoding="utf-8") as f:
        src = f.read()
    new_src, cnt = re.subn(r"TG_BOT_USER:'[^']*'", f"TG_BOT_USER:'{bot}'", src, count=1)
    if cnt != 1:
        print("Не найдено поле TG_BOT_USER в index.html")
        sys.exit(1)
    with open(INDEX_PATH, "w", encoding="utf-8") as f:
        f.write(new_src)
    print(f"Готово! Бот @{bot} вшит по умолчанию. Теперь сделай git push для сборки APK.")

if __name__ == "__main__":
    main()
