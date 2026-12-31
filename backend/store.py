"""SQLite-хранилище админ-панели и серверной экономики FenixCraft.

База лежит на записываемом томе `data/` (контейнер read_only, кроме /app/data
и /tmp), поэтому переживает пересборку контейнера. Каждая операция открывает
своё соединение: FastAPI выполняет синхронные эндпоинты в пуле потоков, а WAL
и busy_timeout справляются с одновременными читателями и писателем.
"""
import json
import os
import sqlite3
import time

BASE_DIR = os.path.dirname(__file__)
# Путь к базе можно переопределить (тесты подставляют временный файл).
DB_PATH = os.getenv("ADMIN_DB", os.path.join(BASE_DIR, "data", "admin.db"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS players(
  ely_id TEXT PRIMARY KEY,
  username TEXT NOT NULL DEFAULT '',
  -- "ely" — аккаунт Ely.by (JWT проверяется), "offline" — пиратка (ник+UUID).
  account TEXT NOT NULL DEFAULT 'ely',
  -- Уникальный ID установки лаунчера v2 (генерирует клиент при регистрации).
  launcher_id TEXT NOT NULL DEFAULT '',
  first_seen INTEGER NOT NULL,
  last_seen INTEGER NOT NULL,
  launcher_version TEXT NOT NULL DEFAULT '',
  last_ip TEXT NOT NULL DEFAULT '',
  coins INTEGER NOT NULL DEFAULT 0,
  banned INTEGER NOT NULL DEFAULT 0,
  ban_reason TEXT NOT NULL DEFAULT '',
  -- 0 — бессрочный бан; иначе unix-время окончания.
  ban_expires INTEGER NOT NULL DEFAULT 0,
  roles TEXT NOT NULL DEFAULT '[]'
);
-- Один ряд на игрока и день: из него считаются DAU/WAU/MAU и приток новых.
CREATE TABLE IF NOT EXISTS player_visits(
  ely_id TEXT NOT NULL,
  day TEXT NOT NULL,
  PRIMARY KEY (ely_id, day)
);
CREATE TABLE IF NOT EXISTS transactions(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ely_id TEXT NOT NULL,
  kind TEXT NOT NULL,
  amount INTEGER NOT NULL DEFAULT 0,
  reason TEXT NOT NULL DEFAULT '',
  actor TEXT NOT NULL DEFAULT '',
  created INTEGER NOT NULL,
  meta TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS inventory(
  ely_id TEXT NOT NULL,
  item_key TEXT NOT NULL,
  qty INTEGER NOT NULL DEFAULT 0,
  updated INTEGER NOT NULL,
  PRIMARY KEY (ely_id, item_key)
);
CREATE TABLE IF NOT EXISTS promo_codes(
  code TEXT PRIMARY KEY,
  reward_kind TEXT NOT NULL DEFAULT 'coins',
  reward_amount INTEGER NOT NULL DEFAULT 0,
  item_key TEXT NOT NULL DEFAULT '',
  max_uses INTEGER NOT NULL DEFAULT 0,
  uses INTEGER NOT NULL DEFAULT 0,
  per_account INTEGER NOT NULL DEFAULT 1,
  expires INTEGER NOT NULL DEFAULT 0,
  active INTEGER NOT NULL DEFAULT 1,
  created INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS promo_usage(
  code TEXT NOT NULL,
  ely_id TEXT NOT NULL,
  created INTEGER NOT NULL,
  PRIMARY KEY (code, ely_id)
);
CREATE TABLE IF NOT EXISTS notices(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  scope TEXT NOT NULL DEFAULT 'all',
  message TEXT NOT NULL,
  expires INTEGER NOT NULL DEFAULT 0,
  created INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS news(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT NOT NULL DEFAULT 'launcher',
  title TEXT NOT NULL,
  text TEXT NOT NULL,
  created INTEGER NOT NULL,
  updated INTEGER NOT NULL,
  -- Баннер-картинка новости (файл в data/news/); пусто — стандартная картинка.
  image TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS feedback(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ely_id TEXT NOT NULL DEFAULT '',
  username TEXT NOT NULL DEFAULT '',
  launcher_id TEXT NOT NULL DEFAULT '',
  kind TEXT NOT NULL DEFAULT 'other',
  text TEXT NOT NULL,
  contact TEXT NOT NULL DEFAULT '',
  created INTEGER NOT NULL,
  done INTEGER NOT NULL DEFAULT 0,
  reply TEXT NOT NULL DEFAULT ''
);
-- Ивенты: карточка с картинкой (файл в data/events/), текстом и призом.
-- prize_item — ID предмета Minecraft для выдачи на игровом сервере (пусто =
-- только монеты); выдача предмета ставится в очередь для моста на VDS.
CREATE TABLE IF NOT EXISTS events(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  title TEXT NOT NULL,
  subtitle TEXT NOT NULL DEFAULT '',
  text TEXT NOT NULL DEFAULT '',
  image TEXT NOT NULL DEFAULT '',
  prize_coins INTEGER NOT NULL DEFAULT 0,
  prize_item TEXT NOT NULL DEFAULT '',
  prize_qty INTEGER NOT NULL DEFAULT 1,
  active INTEGER NOT NULL DEFAULT 1,
  created INTEGER NOT NULL,
  updated INTEGER NOT NULL
);
-- Участие в ивентах: joined — активное участие (leave не стирает запись,
-- чтобы история призов оставалась), granted — приз выдан админом,
-- item_given — предмет доставлен мостом на игровому сервере.
CREATE TABLE IF NOT EXISTS event_joins(
  event_id INTEGER NOT NULL,
  ely_id TEXT NOT NULL,
  username TEXT NOT NULL DEFAULT '',
  joined INTEGER NOT NULL DEFAULT 0,
  granted INTEGER NOT NULL DEFAULT 0,
  coins_given INTEGER NOT NULL DEFAULT 0,
  item_given INTEGER NOT NULL DEFAULT 0,
  created INTEGER NOT NULL,
  PRIMARY KEY (event_id, ely_id)
);
-- Дополнительные администраторы панели (главный — пароль из ADMIN_PASSWORD_FILE,
-- здесь только выданные доверенным людям учётки).
CREATE TABLE IF NOT EXISTS admin_users(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  login TEXT UNIQUE NOT NULL,
  pass_hash TEXT NOT NULL,
  active INTEGER NOT NULL DEFAULT 1,
  created INTEGER NOT NULL
);
-- Серверные сессии: токен хранится хэшем, subject = 'master' или 'u<id>'.
-- Смена пароля / отключение / удаление учётки гасят её сессии (сверка при запросе).
CREATE TABLE IF NOT EXISTS admin_sessions(
  token_hash TEXT PRIMARY KEY,
  subject TEXT NOT NULL,
  pass_hash TEXT NOT NULL DEFAULT '',
  master_sig TEXT NOT NULL DEFAULT '',
  created INTEGER NOT NULL,
  expires INTEGER NOT NULL
);
-- Установки лаунчера: уникальный launcher-ID вместе с информацией о ПК, IP
-- и ником игрока. Админка может банить конкретную установку по id или все
-- установки по нику; бан зеркалится в players, чтобы блокировка действовала везде.
CREATE TABLE IF NOT EXISTS launchers(
  launcher_id TEXT PRIMARY KEY,
  ely_id TEXT NOT NULL DEFAULT '',
  username TEXT NOT NULL DEFAULT '',
  ip TEXT NOT NULL DEFAULT '',
  pc TEXT NOT NULL DEFAULT '',
  version TEXT NOT NULL DEFAULT '',
  first_seen INTEGER NOT NULL,
  last_seen INTEGER NOT NULL,
  banned INTEGER NOT NULL DEFAULT 0,
  ban_reason TEXT NOT NULL DEFAULT '',
  ban_expires INTEGER NOT NULL DEFAULT 0
);
-- Одноразовые ссылки сброса пароля доп. администраторов: токен хранится хэшем,
-- живёт RESET_TOKEN_TTL_SECONDS, используется один раз (used=1).
CREATE TABLE IF NOT EXISTS admin_reset_tokens(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL,
  token_hash TEXT UNIQUE NOT NULL,
  created INTEGER NOT NULL,
  expires INTEGER NOT NULL,
  used INTEGER NOT NULL DEFAULT 0
);
-- Журнал безопасности: неудачные и успешные входы в админ-панель, срабатывания
-- лимитов, сбросы паролей. Хранятся последние N записей (старые удаляются).
CREATE TABLE IF NOT EXISTS security_events(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts INTEGER NOT NULL,
  address TEXT NOT NULL DEFAULT '',
  event TEXT NOT NULL,
  detail TEXT NOT NULL DEFAULT ''
);
-- Социалка: друзья и блокировка (по строке на направление).
CREATE TABLE IF NOT EXISTS friends(
  ely_id TEXT NOT NULL,
  friend_id TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending',
  created INTEGER NOT NULL,
  PRIMARY KEY (ely_id, friend_id)
);
CREATE TABLE IF NOT EXISTS blocks(
  ely_id TEXT NOT NULL,
  blocked_id TEXT NOT NULL,
  created INTEGER NOT NULL,
  PRIMARY KEY (ely_id, blocked_id)
);
-- Кланы: tag — префикс в чате, на табличке и в лаунчере.
CREATE TABLE IF NOT EXISTS clans(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL UNIQUE,
  tag TEXT NOT NULL UNIQUE,
  leader_id TEXT NOT NULL,
  created INTEGER NOT NULL
);
-- rank: 0 — боец, 1 — куратор (приглашает/кикает); глава — clans.leader_id.
CREATE TABLE IF NOT EXISTS clan_members(
  clan_id INTEGER NOT NULL,
  ely_id TEXT NOT NULL,
  username TEXT NOT NULL DEFAULT '',
  rank INTEGER NOT NULL DEFAULT 0,
  joined INTEGER NOT NULL,
  PRIMARY KEY (clan_id, ely_id)
);
CREATE TABLE IF NOT EXISTS clan_invites(
  clan_id INTEGER NOT NULL,
  ely_id TEXT NOT NULL,
  created INTEGER NOT NULL,
  PRIMARY KEY (clan_id, ely_id)
);
-- Чат: room "all" — общий, "clan" — только своим кланом (clan_id).
CREATE TABLE IF NOT EXISTS chat_messages(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  room TEXT NOT NULL DEFAULT 'all',
  clan_id INTEGER NOT NULL DEFAULT 0,
  ely_id TEXT NOT NULL,
  username TEXT NOT NULL DEFAULT '',
  tag TEXT NOT NULL DEFAULT '',
  text TEXT NOT NULL,
  created INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_chat_room ON chat_messages(room, clan_id, id);
CREATE INDEX IF NOT EXISTS idx_visits_day ON player_visits(day);
CREATE INDEX IF NOT EXISTS idx_tx_player ON transactions(ely_id, id);
CREATE INDEX IF NOT EXISTS idx_players_last_seen ON players(last_seen);
CREATE INDEX IF NOT EXISTS idx_launchers_username ON launchers(username);
CREATE INDEX IF NOT EXISTS idx_launchers_ely ON launchers(ely_id);
"""


def now() -> int:
    return int(time.time())


def today() -> str:
    return time.strftime("%Y-%m-%d", time.gmtime())


def day_start(days_ago: int = 0) -> int:
    """Начало UTC-дня `days_ago` дней назад в unix-времени."""
    import datetime

    day = datetime.datetime.now(datetime.timezone.utc).date() - datetime.timedelta(days=days_ago)
    return int(datetime.datetime(day.year, day.month, day.day, tzinfo=datetime.timezone.utc).timestamp())


def connect() -> sqlite3.Connection:
    directory = os.path.dirname(DB_PATH)
    if directory:
        os.makedirs(directory, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def init() -> None:
    with connect() as conn:
        conn.executescript(SCHEMA)
        # Миграции для баз, созданных раньше: добавляем отсутствующие столбцы.
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(players)")}
        if "account" not in columns:
            conn.execute("ALTER TABLE players ADD COLUMN account TEXT NOT NULL DEFAULT 'ely'")
        if "launcher_id" not in columns:
            conn.execute("ALTER TABLE players ADD COLUMN launcher_id TEXT NOT NULL DEFAULT ''")
        if "ban_expires" not in columns:
            conn.execute("ALTER TABLE players ADD COLUMN ban_expires INTEGER NOT NULL DEFAULT 0")
        fb_columns = {row["name"] for row in conn.execute("PRAGMA table_info(feedback)")}
        if "launcher_id" not in fb_columns:
            conn.execute("ALTER TABLE feedback ADD COLUMN launcher_id TEXT NOT NULL DEFAULT ''")
        news_columns = {row["name"] for row in conn.execute("PRAGMA table_info(news)")}
        if "image" not in news_columns:
            conn.execute("ALTER TABLE news ADD COLUMN image TEXT NOT NULL DEFAULT ''")


def get_player(conn: sqlite3.Connection, ely_id: str) -> dict | None:
    row = conn.execute("SELECT * FROM players WHERE ely_id = ?", (ely_id,)).fetchone()
    return dict(row) if row else None


def player_by_name(conn: sqlite3.Connection, username: str) -> dict | None:
    row = conn.execute(
        "SELECT * FROM players WHERE username = ? COLLATE NOCASE ORDER BY last_seen DESC LIMIT 1",
        (username.strip(),),
    ).fetchone()
    return dict(row) if row else None


def upsert_player(conn: sqlite3.Connection, ely_id: str, username: str,
                  version: str = "", ip: str = "", visit: bool = True,
                  account: str = "ely", launcher_id: str = "") -> dict:
    """Создать или обновить игрока при входе/пинге лаунчера."""
    ts = now()
    conn.execute(
        """INSERT INTO players(ely_id, username, account, launcher_id, first_seen, last_seen,
                               launcher_version, last_ip)
           VALUES(?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(ely_id) DO UPDATE SET
             username = excluded.username,
             account = excluded.account,
             launcher_id = CASE WHEN excluded.launcher_id != '' THEN excluded.launcher_id
                                ELSE players.launcher_id END,
             last_seen = excluded.last_seen,
             launcher_version = CASE WHEN excluded.launcher_version != ''
                                     THEN excluded.launcher_version
                                     ELSE players.launcher_version END,
             last_ip = CASE WHEN excluded.last_ip != '' THEN excluded.last_ip ELSE players.last_ip END""",
        (ely_id, username.strip()[:32], account, launcher_id.strip()[:64], ts, ts,
         version.strip()[:32], ip[:64]),
    )
    if visit:
        conn.execute(
            "INSERT OR IGNORE INTO player_visits(ely_id, day) VALUES(?, ?)", (ely_id, today())
        )
    return get_player(conn, ely_id) or {}


def add_transaction(conn: sqlite3.Connection, ely_id: str, kind: str, amount: int,
                    reason: str = "", actor: str = "system", meta: dict | None = None) -> int:
    cur = conn.execute(
        "INSERT INTO transactions(ely_id, kind, amount, reason, actor, created, meta) VALUES(?,?,?,?,?,?,?)",
        (ely_id, kind, int(amount), reason[:300], actor[:64], now(),
         json.dumps(meta or {}, ensure_ascii=False)),
    )
    return int(cur.lastrowid or 0)


def adjust_coins(conn: sqlite3.Connection, ely_id: str, delta: int, kind: str,
                 reason: str = "", actor: str = "system", meta: dict | None = None) -> int:
    """Начислить/списать монеты одной транзакцией; баланс не уходит ниже нуля."""
    player = get_player(conn, ely_id)
    if player is None:
        raise LookupError(f"Игрок {ely_id} не найден.")
    delta = int(delta)
    if delta < 0 and player["coins"] < -delta:
        raise ValueError("Недостаточно монет на балансе.")
    if delta < 0:
        conn.execute("UPDATE players SET coins = coins - ? WHERE ely_id = ?", (-delta, ely_id))
    elif delta > 0:
        conn.execute("UPDATE players SET coins = coins + ? WHERE ely_id = ?", (delta, ely_id))
    add_transaction(conn, ely_id, kind, delta, reason, actor, meta)
    return get_player(conn, ely_id)["coins"]


def add_item(conn: sqlite3.Connection, ely_id: str, item_key: str, qty: int = 1,
             reason: str = "", actor: str = "system") -> None:
    conn.execute(
        """INSERT INTO inventory(ely_id, item_key, qty, updated) VALUES(?,?,?,?)
           ON CONFLICT(ely_id, item_key) DO UPDATE SET
             qty = inventory.qty + excluded.qty, updated = excluded.updated""",
        (ely_id, item_key[:96], max(1, int(qty)), now()),
    )
    if reason:
        add_transaction(conn, ely_id, "item", max(1, int(qty)), reason, actor, {"item": item_key})


def player_row(conn: sqlite3.Connection, row: sqlite3.Row) -> dict:
    """Ряд игрока для ответа API: роли списком, без лишних полей."""
    data = dict(row)
    try:
        data["roles"] = json.loads(data.get("roles") or "[]")
    except ValueError:
        data["roles"] = []
    if not data.get("banned"):
        data.pop("ban_reason", None)
    return data


def ban_active(player: dict) -> bool:
    """Бан действует: banned=1 и (бессрочный или срок ещё не истёк)."""
    if not player.get("banned"):
        return False
    expires = int(player.get("ban_expires") or 0)
    return expires == 0 or expires > now()


def ban_expired_at(hours: int, banned: bool) -> int:
    """Unix-время окончания бана: 0 — бессрочный (или снятие бана)."""
    return now() + hours * 3600 if banned and hours else 0


def upsert_launcher(conn: sqlite3.Connection, launcher_id: str, ely_id: str, username: str,
                    ip: str = "", pc: str = "", version: str = "") -> None:
    """Записать визит установки: id, аккаунт, ник, IP, данные ПК, версия."""
    ts = now()
    conn.execute(
        """INSERT INTO launchers(launcher_id, ely_id, username, ip, pc, version,
                                 first_seen, last_seen)
           VALUES(?,?,?,?,?,?,?,?)
           ON CONFLICT(launcher_id) DO UPDATE SET
             ely_id = excluded.ely_id, username = excluded.username,
             ip = excluded.ip, pc = excluded.pc, version = excluded.version,
             last_seen = excluded.last_seen""",
        (launcher_id, ely_id, username[:32], ip, pc[:200], version[:32], ts, ts),
    )


def launcher_ban_active(row: dict) -> bool:
    """Бан установки действует: banned=1 и (бессрочный или срок не истёк)."""
    if not row.get("banned"):
        return False
    expires = int(row.get("ban_expires") or 0)
    return expires == 0 or expires > now()


def sweep_expired_launcher_bans(conn: sqlite3.Connection) -> None:
    """Снять истёкшие баны установок (вызывается вместе с банами игроков)."""
    conn.execute(
        "UPDATE launchers SET banned = 0, ban_reason = '', ban_expires = 0 "
        "WHERE banned = 1 AND ban_expires > 0 AND ban_expires <= ?",
        (now(),),
    )