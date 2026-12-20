//! Пользовательские темы лаунчера: JSON-файлы в `<game_dir>/themes/<id>.json`.
use fenix_core::config::{config_path, game_dir, load_config};
use fenix_core::download::{read_limited, write_atomic};
use serde_json::{json, Map, Value};
use sha2::{Digest, Sha256};
use std::collections::BTreeSet;
use std::fs;
use std::path::{Path, PathBuf};
use std::time::Duration;

const MAX_THEME_BYTES: usize = 9 * 1024 * 1024;
const MAX_ADMIN_RESPONSE_BYTES: usize = 1024 * 1024;
const MAX_THEMES_INDEX_BYTES: usize = 2 * 1024 * 1024;
// Список тем, скачанных с сервера: по нему же убираются темы, удалённые на сервере.
const REMOTE_MANIFEST: &str = ".remote.json";

fn valid_theme_id(id: &str) -> bool {
    (2..=48).contains(&id.len())
        && id
            .bytes()
            .all(|byte| byte.is_ascii_lowercase() || byte.is_ascii_digit() || byte == b'-')
        && (id.as_bytes()[0].is_ascii_lowercase() || id.as_bytes()[0].is_ascii_digit())
}

fn themes_dir() -> PathBuf {
    game_dir().join("themes")
}

fn write_theme_in(dir: &Path, theme: &Value) -> Result<Value, String> {
    let Some(object) = theme.as_object() else {
        return Err("Файл темы должен содержать JSON-объект.".to_string());
    };
    let id = object.get("id").and_then(Value::as_str).unwrap_or("");
    if !valid_theme_id(id) {
        return Err("Некорректный идентификатор темы.".to_string());
    }
    let bytes =
        serde_json::to_vec(theme).map_err(|err| format!("Не удалось подготовить тему: {err}"))?;
    if bytes.len() > MAX_THEME_BYTES {
        return Err("Тема слишком большая: уменьшите размер изображений.".to_string());
    }
    fs::create_dir_all(dir).map_err(|err| format!("Не удалось создать папку тем: {err}"))?;
    write_atomic(&dir.join(format!("{id}.json")), &bytes)
        .map_err(|err| format!("Не удалось сохранить тему: {err}"))?;
    Ok(theme.clone())
}

fn list_themes_in(dir: &Path) -> Result<Vec<Value>, String> {
    let entries = match fs::read_dir(dir) {
        Ok(entries) => entries,
        Err(err) if err.kind() == std::io::ErrorKind::NotFound => return Ok(Vec::new()),
        Err(err) => return Err(format!("Не удалось прочитать папку тем: {err}")),
    };
    let mut names: Vec<(String, PathBuf)> = Vec::new();
    for entry in entries.flatten() {
        let path = entry.path();
        if path.extension().and_then(|ext| ext.to_str()) != Some("json") {
            continue;
        }
        let Some(stem) = path.file_stem().and_then(|stem| stem.to_str()) else {
            continue;
        };
        if valid_theme_id(stem) {
            names.push((stem.to_string(), path));
        }
    }
    names.sort_by(|a, b| a.0.cmp(&b.0));
    let mut themes = Vec::new();
    for (id, path) in names {
        let Ok(bytes) = fs::read(&path) else {
            continue;
        };
        if bytes.len() > MAX_THEME_BYTES {
            continue;
        }
        let Ok(mut value) = serde_json::from_slice::<Value>(&bytes) else {
            continue;
        };
        let Some(object) = value.as_object_mut() else {
            continue;
        };
        // Идентификатор всегда берётся из имени файла, а не из содержимого.
        object.insert("id".to_string(), Value::String(id));
        themes.push(value);
    }
    Ok(themes)
}

fn delete_theme_in(dir: &Path, id: &str) -> Result<(), String> {
    if !valid_theme_id(id) {
        return Err("Некорректный идентификатор темы.".to_string());
    }
    match fs::remove_file(dir.join(format!("{id}.json"))) {
        Ok(()) => Ok(()),
        Err(err) if err.kind() == std::io::ErrorKind::NotFound => Ok(()),
        Err(err) => Err(format!("Не удалось удалить тему: {err}")),
    }
}

#[tauri::command]
pub fn list_custom_themes() -> Result<Vec<Value>, String> {
    list_themes_in(&themes_dir())
}

#[tauri::command]
pub fn save_custom_theme(theme: Value) -> Result<Value, String> {
    write_theme_in(&themes_dir(), &theme)
}

#[tauri::command]
pub fn delete_custom_theme(id: String) -> Result<(), String> {
    delete_theme_in(&themes_dir(), &id)
}

