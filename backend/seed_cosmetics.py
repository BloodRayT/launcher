"""Сид каталога косметики предметами из лаунчера v2.

Берёт локальный каталог лаунчера (avatar/background/frame/icon из catalog.ts),
конвертирует webp-картинки в PNG (лимит 512 КБ — как требует админка) и
дописывает предметы в data/cosmetics.json. Уже существующие id не трогаются —
вручную изменённые цены/названия сохраняются.

Запуск (из каталога backend):
    python seed_cosmetics.py [--src C:\\LLM\\Development\\launcher_v2\\static]
"""
import argparse
import io
import json
import os
import time

from PIL import Image

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
COSMETICS_FILE = os.path.join(BASE_DIR, "data", "cosmetics.json")
COSMETICS_DIR = os.path.join(BASE_DIR, "data", "cosmetics")
MAX_IMAGE_BYTES = 512 * 1024

# Предметы лаунчера v2 (src/lib/data/catalog.ts): id, категория, название, цена,
# относительный путь картинки в static лаунчера.
ITEMS = [
    # --- Аватарки (static/img/avatars) ---
    ("avatar-1", "avatar", "Исследователь", 0, "img/avatars/1.webp"),
    ("avatar-2", "avatar", "Фермерка", 1500, "img/avatars/2.webp"),
    ("avatar-3", "avatar", "Рыцарь", 1500, "img/avatars/3.webp"),
    ("avatar-4", "avatar", "Робот", 1500, "img/avatars/4.webp"),
    ("avatar-5", "avatar", "Кот", 1500, "img/avatars/5.webp"),
    ("avatar-6", "avatar", "Волк", 1500, "img/avatars/6.webp"),
    ("avatar-7", "avatar", "Ледяной куб", 1500, "img/avatars/7.webp"),
    ("avatar-8", "avatar", "Призрак", 1500, "img/avatars/8.webp"),
    ("avatar-9", "avatar", "Волшебник", 1500, "img/avatars/9.webp"),
    ("avatar-10", "avatar", "Лягушка", 1500, "img/avatars/10.webp"),
    # --- Рамки аватара (static/img/frames) ---
    ("frame-basic", "frame", "Аквамарин", 0, "img/frames/1.webp"),
    ("frame-2", "frame", "Флора", 1500, "img/frames/2.webp"),
    ("frame-3", "frame", "Ангел", 1500, "img/frames/3.webp"),
    ("frame-4", "frame", "Механизм", 1500, "img/frames/4.webp"),
    ("frame-5", "frame", "Аметист", 1500, "img/frames/5.webp"),
    ("frame-6", "frame", "Череп", 1500, "img/frames/6.webp"),
    ("frame-7", "frame", "Магма", 1500, "img/frames/7.webp"),
    ("frame-8", "frame", "Посейдон", 1500, "img/frames/8.webp"),
    ("frame-9", "frame", "Лес", 1500, "img/frames/9.webp"),
    ("frame-10", "frame", "Космос", 1500, "img/frames/10.webp"),
    # --- Значки (static/img/icons, вырезаны из спрайт-листов ikon) ---
    ("icon-1", "icon", "Алмазный меч", 1000, "img/icons/b11.webp"),
    ("icon-2", "icon", "Кирка", 1000, "img/icons/b12.webp"),
    ("icon-3", "icon", "Сердце", 1000, "img/icons/b13.webp"),
    ("icon-4", "icon", "Звезда", 1000, "img/icons/b14.webp"),
    ("icon-5", "icon", "Корона", 1000, "img/icons/b15.webp"),
    ("icon-6", "icon", "Изумруд", 1000, "img/icons/b16.webp"),
    ("icon-7", "icon", "Рогатый череп", 1000, "img/icons/b17.webp"),
    ("icon-8", "icon", "Зелье", 1000, "img/icons/b18.webp"),
    ("icon-9", "icon", "Монета", 1000, "img/icons/b19.webp"),
    ("icon-10", "icon", "Костёр", 1000, "img/icons/b110.webp"),
    ("icon-11", "icon", "Скрещённые мечи", 1000, "img/icons/b21.webp"),
    ("icon-12", "icon", "Железная кирка", 1000, "img/icons/b22.webp"),
    ("icon-13", "icon", "Утренняя звезда", 1000, "img/icons/b23.webp"),
    ("icon-14", "icon", "Алмаз", 1000, "img/icons/b24.webp"),
    ("icon-15", "icon", "Череп", 1000, "img/icons/b25.webp"),
    ("icon-16", "icon", "Золотая корона", 1000, "img/icons/b26.webp"),
    ("icon-17", "icon", "Молния", 1000, "img/icons/b27.webp"),
    ("icon-18", "icon", "Клевер", 1000, "img/icons/b28.webp"),
    ("icon-19", "icon", "Крыло", 1000, "img/icons/b29.webp"),
    ("icon-20", "icon", "Огонь", 1000, "img/icons/b210.webp"),
    # --- Фоны профиля (static/img/backgrounds) ---
    ("bg-fields", "background", "Луга", 0, "img/backgrounds/1.webp"),
    ("bg-mine", "background", "Шахта", 2500, "img/backgrounds/2.webp"),
    ("bg-nether", "background", "Незер", 2500, "img/backgrounds/3.webp"),
    ("bg-end", "background", "Край", 2500, "img/backgrounds/4.webp"),
    ("bg-snow", "background", "Снегогорье", 2500, "img/backgrounds/5.webp"),
    ("bg-reef", "background", "Коралловый риф", 2500, "img/backgrounds/6.webp"),
    ("bg-castle", "background", "Замок", 2500, "img/backgrounds/7.webp"),
    ("bg-crystal", "background", "Кристальная пещера", 2500, "img/backgrounds/8.webp"),
    ("bg-mushroom", "background", "Грибной лес", 2500, "img/backgrounds/9.webp"),
    ("bg-desert", "background", "Пустыня", 2500, "img/backgrounds/10.webp"),
]


