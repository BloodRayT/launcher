#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod accounts;
mod feeds;
mod skins;
mod themes;

use fenix_core::assets::{verify_assets, AssetAudit};
use fenix_core::config::{
    config_path, files_root, game_dir, load_config, official_minecraft_dir, save_config,
    LauncherConfig,
};
use fenix_core::download::{download_client, probe_client};
use fenix_core::ely::{ensure_authlib_injector, javaagent_arg};
use fenix_core::errors::{LauncherError, UserError};
use fenix_core::instances::instance_dir;
use fenix_core::launch::{prepare_launch_as, run_game, LaunchContext};
use fenix_core::network::{check_connectivity, Connectivity};
use fenix_core::reporter::{GameEvent, Reporter};
use fenix_core::safety::{is_log_file, is_trusted_update_url, parse_external_url};
use fenix_core::updater::{
    check_update, download_installer, mirror_url, UpdateInfo, RELEASES_PAGE,
};
use fenix_core::versions::{fetch_manifest, latest_release, manifest_cache, release_ids};
use fenix_core::Endpoints;
use serde::Serialize;
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Mutex;
use tauri::{AppHandle, Emitter, Window};
use tauri_plugin_opener::OpenerExt;

const LAUNCHER_VERSION: &str = env!("CARGO_PKG_VERSION");
const INSTALLER_FILE: &str = "FenixCraft_Update_Setup.exe";
const CONSOLE_REPORT_TAIL_LINES: usize = 150;

static GAME_RUNNING: AtomicBool = AtomicBool::new(false);
/// Последнее найденное обновление: контрольная сумма установщика берётся отсюда, а не из интерфейса.
static LAST_UPDATE: Mutex<Option<UpdateInfo>> = Mutex::new(None);

fn current_config() -> LauncherConfig {
    load_config(&config_path(&game_dir()))
}

fn app_reporter(app: AppHandle) -> Reporter {
    Reporter::new(move |event| {
        let _ = match event {
            GameEvent::Log(message) => app.emit("game:log", message),
            GameEvent::Progress { label, task, total } => app.emit(
                "game:progress",
                serde_json::json!({ "type": label, "task": task, "total": total }),
            ),
            GameEvent::Running => app.emit("game:running", ()),
        };
    })
}

#[tauri::command]
fn get_launcher_version() -> String {
    LAUNCHER_VERSION.to_string()
}

#[tauri::command]
fn get_config() -> LauncherConfig {
    current_config()
}

#[tauri::command(rename_all = "camelCase")]
fn save_launcher_config(new_config: LauncherConfig) -> Result<LauncherConfig, String> {
    save_config(&config_path(&game_dir()), new_config)
        .map_err(|err| format!("Не удалось сохранить настройки: {err}"))
}

/// Папка игровых файлов, которую видит игрок в настройках.
#[tauri::command]
fn get_game_dir() -> String {
    files_root(&current_config()).to_string_lossy().to_string()
}

/// Проверяет, что в папку можно писать, и сохраняет её. Пустой путь возвращает папку по умолчанию.
/// Уже скачанные файлы не переносятся: новые загрузки пойдут в выбранную папку.
#[tauri::command]
fn set_game_dir(path: String) -> Result<LauncherConfig, String> {
    let chosen = PathBuf::from(path.trim());
    let is_default = path.trim().is_empty() || chosen == game_dir();
    if !is_default {
        if !chosen.is_absolute() {
            return Err("Укажите полный путь к папке.".to_string());
        }
        std::fs::create_dir_all(&chosen)
            .map_err(|err| format!("Не удалось создать папку: {err}"))?;
        let probe = chosen.join(".fenixcraft-write-test");
        std::fs::write(&probe, b"ok")
            .map_err(|err| format!("В эту папку нельзя записывать файлы: {err}"))?;
        let _ = std::fs::remove_file(&probe);
    }
    let config = LauncherConfig {
        game_dir_path: if is_default {
            String::new()
        } else {
            chosen.to_string_lossy().to_string()
        },
        ..current_config()
    };
    save_config(&config_path(&game_dir()), config)
        .map_err(|err| format!("Не удалось сохранить настройки: {err}"))
}

#[tauri::command]
fn open_game_dir(app: AppHandle) -> Result<(), String> {
    let dir = files_root(&current_config());
    std::fs::create_dir_all(&dir).map_err(|err| format!("Папка недоступна: {err}"))?;
    app.opener()
        .open_path(dir.to_string_lossy(), None::<&str>)
        .map_err(|err| format!("Не удалось открыть папку: {err}"))
}