fn backend_base() -> String {
    load_config(&config_path(&game_dir())).backend_url
}

async fn get_backend(endpoint: &str, max_bytes: usize) -> Result<Vec<u8>, String> {
    let client = reqwest::Client::builder()
        .timeout(Duration::from_secs(45))
        .build()
        .map_err(|err| format!("Не удалось создать HTTP-клиент: {err}"))?;
    let url = format!("{}/{}", backend_base().trim_end_matches('/'), endpoint);
    let response = client
        .get(&url)
        .send()
        .await
        .map_err(|err| format!("Не удалось связаться с сервером: {err}"))?;
    let status = response.status();
    let body = read_limited(response, max_bytes)
        .await
        .map_err(|err| format!("Сервер вернул слишком большой ответ: {err}"))?;
    if !status.is_success() {
        let value: Value = serde_json::from_slice(&body).unwrap_or(Value::Null);
        let detail = value
            .get("detail")
            .and_then(Value::as_str)
            .unwrap_or("Сервер отклонил запрос.");
        return Err(detail.to_string());
    }
    Ok(body)
}

fn sha256_hex(bytes: &[u8]) -> String {
    Sha256::digest(bytes)
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect()
}

fn is_sha256(value: &str) -> bool {
    value.len() == 64 && value.bytes().all(|byte| byte.is_ascii_hexdigit())
}

/// Запись из списка сервера: что скачивать и по какому хэшу проверять.
#[derive(Debug, PartialEq)]
struct RemoteTheme {
    id: String,
    sha256: String,
    size: usize,
}

/// Разбирает список тем сервера, молча пропуская записи с неверными полями.
fn parse_index(bytes: &[u8]) -> Result<Vec<RemoteTheme>, String> {
    let value: Value = serde_json::from_slice(bytes)
        .map_err(|err| format!("Сервер вернул некорректный список тем: {err}"))?;
    let empty = Vec::new();
    let items = match &value {
        Value::Array(items) => items,
        _ => value
            .get("themes")
            .and_then(Value::as_array)
            .unwrap_or(&empty),
    };
    let mut themes: Vec<RemoteTheme> = Vec::new();
    for item in items {
        let Some(object) = item.as_object() else {
            continue;
        };
        let id = object.get("id").and_then(Value::as_str).unwrap_or("");
        let sha256 = object.get("sha256").and_then(Value::as_str).unwrap_or("");
        let size = object.get("size").and_then(Value::as_u64).unwrap_or(0) as usize;
        if !valid_theme_id(id) || !is_sha256(sha256) || size == 0 || size > MAX_THEME_BYTES {
            continue;
        }
        // Повтор той же темы заменяет предыдущую запись.
        themes.retain(|theme| theme.id != id);
        themes.push(RemoteTheme {
            id: id.to_string(),
            sha256: sha256.to_ascii_lowercase(),
            size,
        });
    }
    Ok(themes)
}

fn read_manifest(dir: &Path) -> Map<String, Value> {
    fs::read(dir.join(REMOTE_MANIFEST))
        .ok()
        .and_then(|bytes| serde_json::from_slice::<Value>(&bytes).ok())
        .and_then(|value| value.as_object().cloned())
        .unwrap_or_default()
}

fn write_manifest(dir: &Path, manifest: &Map<String, Value>) -> Result<(), String> {
    let bytes = serde_json::to_vec_pretty(&Value::Object(manifest.clone()))
        .map_err(|err| format!("Не удалось подготовить список скачанных тем: {err}"))?;
    write_atomic(&dir.join(REMOTE_MANIFEST), &bytes)
        .map_err(|err| format!("Не удалось сохранить список скачанных тем: {err}"))
}

/// Темы, которые были скачаны раньше, но исчезли с сервера. Свои темы игрока в манифесте не лежат.
fn stale_theme_ids(manifest: &Map<String, Value>, remote: &[RemoteTheme]) -> Vec<String> {
    let ids: BTreeSet<&str> = remote.iter().map(|theme| theme.id.as_str()).collect();
    manifest
        .keys()
        .filter(|id| !ids.contains(id.as_str()))
        .cloned()
        .collect()
}