def _rarity(price: int) -> str:
    if price <= 0:
        return "common"
    if price <= 1500:
        return "rare"
    return "epic"


def _to_png(src_path: str) -> bytes:
    with Image.open(src_path) as img:
        img = img.convert("RGBA")
        buf = io.BytesIO()
        img.save(buf, format="PNG", optimize=True)
        blob = buf.getvalue()
        if len(blob) > MAX_IMAGE_BYTES:
            # Пиксель-арт: палитры из 256 цветов хватает, прозрачность сохраняется.
            # Для RGBA Pillow разрешает только FAST_OCTREE/LIBIMAGEQUANT.
            quantized = img.quantize(colors=256, method=Image.Quantize.FASTOCTREE)
            buf = io.BytesIO()
            quantized.save(buf, format="PNG", optimize=True)
            blob = buf.getvalue()
    if len(blob) > MAX_IMAGE_BYTES:
        raise SystemExit(f"{src_path}: PNG больше {MAX_IMAGE_BYTES // 1024} КБ ({len(blob)})")
    return blob


def main() -> None:
    parser = argparse.ArgumentParser(description="Сид косметики из лаунчера v2")
    parser.add_argument("--src", default=r"C:\LLM\Development\launcher_v2\static",
                        help="Каталог static лаунчера v2")
    args = parser.parse_args()

    # Текущий каталог (если есть) — чтобы не затирать ручные правки.
    items = []
    if os.path.exists(COSMETICS_FILE):
        with open(COSMETICS_FILE, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        items = data.get("items") if isinstance(data, dict) else []
        if not isinstance(items, list):
            items = []
    existing = {item.get("id") for item in items}

    os.makedirs(COSMETICS_DIR, exist_ok=True)
    added = 0
    for item_id, kind, title, price, rel in ITEMS:
        if item_id in existing:
            continue
        src = os.path.join(args.src, *rel.split("/"))
        if not os.path.exists(src):
            raise SystemExit(f"Нет картинки: {src}")
        blob = _to_png(src)
        with open(os.path.join(COSMETICS_DIR, f"{item_id}.png"), "wb") as handle:
            handle.write(blob)
        items.append({
            "id": item_id,
            "kind": kind,
            "title": title,
            "price": price,
            "rarity": _rarity(price),
            "image": f"{item_id}.png",
            "created": int(time.time()),
            "updated": int(time.time()),
        })
        added += 1

    os.makedirs(os.path.dirname(COSMETICS_FILE), exist_ok=True)
    tmp = COSMETICS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump({"items": items}, handle, ensure_ascii=False, indent=1)
    os.replace(tmp, COSMETICS_FILE)
    print(f"Добавлено: {added}, всего в каталоге: {len(items)}")


if __name__ == "__main__":
    main()