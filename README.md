<div align="center">
  <img src="logo.png" alt="FenixCraft Logo" width="120" />
  <h1>🦅 FenixCraft Launcher</h1>
  <p><b>Официальный кроссплатформенный лаунчер игрового проекта FenixCraft</b></p>

  ![Tauri](https://img.shields.io/badge/Tauri_v2-24C8D5?style=for-the-badge&logo=tauri&logoColor=white)
  ![Rust](https://img.shields.io/badge/Rust-black?style=for-the-badge&logo=rust&logoColor=white)
  ![Platform](https://img.shields.io/badge/platform-Windows%20%7C%20Linux%20%7C%20macOS-blue?style=for-the-badge)
</div>

---

## 📌 О проекте

**FenixCraft Launcher** — лаунчер Minecraft на **Tauri v2** и **Rust**. Он скачивает клиент и Java, синхронизирует файлы сборок с сервером проекта и запускает установленные сборки без интернета.

## ✨ Возможности

* 🎮 **Сборки:** Vanilla 26.3, NeoForge 1.21.1 и NeoForge 26.2 с автоматической установкой, а также варианты с Iris и Sodium для шейдеров. Список хранится в `src-tauri/core/src/config.rs` и `src/builds.js`, тест проверяет, что они совпадают. Если основной сервер NeoForge недоступен, используется зеркало.
* 📁 **Папка игры:** по умолчанию `%APPDATA%\.fenixcraft`, её можно сменить в настройках перед скачиванием. Конфиг лаунчера всегда остаётся в папке по умолчанию.
* 🧍 **Персонаж:** 3D-модель со скином игрока (skinview3d, лежит в `src/vendor`), анимации и загрузка своего скина PNG 64×64.
* 🗂️ **Отдельные папки:** у каждой сборки свои моды, настройки и миры в `instances/<сборка>`, поэтому моды разных загрузчиков не конфликтуют. Версии, библиотеки, ресурсы и Java общие и скачиваются один раз. При первом запуске новой версии миры, скриншоты, ресурс-паки и шейдеры из общей папки переносятся в выбранную сборку.
* 📴 **Работа без сети:** ванильная версия после первой полной загрузки запускается без интернета. Если файлов не хватает, лаунчер объясняет, что нужно докачать. Сборкам с модами нужен сервер сборок: без него лаунчер показывает «Технические работы».
* 🔒 **Проверка файлов:** каждый скачанный файл сверяется по SHA-1 или SHA-256 и заменяет старый только после проверки. Пути из внешних данных не могут выйти за папку игры.
* ☕ **Java:** подходящая Java находится на компьютере или скачивается с Adoptium с проверкой контрольной суммы.
* 👤 **Профиль:** «Пиратка» — ник применяется сразу. «Лицензия» — вход через Microsoft по коду, игра получает настоящую сессию.
* 🔄 **Обновления:** проверка через GitHub Releases; установщик скачивается только из релизов этого репозитория.
* 🌐 **Сервисы проекта:** статус серверов, новости ВКонтакте с сохранением на случай отсутствия сети, индикатор стрима на Twitch, магазин.
* 🛠️ **Диагностика:** консоль с выводом игры, полная проверка ресурсов, сохранение журнала, понятные сообщения об ошибках.

## 🏗️ Стек

* **Приложение:** Rust, Tauri v2
* **Логика лаунчера:** крейт `fenix-core` без зависимости от Tauri, что позволяет тестировать её отдельно
* **Интерфейс:** HTML, JavaScript (ES-модули), Tailwind CSS, собранный локально
* **Бекенд:** Python, FastAPI

## 🚀 Разработка

Нужны [Rust](https://rustup.rs) и Node.js 20+. На Linux дополнительно:

```bash
sudo apt-get install -y libwebkit2gtk-4.1-dev libappindicator3-dev librsvg2-dev patchelf libasound2-dev libssl-dev libdbus-1-dev
```

```bash
git clone https://github.com/BloodRayT/launcher.git
cd launcher
npm ci
```

```bash
npm run tauri dev
```

Сборка установщиков под текущую ОС:

```bash
npm run tauri build
```

### Проверки

Те же проверки выполняет CI на каждый pull request.

```bash
npm test
npm run check:versions
```

```bash
cd src-tauri && cargo fmt --all --check && cargo clippy --workspace --all-targets -- -D warnings && cargo test -p fenix-core
```

```bash
cd backend && pip install -r requirements-dev.txt && python -m pytest tests
```

Проверка на настоящих серверах Mojang с запуском игры. Она откроет окно Minecraft:

```bash
cd src-tauri && cargo run -p fenix-core --example smoke_launch -- /путь/к/пустой/папке 26.3-vanilla 45
```

### Выпуск версии

Версия указывается в `package.json`, `src-tauri/Cargo.toml` и `src-tauri/tauri.conf.json` и должна совпадать с git-тегом `vX.Y.Z`. Иначе сборка релиза остановится. Релиз создаётся черновиком, чтобы перед публикацией можно было дописать описание изменений.

## 🖥️ Бекенд

Настройки передаются через переменные окружения, образец находится в `backend/.env.example`. Файлы сборок проверяются по контрольным суммам SHA-256 из манифеста.

Если бекенд недоступен, лаунчер работает автономно: ванильные версии запускаются как обычно, а сборки с модами показывают «Технические работы» и не запускаются, чтобы игрок не попал на сервер с устаревшими файлами. Если для сборки на бекенде просто нет файлов (ответ 404), она запускается.

Сейчас сайт работает только по HTTP. Контрольная сумма приходит тем же незащищённым каналом, что и файл, поэтому защищает от повреждения при загрузке, но не от подмены в сети. Когда появится HTTPS, смените `BASE_PUBLIC_URL` и адрес по умолчанию в `src-tauri/core/src/config.rs`.

Новости и статус стрима идут через бекенд, поэтому токены VK и Twitch хранятся только на сервере.

### Установка на Ubuntu 24

Скрипт ставит Docker, запускает бекенд в `/opt/fenixcraft` и подключает адрес `/api/launcher/` к веб-серверу, который уже отдаёт сайт из `/var/www/html` (Apache или nginx). Сам сайт не меняется.

```bash
curl -fsSL https://raw.githubusercontent.com/BloodRayT/launcher/main/backend/deploy/install.sh | sudo bash
```

Файлы сборки кладутся в `/opt/fenixcraft/backend/storage/<сборка>/` (`mods`, `shaderpacks`, `resourcepacks`, `config`, `options.txt`), перезапуск не нужен. Для `1.21.1-iris-neoforge` и `26.2-iris-neoforge` нужны Sodium и Iris в версиях для своей версии NeoForge. Если папки сборки на сервере нет, лаунчер сам ставит Sodium и Iris с Modrinth. Порт 8000 открыт только для веб-сервера на этом же сервере.

## 🔑 Вход через Microsoft

1. Зарегистрируйте приложение на [портале Azure](https://portal.azure.com): App registrations → New registration, тип учётных записей «Personal Microsoft accounts only». В разделе Authentication включите «Allow public client flows». Секрет приложения не нужен.
2. Подайте заявку на доступ к Minecraft API: [aka.ms/mce-reviewappid](https://aka.ms/mce-reviewappid). Пока её не одобрят, сервис отвечает ошибкой 403 и лаунчер сообщит об этом игроку.
3. Добавьте Client ID в переменную репозитория `FENIX_MS_CLIENT_ID` на GitHub (Settings → Secrets and variables → Actions → Variables). Для локальной сборки задайте переменную окружения с тем же именем.

Refresh-токен хранится в системном хранилище (на Windows — Диспетчер учётных данных), токен Minecraft только в памяти.

## 📂 Структура

```text
launcher/
├── .github/workflows/      # ci.yml (тесты/lint), release.yml (сборка по тегу vX.Y.Z)
├── backend/                # Сервер сборок (FastAPI)
│   ├── app.py              #   /api/launcher: health, news, twitch, servers, manifest/<профиль>, files
│   ├── feeds.py            #   Новости VK и статус Twitch (токены только на сервере)
│   ├── skins.py            #   Каталог скинов Ely.by
│   ├── updates.py          #   Зеркалирование установщика лаунчера из GitHub Releases
│   ├── deploy/             #   install.sh (Ubuntu 24 + Docker), sync_downloads.py
│   ├── storage/<сборка>/   #   Файлы сборок: mods, shaderpacks, resourcepacks, config, options.txt
│   └── tests/              #   pytest
├── scripts/check-versions.mjs  # Совпадение версий в 3 файлах + заголовок RELEASE_NOTES.md
├── src/                    # Интерфейс (HTML + ES-модули, без сборки, кроме Tailwind)
│   ├── index.html          #   Одна страница: Главная/Магазин/Настройки/FAQ/Консоль
│   ├── renderer.js         #   Главный контроллер: вкладки, профиль, запуск игры, новости, серверы
│   ├── builds.js           #   Список сборок (id обязан совпадать с PROFILES в config.rs)
│   ├── core.js             #   Обёртка invoke() к Tauri + заглушки для браузерного превью
│   ├── servers.js          #   Серверы проекта, автозаход (версию берёт из описания сервера)
│   ├── versions.js         #   Выпадающий список «Любая версия» (своя версия Майнкрафта)
│   ├── ely-account.js      #   Вход Ely.by (логин/пароль)
│   ├── skin.js / skin-catalog*.js / avatar.js  # 3D-персонаж и выбор скина
│   ├── launch-options.js   #   Аргументы JVM/игры в настройках
│   ├── shop.js / news.js / modal.js / updates.js / console.js / storage.js / utils.js
│   ├── wallpaper.js        #   Живой фон (background.mp4), embers.js, motion.js, hero-video.js
│   ├── styles/input.css    #   Токены темы и весь CSS; tailwind.css собирается из него
│   ├── fonts/, vendor/     #   Локальные шрифты и skinview3d (CSP запрещает внешние скрипты)
│   └── banners/, background.jpg/.mp4, logo.webp
├── src-tauri/
│   ├── src/main.rs         #   Окно, регистрация команд Tauri, запуск игры, автообновление
│   ├── src/accounts.rs     #   Команды аккаунтов: Microsoft (device code), Ely.by, офлайн
│   ├── src/feeds.rs        #   Команды новостей/серверов/Twitch для интерфейса
│   ├── src/skins.rs        #   Команды скинов
│   ├── core/               # Крейт fenix-core (без Tauri, тестируется отдельно)
│   │   └── src/
│   │       ├── config.rs       # Конфиг, список сборок PROFILES, миграция старых настроек
│   │       ├── microsoft.rs    # Microsoft device code → Xbox → Minecraft token/профиль
│   │       ├── ely.rs          # Ely.by + authlib-injector для серверов с Ely
│   │       ├── launch.rs       # Сборка командной строки Java, автозаход на сервер
│   │       ├── instances.rs    # Отдельные папки сборок instances/<профиль>
│   │       ├── download.rs / assets.rs / libraries.rs / versions.rs / java.rs
│   │       ├── neoforge.rs / mods.rs / backend_sync.rs  # Загрузчики и синхронизация модов с бекенда
│   │       ├── news.rs / ping.rs / updater.rs / network.rs
│   │       ├── safety.rs       # Пути из внешних данных не выходят за папку игры
│   │       ├── errors.rs / reporter.rs / skin_loader.rs
│   │       └── lib.rs          # Карта модулей крейта
│   ├── installer/installer.nsi
│   ├── Cargo.toml          # Версия пакета (третья копия версии, см. check-versions)
│   └── tauri.conf.json     # Версия, окно 1344×756 без рамок, CSP
├── tests/                  # JS-тесты интерфейса (node --test)
├── package.json            # Версия (первая копия), скрипты сборки
├── RELEASE_NOTES.md        # Записи по версиям; верхний заголовок обязан совпадать с версией
└── update.md               # Журнал изменений по версиям (что сделано в каждой)
```

### Как всё связано

* **Версии** дублируются в `package.json`, `src-tauri/Cargo.toml`, `src-tauri/tauri.conf.json` (+ git-тег `vX.Y.Z`) и в верхнем заголовке `RELEASE_NOTES.md`. Проверяет `npm run check:versions` и CI.
* **Сборки:** id сборок в `src/builds.js` должны совпадать с `PROFILES` в `src-tauri/core/src/config.rs` (проверяет JS-тест). Файлы подкачиваются с бекенда по `/api/launcher/manifest/<id>` (SHA-256), чужие моды удаляются (`enforce_mods`).
* **Данные игрока:** `%APPDATA%\.fenixcraft` (конфиг всегда там) или выбранная папка игры; сборки — `instances/<профиль>` со своими модами/мирами, версии/библиотеки/Java общие.
* **Аккаунты:** три типа — «Пиратка» (офлайн, ник сразу), «Ely.by» (логин/пароль, authlib-injector), «Лицензия» (Microsoft device code, refresh-токен в OS keyring, игровой токен только в памяти). Тип хранится в конфиге (`accountType`, `msUuid`, `elyUuid`); токены на диск не пишутся.
* **Автозаход на сервер:** версия сервера берётся из его описания (напр. «NeoForge • 1.21.1»); если версия не совпала со сборкой — автозаход пропускается с предупреждением, чтобы не было «устаревшего клиента».
* **Сервер проекта** (`play.fenixcraft.ru`, NeoForge 1.21.1) принимает все три типа входа через серверный мод MixAuth (`mixauth-1.21.1-1.3.3-ely.1.jar`): пиратку, лицензию (проверка Mojang `hasJoined`) и Ely.by.
* **Безопасность:** CSP `script-src 'self'`, все файлы проверяются по хэшу до замены, установщик обновлений — только из релизов этого репозитория (SHA-256 приходит из Rust, не из UI).

## 🤝 Сообщество и контакты

* Официальный сайт: [fenixcraft.ru](http://fenixcraft.ru)
* Сообщество ВКонтакте: [vk.ru/fenixcraft](https://vk.ru/fenixcraft)
* Twitch: [twitch.tv/bloodrayt](https://www.twitch.tv/bloodrayt)
* IP сервера: `play.fenixcraft.ru:25565`