/// Скачивает темы с сервера в папку тем и убирает удалённые. Без сервера остаются уже скачанные.
#[tauri::command]
pub async fn sync_custom_themes() -> Result<Vec<Value>, String> {
    let index = get_backend("themes", MAX_THEMES_INDEX_BYTES).await?;
    let remote = parse_index(&index)?;
    let dir = themes_dir();
    let mut manifest = read_manifest(&dir);
    let mut changed = false;
    for theme in &remote {
        let path = dir.join(format!("{}.json", theme.id));
        // Уже скачанное и не изменённое на сервере не трогаем: не тратим трафик.
        let fresh = manifest.get(&theme.id).and_then(Value::as_str) == Some(theme.sha256.as_str())
            && fs::metadata(&path)
                .map(|meta| meta.len() as usize == theme.size)
                .unwrap_or(false);
        if fresh {
            continue;
        }
        let bytes = get_backend(&format!("themes/{}", theme.id), MAX_THEME_BYTES).await?;
        if bytes.len() != theme.size || sha256_hex(&bytes) != theme.sha256 {
            return Err(format!(
                "Тема {} скачалась с ошибкой: не совпал размер или контрольная сумма.",
                theme.id
            ));
        }
        fs::create_dir_all(&dir).map_err(|err| format!("Не удалось создать папку тем: {err}"))?;
        write_atomic(&path, &bytes).map_err(|err| format!("Не удалось сохранить тему: {err}"))?;
        manifest.insert(theme.id.clone(), Value::String(theme.sha256.clone()));
        changed = true;
    }
    for id in stale_theme_ids(&manifest, &remote) {
        let _ = fs::remove_file(dir.join(format!("{id}.json")));
        manifest.remove(&id);
        changed = true;
    }
    if changed {
        write_manifest(&dir, &manifest)?;
    }
    list_themes_in(&dir)
}

async fn post_backend(endpoint: &str, payload: &Value) -> Result<Value, String> {
    let client = reqwest::Client::builder()
        .timeout(Duration::from_secs(45))
        .build()
        .map_err(|err| format!("Не удалось создать HTTP-клиент: {err}"))?;
    let base = load_config(&config_path(&game_dir())).backend_url;
    let url = format!("{}/{}", base.trim_end_matches('/'), endpoint);
    let response = client
        .post(&url)
        .json(payload)
        .send()
        .await
        .map_err(|err| format!("Не удалось связаться с сервером: {err}"))?;
    let status = response.status();
    let body = read_limited(response, MAX_ADMIN_RESPONSE_BYTES)
        .await
        .map_err(|err| format!("Сервер вернул слишком большой ответ: {err}"))?;
    let value: Value = serde_json::from_slice(&body).unwrap_or(Value::Null);
    if !status.is_success() {
        let detail = value
            .get("detail")
            .and_then(Value::as_str)
            .unwrap_or("Сервер отклонил запрос.");
        return Err(detail.to_string());
    }
    Ok(value)
}

/// Проверяет пароль администратора на бэкенде и возвращает временный токен сессии.
#[tauri::command]
pub async fn theme_admin_login(password: String) -> Result<Value, String> {
    post_backend("admin/login", &json!({ "password": password })).await
}

/// Сохраняет темы на сервере: оттуда их скачивают лаунчеры игроков.
#[tauri::command]
pub async fn theme_admin_save_themes(token: String, themes: Vec<Value>) -> Result<Value, String> {
    post_backend("admin/themes", &json!({ "token": token, "themes": themes })).await
}

/// Убирает тему с сервера, чтобы она не вернулась при следующей синхронизации.
#[tauri::command]
pub async fn theme_admin_delete_theme(token: String, id: String) -> Result<Value, String> {
    post_backend("admin/themes/delete", &json!({ "token": token, "id": id })).await
}