#[tauri::command]
fn window_minimize(window: Window) {
    let _ = window.minimize();
}

#[tauri::command]
fn window_set_fullscreen(window: Window, fullscreen: bool) {
    let _ = window.set_fullscreen(fullscreen);
}

#[tauri::command]
fn window_close(window: Window) {
    let _ = window.close();
}

#[tauri::command]
fn open_external_url(app: AppHandle, url: String) -> Result<(), String> {
    let url = parse_external_url(&url).ok_or("Этот адрес нельзя открыть.")?;
    app.opener()
        .open_url(url.as_str(), None::<&str>)
        .map_err(|err| err.to_string())
}

#[tauri::command]
async fn get_connectivity() -> Connectivity {
    let backend_url = current_config().backend_url;
    let Ok(client) = probe_client() else {
        return Connectivity {
            internet: false,
            backend: false,
        };
    };
    check_connectivity(
        &client,
        &Endpoints::default().version_manifest,
        &backend_url,
    )
    .await
}

/// Релизы Minecraft для списка «Любая версия».
#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct ReleaseList {
    releases: Vec<String>,
    latest: String,
    offline: bool,
}

/// Без интернета отдаётся сохранённый список: скачанные версии запускаются и офлайн.
#[tauri::command]
async fn list_minecraft_releases() -> ReleaseList {
    let cache = manifest_cache(&files_root(&current_config()));
    let fetched = match probe_client() {
        Ok(client) => fetch_manifest(&client, &Endpoints::default().version_manifest, &cache).await,
        Err(_) => None,
    };
    match fetched {
        Some((manifest, cached)) => ReleaseList {
            releases: release_ids(&manifest),
            latest: latest_release(&manifest).unwrap_or_default().to_string(),
            offline: cached,
        },
        None => ReleaseList {
            releases: Vec::new(),
            latest: String::new(),
            offline: true,
        },
    }
}

#[tauri::command]
async fn verify_assets_command(app: AppHandle) -> Result<AssetAudit, String> {
    let reporter = app_reporter(app);
    let root = files_root(&current_config());
    tauri::async_runtime::spawn_blocking(move || verify_assets(&root, &reporter))
        .await
        .map_err(|err| err.to_string())
}

fn last_lines(path: &PathBuf, count: usize) -> Option<String> {
    let content = std::fs::read_to_string(path).ok()?;
    let lines: Vec<&str> = content.lines().collect();
    Some(lines[lines.len().saturating_sub(count)..].join("\n"))
}

#[tauri::command(rename_all = "camelCase")]
fn save_debug_log(
    app: AppHandle,
    console_text: String,
    custom_path: Option<String>,
) -> Result<String, String> {
    let config = current_config();
    let root = files_root(&config);
    let logs_dir = instance_dir(&root, &config.selected_version)
        .map_err(|err| err.to_string())?
        .join("logs");
    std::fs::create_dir_all(&logs_dir).map_err(|err| err.to_string())?;
    let target = custom_path
        .filter(|path| !path.trim().is_empty())
        .map(PathBuf::from)
        .unwrap_or_else(|| logs_dir.join("fenixcraft-report.log"));
    if !is_log_file(&target) {
        return Err("Журнал можно сохранить только в файл .log или .txt.".to_string());
    }

    let mut report =
        format!("===== FENIXCRAFT LAUNCHER v{LAUNCHER_VERSION} =====\n{console_text}\n");
    for name in ["debug.log", "latest.log"] {
        if let Some(tail) = last_lines(&logs_dir.join(name), CONSOLE_REPORT_TAIL_LINES) {
            report.push_str(&format!(
                "\n--- logs/{name}, последние строки ---\n{tail}\n"
            ));
        }
    }
    std::fs::write(&target, report).map_err(|err| err.to_string())?;
    let _ = app.opener().reveal_item_in_dir(&target);
    Ok(target.to_string_lossy().to_string())
}

#[tauri::command]
async fn check_launcher_update() -> UpdateInfo {
    let info = match probe_client() {
        Ok(client) => check_update(&client, LAUNCHER_VERSION).await,
        Err(_) => UpdateInfo::none(LAUNCHER_VERSION),
    };
    if let Ok(mut last) = LAST_UPDATE.lock() {
        *last = Some(info.clone());
    }
    info
}

