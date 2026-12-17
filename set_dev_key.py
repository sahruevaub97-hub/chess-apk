#!/usr/bin/env python3
"""
Смена секретного ключа Создателя (OWNER DEV) перед сборкой APK v13.
Запуск в Termux из папки проекта ~/chess-apk:
    python set_dev_key.py МОЙ_НОВЫЙ_КЛЮЧ
"""
import hashlib, re, sys

INDEX_PATH = "app/src/main/assets/index.html"
DEV_KEY_SALT = "PRIST_OWNER_SALT_2026_V13"

def main():
    key = sys.argv[1].strip() if len(sys.argv) > 1 else input("Введите новый секретный ключ Создателя: ").strip()
    if len(key) < 4:
        print("Ключ должен быть минимум 4 символа.")
        sys.exit(1)
    h = hashlib.sha256(f"{key}:{DEV_KEY_SALT}".encode("utf-8")).hexdigest()
    with open(INDEX_PATH, "r", encoding="utf-8") as f:
        src = f.read()
    new_src, cnt = re.subn(r"DEV_KEY_HASH:'[0-9a-f]{64}'", f"DEV_KEY_HASH:'{h}'", src, count=1)
    if cnt != 1:
        print("Не найдено поле DEV_KEY_HASH в index.html")
        sys.exit(1)
    with open(INDEX_PATH, "w", encoding="utf-8") as f:
        f.write(new_src)
    print(f"Готово! Новый ключ Создателя установлен (SHA-256: {h[:12]}...). Теперь сделай git push для сборки APK.")

if __name__ == "__main__":
    main()