/// Отправляет темы на бэкенд: он коммитит их в GitHub для следующей сборки лаунчера.
#[tauri::command]
pub async fn theme_admin_publish_themes(
    token: String,
    themes: Vec<Value>,
) -> Result<Value, String> {
    post_backend(
        "admin/publish",
        &json!({ "token": token, "themes": themes }),
    )
    .await
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    use std::sync::atomic::{AtomicU32, Ordering};

    static NEXT_DIR: AtomicU32 = AtomicU32::new(0);

    struct TempDir(PathBuf);

    impl TempDir {
        fn new() -> Self {
            let path = std::env::temp_dir().join(format!(
                "fenixcraft-themes-test-{}-{}",
                std::process::id(),
                NEXT_DIR.fetch_add(1, Ordering::SeqCst)
            ));
            fs::create_dir_all(&path).unwrap();
            Self(path)
        }

        fn path(&self) -> &Path {
            &self.0
        }
    }

    impl Drop for TempDir {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    #[test]
    fn saves_lists_and_deletes_theme() {
        let dir = TempDir::new();
        let theme =
            json!({ "id": "theme-abc", "name": "Моя тема", "base": "lava", "elements": [] });
        assert_eq!(write_theme_in(dir.path(), &theme).unwrap(), theme);

        let listed = list_themes_in(dir.path()).unwrap();
        assert_eq!(listed.len(), 1);
        assert_eq!(listed[0]["name"], "Моя тема");
        assert_eq!(listed[0]["id"], "theme-abc");

        delete_theme_in(dir.path(), "theme-abc").unwrap();
        assert!(list_themes_in(dir.path()).unwrap().is_empty());
        // Повторное удаление не ошибка.
        delete_theme_in(dir.path(), "theme-abc").unwrap();
    }

    #[test]
    fn rejects_unsafe_ids_and_non_objects() {
        let dir = TempDir::new();
        for id in [
            "../evil",
            "a/b",
            "UPPER",
            "",
            "a",
            "theme abc",
            &"a".repeat(49),
        ] {
            let theme = json!({ "id": id });
            assert!(write_theme_in(dir.path(), &theme).is_err(), "accepted {id}");
            assert!(delete_theme_in(dir.path(), id).is_err(), "deleted {id}");
        }
        assert!(write_theme_in(dir.path(), &json!([])).is_err());
        assert!(write_theme_in(dir.path(), &json!(null)).is_err());
    }

    #[test]
    fn rejects_oversized_theme() {
        let dir = TempDir::new();
        let big = "a".repeat(MAX_THEME_BYTES);
        let theme = json!({ "id": "theme-big", "name": big });
        assert!(write_theme_in(dir.path(), &theme).is_err());
        assert!(!dir.path().join("theme-big.json").exists());
    }

    #[test]
    fn list_skips_broken_files_and_uses_file_name_as_id() {
        let dir = TempDir::new();
        fs::create_dir_all(dir.path()).unwrap();
        fs::write(dir.path().join("theme-broken.json"), b"{not json").unwrap();
        fs::write(dir.path().join("Bad Name.json"), b"{}").unwrap();
        fs::write(dir.path().join("notes.txt"), b"hello").unwrap();
        fs::write(
            dir.path().join("theme-ok.json"),
            br#"{"id":"forged-id","name":"ok"}"#,
        )
        .unwrap();

        let listed = list_themes_in(dir.path()).unwrap();
        assert_eq!(listed.len(), 1);
        assert_eq!(listed[0]["id"], "theme-ok");
        assert_eq!(listed[0]["name"], "ok");
        assert!(list_themes_in(&dir.path().join("missing"))
            .unwrap()
            .is_empty());
    }

    #[test]
    fn index_keeps_only_valid_theme_entries() {
        let good_sha = "a".repeat(64);
        let index = json!({
            "themes": [
                { "id": "theme-ok", "sha256": good_sha, "size": 10 },
                { "id": "Bad", "sha256": "b".repeat(64), "size": 10 },
                { "id": "theme-short-hash", "sha256": "abc", "size": 10 },
                { "id": "theme-zero", "sha256": "c".repeat(64), "size": 0 },
                { "id": "theme-huge", "sha256": "d".repeat(64), "size": MAX_THEME_BYTES + 1 },
                "not-an-object",
            ]
        });
        let parsed = parse_index(serde_json::to_vec(&index).unwrap().as_slice()).unwrap();
        assert_eq!(
            parsed,
            vec![RemoteTheme {
                id: "theme-ok".to_string(),
                sha256: "a".repeat(64),
                size: 10,
            }]
        );
        assert!(parse_index(b"{not json").is_err());
    }

    #[test]
    fn index_accepts_a_bare_array_and_a_repeated_id_replaces_the_older_one() {
        let index = json!([
            { "id": "theme-ok", "sha256": "a".repeat(64), "size": 10 },
            { "id": "theme-ok", "sha256": "b".repeat(64), "size": 20 },
        ]);
        let parsed = parse_index(serde_json::to_vec(&index).unwrap().as_slice()).unwrap();
        assert_eq!(parsed.len(), 1);
        assert_eq!(parsed[0].sha256, "b".repeat(64));
        assert_eq!(parsed[0].size, 20);
        assert!(parse_index(br#"{"themes":[]}"#).unwrap().is_empty());
    }

    #[test]
    fn stale_ids_are_only_previously_downloaded_themes() {
        let mut manifest = Map::new();
        manifest.insert("theme-one".to_string(), json!("a"));
        manifest.insert("theme-two".to_string(), json!("b"));
        let remote = vec![RemoteTheme {
            id: "theme-two".to_string(),
            sha256: "c".to_string(),
            size: 1,
        }];
        assert_eq!(
            stale_theme_ids(&manifest, &remote),
            vec!["theme-one".to_string()]
        );
        assert!(stale_theme_ids(&manifest, &[]).len() == 2);
    }
}