/// SHA-256 установщика, если интерфейс просит скачать именно найденное обновление.
fn known_installer_sha256(download_url: &str) -> String {
    LAST_UPDATE
        .lock()
        .ok()
        .and_then(|last| last.clone())
        .filter(|info| info.download_url == download_url)
        .map(|info| info.sha256)
        .unwrap_or_default()
}

#[tauri::command(rename_all = "camelCase")]
async fn install_launcher_update(app: AppHandle, download_url: String) -> Result<(), String> {
    if !(cfg!(windows) && is_trusted_update_url(&download_url)) {
        return app
            .opener()
            .open_url(RELEASES_PAGE, None::<&str>)
            .map_err(|err| err.to_string());
    }
    let sha256 = known_installer_sha256(&download_url);
    if sha256.is_empty() {
        // Без контрольной суммы с GitHub установщик не качаем: подмена файла недопустима.
        return app
            .opener()
            .open_url(RELEASES_PAGE, None::<&str>)
            .map_err(|err| err.to_string());
    }
    let installer = game_dir().join(INSTALLER_FILE);
    let client = download_client().map_err(|err| err.to_string())?;
    let mirror = mirror_url(&current_config().backend_url, &download_url);
    download_installer(
        &client,
        &download_url,
        &sha256,
        mirror.as_deref(),
        &installer,
    )
    .await
    .map_err(|err| err.to_string())?;
    std::process::Command::new(&installer)
        .spawn()
        .map_err(|err| format!("Не удалось запустить установщик: {err}"))?;
    app.exit(0);
    Ok(())
}

async fn prepare_and_run(reporter: Reporter) -> Result<(), LauncherError> {
    let config = current_config();
    let root = files_root(&config);
    std::fs::create_dir_all(&root)?;
    let ctx = LaunchContext::new(
        root,
        official_minecraft_dir(),
        Endpoints::default(),
        LAUNCHER_VERSION,
        reporter.clone(),
    )?;
    let mut identity = accounts::resolve_identity(&config, &reporter).await?;
    // Подтверждённая сессия Ely.by работает в игре через authlib-injector.
    if config.account_type == "ely" && identity.licensed {
        let injector = ensure_authlib_injector(&ctx).await?;
        identity.java_agent = Some(javaagent_arg(&injector));
    }
    let plan = prepare_launch_as(&ctx, &config, &identity).await?;
    tauri::async_runtime::spawn_blocking(move || run_game(&plan, &reporter))
        .await
        .map_err(|err| LauncherError::Io(err.to_string()))?
}

/// Запуск идёт в фоне: результат приходит событиями `game:running`, `game:error` и `game:closed`.
#[tauri::command]
fn launch_game(app: AppHandle) -> Result<(), UserError> {
    if GAME_RUNNING.swap(true, Ordering::SeqCst) {
        return Err(LauncherError::AlreadyRunning.payload());
    }
    tauri::async_runtime::spawn(async move {
        let reporter = app_reporter(app.clone());
        if let Err(err) = prepare_and_run(reporter.clone()).await {
            reporter.log(format!("[Ошибка] {err}"));
            let _ = app.emit("game:error", err.payload());
        }
        GAME_RUNNING.store(false, Ordering::SeqCst);
        let _ = app.emit("game:closed", ());
    });
    Ok(())
}

fn main() {
    tauri::Builder::default()
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_opener::init())
        .invoke_handler(tauri::generate_handler![
            get_launcher_version,
            get_config,
            save_launcher_config,
            themes::list_custom_themes,
            themes::save_custom_theme,
            themes::delete_custom_theme,
            themes::sync_custom_themes,
            themes::theme_admin_login,
            themes::theme_admin_save_themes,
            themes::theme_admin_delete_theme,
            themes::theme_admin_publish_themes,
            get_game_dir,
            set_game_dir,
            open_game_dir,
            window_minimize,
            window_close,
            window_set_fullscreen,
            open_external_url,
            get_connectivity,
            list_minecraft_releases,
            feeds::get_servers_status,
            skins::get_skin_catalog,
            skins::select_skin,
            feeds::get_vk_news,
            feeds::check_twitch_live,
            feeds::get_launcher_releases,
            verify_assets_command,
            accounts::ms_login_available,
            accounts::ms_login_start,
            accounts::ms_login_cancel,
            accounts::ms_logout,
            accounts::ely_login,
            accounts::ely_logout,
            skins::get_ely_textures,
            save_debug_log,
            check_launcher_update,
            install_launcher_update,
            launch_game
        ])
        .run(tauri::generate_context!())
        .expect("Ошибка при запуске лаунчера FenixCraft");
}
