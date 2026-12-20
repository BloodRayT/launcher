//! Пользовательские темы лаунчера: JSON-файлы в `<game_dir>/themes/<id>.json`.
use fenix_core::config::{config_path, game_dir, load_config};
use fenix_core::download::{read_limited, write_atomic};
use serde_json::{json, Value};
use std::fs;
use std::path::{Path, PathBuf};
use std::time::Duration;

const MAX_THEME_BYTES: usize = 9 * 1024 * 1024;
const MAX_ADMIN_RESPONSE_BYTES: usize = 1024 * 1024;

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
}
