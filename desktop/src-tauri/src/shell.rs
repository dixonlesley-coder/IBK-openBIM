//! The desktop window: single instance, start-up, menu, and a clean stop on quit.
//!
//! Start-up (on a worker thread, the window shows the splash meanwhile):
//! secrets from the OS keychain → workspace lock → start the server → wait for `/api/health` → navigate the window to
//! `http://127.0.0.1:<port>/api/local/session?token=…`, which sets the session cookie and redirects into the app.
//! The app UI is always served by the local server over http://127.0.0.1, never from the bundled tauri:// assets;
//! those hold only the splash/error page, which has no IPC access (see capabilities/default.json).

use crate::launcher::{self, Backend, LaunchSpec};
use crate::lock::WorkspaceLock;
use crate::paths::{DesktopPaths, Runtime, Settings};
use crate::secrets::{self, FileStore, KeySource, KeychainStore, Secrets};
use crate::workspace;
use std::path::PathBuf;
use std::sync::atomic::{AtomicU16, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;
use tauri::menu::{Menu, MenuItem, PredefinedMenuItem, Submenu};
use tauri::webview::{DownloadEvent, NewWindowResponse};
use tauri::{AppHandle, LogicalPosition, LogicalSize, Manager, RunEvent, Url, Webview, WebviewUrl, WebviewWindowBuilder};
use tauri_plugin_dialog::{DialogExt, MessageDialogButtons, MessageDialogKind};
use tauri_plugin_opener::OpenerExt;

/// The app's webview, placed as a child of [`FRAME`].
const WINDOW: &str = "main";
const FRAME: &str = "main-window";
const STOP_GRACE: Duration = Duration::from_secs(5);

const MENU_OPEN_BROWSER: &str = "open-in-browser";
const MENU_SHOW_WORKSPACE: &str = "show-workspace";
const MENU_MOVE_WORKSPACE: &str = "move-workspace";
const MENU_SHOW_LOGS: &str = "show-logs";
const MENU_SHOW_DOWNLOADS: &str = "show-downloads";
const MENU_QUIT: &str = "quit";
#[cfg(feature = "updater")]
const MENU_CHECK_UPDATES: &str = "check-updates";
#[cfg(feature = "updater")]
const MENU_APPLY_UPDATE: &str = "apply-update";
#[cfg(feature = "updater")]
const MENU_BETA_UPDATES: &str = "beta-updates";

#[derive(Default)]
struct Inner {
    paths: Option<DesktopPaths>,
    secrets: Option<Secrets>,
    runtime: Option<Runtime>,
    lock: Option<WorkspaceLock>,
    backend: Option<Backend>,
    /// "Move workspace…" is running.
    busy: bool,
    /// Quit was requested: a server that finishes booting now is stopped at once.
    shutting_down: bool,
    /// Set when this start created the key file (no keyring): shown once, after the window is up.
    key_notice: Option<&'static str>,
}

/// Shared app state. `port` is read by the navigation guard without taking the lock.
struct Desktop {
    inner: Mutex<Inner>,
    port: Arc<AtomicU16>,
    /// Linux: downloads (by URL) that are app PDFs to open in the default viewer when they finish.
    views: Mutex<std::collections::HashMap<String, PathBuf>>,
    #[cfg(feature = "updater")]
    updates: updater::State,
}

/// The bundled splash page, with a state in the fragment (`#starting`, `#moving`, `#error=…&log=…`).
fn splash_url(fragment: &str) -> Url {
    // Tauri 2 serves bundled assets from tauri://localhost (macOS, Linux) and http://tauri.localhost (Windows).
    let base = if cfg!(windows) { "http://tauri.localhost/index.html" } else { "tauri://localhost/index.html" };
    Url::parse(&format!("{base}#{fragment}")).expect("static splash URL")
}

fn error_fragment(message: &str, log: Option<&PathBuf>, detail: &str) -> String {
    let mut f = format!("error={}", launcher::encode_component(message));
    if let Some(log) = log {
        f.push_str(&format!("&log={}", launcher::encode_component(&log.display().to_string())));
    }
    if !detail.is_empty() {
        // The tail of the server log: enough to recognise a problem without opening the file.
        let tail: String = detail.chars().rev().take(4000).collect::<Vec<_>>().into_iter().rev().collect();
        f.push_str(&format!("&detail={}", launcher::encode_component(&tail)));
    }
    f
}

fn window(app: &AppHandle) -> Option<Webview> {
    app.get_webview(WINDOW)
}

fn main_window(app: &AppHandle) -> Option<tauri::Window> {
    app.get_window(FRAME)
}

fn show_splash(app: &AppHandle, fragment: &str) {
    if let Some(w) = window(app) {
        let _ = w.navigate(splash_url(fragment));
    }
}

fn show_error(app: &AppHandle, message: &str, log: Option<&PathBuf>, detail: &str) {
    eprintln!("[ibk-openbim] {message}");
    show_splash(app, &error_fragment(message, log, detail));
}

/// Is `url` part of the app (the local server on its current port, or the bundled splash)?
fn is_app_url(url: &Url, port: u16) -> bool {
    match url.scheme() {
        "http" if url.host_str() == Some("127.0.0.1") && port != 0 && url.port() == Some(port) => true,
        "http" | "https" if url.host_str() == Some("tauri.localhost") => true,
        "tauri" | "about" | "data" | "blob" => true,
        _ => false,
    }
}

/// Append a line to `<logs>/desktop.log` (shell events: start, updates). No secrets are ever passed here.
fn log_line(app: &AppHandle, message: &str) {
    let logs = app.try_state::<Desktop>().and_then(|s| s.inner.lock().ok().and_then(|i| i.paths.as_ref().map(|p| p.logs.clone())));
    let logs = match logs {
        Some(l) => l,
        None => match DesktopPaths::for_current_user() {
            Ok(p) => p.logs,
            Err(_) => return,
        },
    };
    write_log(&logs, message);
}

/// Append to `<logs>/desktop.log` without touching the shared state (safe while the state lock is held).
fn write_log(logs: &std::path::Path, message: &str) {
    let _ = std::fs::create_dir_all(logs);
    if let Ok(mut f) = std::fs::OpenOptions::new().create(true).append(true).open(logs.join("desktop.log")) {
        use std::io::Write;
        let secs = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_secs()).unwrap_or(0);
        let _ = writeln!(f, "[{secs}] {message}");
    }
    eprintln!("[ibk-openbim] {message}");
}

/// Everything needed to start the server, gathered under the state lock (keychain, folders, workspace lock).
fn prepare(app: &AppHandle) -> Result<LaunchSpec, (String, Option<PathBuf>, String)> {
    let state = app.state::<Desktop>();
    let mut inner = state.inner.lock().unwrap();
    if inner.paths.is_none() {
        let paths = DesktopPaths::for_current_user().map_err(|e| (format!("no per-user folders: {e}"), None, String::new()))?;
        inner.paths = Some(paths);
    }
    let paths = inner.paths.clone().unwrap();
    // Everything that can fail comes before any folder is created: a start that cannot go on leaves no workspace
    // behind.
    if inner.runtime.is_none() {
        let resources = app.path().resource_dir().ok().map(|r| r.join("resources"));
        inner.runtime = Some(Runtime::resolve(resources.as_deref()).map_err(|e| (e, None, String::new()))?);
    }
    if inner.secrets.is_none() {
        let key_file = FileStore::new(paths.settings_file.with_file_name("secrets.env"));
        let (found, source) = secrets::ensure_with_fallback(&KeychainStore::new(), &key_file)
            .map_err(|e| (e.to_string(), None, String::new()))?;
        match source {
            KeySource::File { first_time } => {
                write_log(&paths.logs, "no system keyring: the sign-in key is in a protected file in the config folder");
                if first_time {
                    inner.key_notice = Some(secrets::NO_KEYRING_NOTICE);
                }
            }
            KeySource::Migrated => write_log(&paths.logs, "the system keyring is back: the key file's secrets moved into it"),
            KeySource::Keychain => {}
        }
        inner.secrets = Some(found);
    }
    paths.create_dirs().map_err(|e| (format!("cannot create the app folders: {e}"), None, String::new()))?;
    if inner.lock.is_none() {
        inner.lock = Some(WorkspaceLock::acquire(&paths.workspace).map_err(|e| (e.to_string(), None, String::new()))?);
    }
    let mut spec = LaunchSpec::new(inner.runtime.clone().unwrap(), &paths, inner.secrets.clone().unwrap());
    spec.extra_env.push(("OTP_APP_VERSION".into(), app.package_info().version.to_string()));
    // Builds that check for updates keep an anonymous install ID (made on the first launch, deleted when the person
    // turns "Help improve IBK-openBIM" off) in the settings file; the page's Settings reaches it through the server.
    #[cfg(feature = "updater")]
    {
        let mut settings = Settings::load(&paths.settings_file);
        if settings.sync_install_id() {
            let _ = settings.save(&paths.settings_file);
        }
        spec.extra_env.push(("OTP_DESKTOP_SETTINGS".into(), paths.settings_file.display().to_string()));
    }
    Ok(spec)
}

/// What to do when the page asks for a new window (`target="_blank"`, `window.open`).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum NewWindow {
    /// A popup window of the app (same session): app pages, and the print previews the page builds as blob URLs.
    Popup,
    /// Another site: the default browser.
    Browser,
    Deny,
}

fn new_window_policy(url: &Url, port: u16) -> NewWindow {
    match url.scheme() {
        "blob" | "about" | "data" => NewWindow::Popup,
        "http" if url.host_str() == Some("127.0.0.1") && port != 0 && url.port() == Some(port) => NewWindow::Popup,
        "http" | "https" | "mailto" => NewWindow::Browser,
        _ => NewWindow::Deny,
    }
}

/// The OS Downloads folder, else `~/Downloads`.
fn downloads_folder() -> PathBuf {
    dirs::download_dir()
        .or_else(|| dirs::home_dir().map(|h| h.join("Downloads")))
        .unwrap_or_else(std::env::temp_dir)
}

/// `dir/name`, or `dir/name (1).ext`, `(2)`… when taken. Path separators in `name` are dropped.
fn unique_in(dir: &std::path::Path, name: &str) -> PathBuf {
    let clean: String = name.chars().filter(|c| !matches!(c, '/' | '\\' | '\0')).collect();
    let clean = if clean.trim_matches('.').is_empty() { "download".to_string() } else { clean };
    let (stem, ext) = match clean.rfind('.') {
        Some(i) if i > 0 => (clean[..i].to_string(), clean[i..].to_string()),
        _ => (clean.clone(), String::new()),
    };
    let mut candidate = dir.join(&clean);
    let mut n = 1;
    while candidate.exists() {
        candidate = dir.join(format!("{stem} ({n}){ext}"));
        n += 1;
    }
    candidate
}

/// What happens to a download.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum DownloadKind {
    /// Exports and files the page saves on purpose: the Downloads folder, then a notification.
    Save,
    /// Linux: an app PDF the page opened to *view* (WebKitGTK has no PDF viewer, so it arrives as a download).
    /// Saved to a temporary file and opened in the default PDF viewer. Windows and macOS show PDFs inline.
    ViewPdf,
}

fn download_kind(url: &Url, suggested: &std::path::Path, port: u16, linux: bool) -> DownloadKind {
    let app_page = url.scheme() == "http" && url.host_str() == Some("127.0.0.1") && port != 0 && url.port() == Some(port);
    let pdf = suggested.extension().map(|e| e.eq_ignore_ascii_case("pdf")).unwrap_or(false);
    // blob: downloads are the page's own "Download …" buttons: always a saved file, PDF or not.
    if linux && app_page && pdf { DownloadKind::ViewPdf } else { DownloadKind::Save }
}

/// Where app PDFs opened for viewing go (Linux): a per-user temp folder, cleaned by the OS.
fn view_folder() -> PathBuf {
    std::env::temp_dir().join("IBK-openBIM-view")
}

/// Close a popup that only existed to deliver a download (a PDF link opened with target=_blank).
fn close_if_empty_popup(webview: &tauri::Webview, url: &Url) {
    if !webview.label().starts_with(POPUP_PREFIX) {
        return;
    }
    let current = webview.url().ok();
    let empty = match &current {
        None => true,
        Some(c) => c.scheme() == "about" || c == url,
    };
    if empty {
        let _ = webview.window().close();
    }
}

/// Tell the person a download finished: a system notification (click → show the file), or a dialog when
/// notifications are unavailable.
fn announce_download(app: &AppHandle, path: Option<PathBuf>) {
    let target = path.clone().filter(|p| p.is_absolute()).or_else(|| Some(downloads_folder()));
    let name = path.as_deref().and_then(|p| p.file_name()).map(|n| n.to_string_lossy().into_owned());
    let folder = path.as_deref().and_then(|p| p.parent()).map(|p| p.to_path_buf()).unwrap_or_else(downloads_folder);
    let body = match &name {
        Some(n) if folder == downloads_folder() => format!("Saved {n} to Downloads"),
        Some(n) => format!("Saved {n} to {}", folder.display()),
        None => "Saved to Downloads".to_string(),
    };
    let app = app.clone();
    std::thread::spawn(move || {
        let reveal = {
            let app = app.clone();
            let target = target.clone();
            move || reveal_path(&app, target.as_deref())
        };
        let mut note = notify_rust::Notification::new();
        note.summary("Download complete").body(&body).appname("IBK-openBIM").action("default", "Show in folder");
        #[cfg(windows)]
        note.app_id(&app.config().identifier); // the AUMID the installer registers
        match note.show() {
            Ok(handle) => handle.wait_for_action(|action| {
                if action == "default" {
                    reveal();
                }
            }),
            Err(_) => {
                // No notification service (or notifications refused): the dialog says the same.
                let shown = app
                    .dialog()
                    .message(body)
                    .title("Download complete")
                    .buttons(MessageDialogButtons::OkCancelCustom("Show in folder".into(), "OK".into()))
                    .blocking_show();
                if shown {
                    reveal();
                }
            }
        }
    });
}

/// Show a file in its folder (or open a folder). On Linux, revealing needs a file manager on D-Bus
/// (org.freedesktop.FileManager1) or the desktop portal; without either, open the containing folder instead.
fn reveal_path(app: &AppHandle, target: Option<&std::path::Path>) {
    let Some(target) = target else { return };
    let revealed = target.is_file() && app.opener().reveal_item_in_dir(target).is_ok();
    if !revealed {
        let folder = if target.is_file() { target.parent().unwrap_or(target) } else { target };
        if let Err(e) = app.opener().open_path(folder.display().to_string(), None::<&str>) {
            eprintln!("[ibk-openbim] could not show {}: {e}", folder.display());
        }
    }
}

/// Downloads (exports, PDFs, CSVs) from any app window. The webview has no download bar: files go to the Downloads
/// folder under a free name and a notification says where; on Linux, app PDFs opened for viewing go to the default
/// PDF viewer instead.
fn on_download(app: &AppHandle, webview: &tauri::Webview, event: DownloadEvent<'_>) -> bool {
    let state = app.state::<Desktop>();
    match event {
        DownloadEvent::Requested { url, destination } => {
            let kind = download_kind(&url, destination, state.port.load(Ordering::SeqCst), cfg!(target_os = "linux"));
            let folder = if kind == DownloadKind::ViewPdf { view_folder() } else { downloads_folder() };
            if destination.parent() != Some(folder.as_path()) {
                // The webview falls back to its working directory when the OS names no Downloads folder.
                let _ = std::fs::create_dir_all(&folder);
                let name = destination.file_name().map(|n| n.to_string_lossy().into_owned()).unwrap_or_default();
                *destination = unique_in(&folder, &name);
            }
            if let Ok(mut views) = state.views.lock() {
                if kind == DownloadKind::ViewPdf {
                    views.insert(url.to_string(), destination.clone());
                } else {
                    views.remove(url.as_str());
                }
            }
            true
        }
        DownloadEvent::Finished { url, path, success } => {
            close_if_empty_popup(webview, &url);
            let viewing = state.views.lock().ok().and_then(|mut v| v.remove(url.as_str()));
            if !success {
                app.dialog().message("The download did not finish.").kind(MessageDialogKind::Error).show(|_| {});
            } else if let Some(file) = path.clone().or(viewing.clone()).filter(|_| viewing.is_some()) {
                if let Err(e) = app.opener().open_path(file.display().to_string(), None::<&str>) {
                    // No PDF viewer: keep the file and say where it is.
                    eprintln!("[ibk-openbim] no viewer for {}: {e}", file.display());
                    announce_download(app, Some(file));
                }
            } else {
                announce_download(app, path);
            }
            true
        }
        _ => true,
    }
}

const POPUP_PREFIX: &str = "popup-";
static POPUPS: std::sync::atomic::AtomicUsize = std::sync::atomic::AtomicUsize::new(0);

fn install_downloaded_update(app: AppHandle) {
    let Some(paths) = current_paths(&app).or_else(|| DesktopPaths::for_current_user().ok()) else {
        log_line(&app, "install-downloaded-update: could not resolve desktop paths");
        return;
    };
    let (pending, file) = match crate::updates::resolve_pending_installer(&paths.cache) {
        Ok(found) => found,
        Err(e) => {
            log_line(&app, &format!("install-downloaded-update refused: {e}"));
            app.dialog()
                .message(format!("Could not install the downloaded update: {e}"))
                .kind(MessageDialogKind::Error)
                .show(|_| {});
            return;
        }
    };
    #[cfg(target_os = "windows")]
    {
        let ext = file.extension().and_then(|e| e.to_str()).map(|e| e.to_ascii_lowercase());
        if matches!(ext.as_deref(), Some("exe") | Some("msi")) {
            log_line(&app, &format!("installing downloaded update {}: flushing the page, stopping the server", pending.version));
            if let Some(w) = window(&app) {
                let _ = w.eval(crate::updates::FLUSH_JS);
            }
            for (label, w) in app.webview_windows() {
                if label.starts_with(POPUP_PREFIX) {
                    let _ = w.close();
                }
            }
            std::thread::sleep(Duration::from_millis(1500));
            show_splash(&app, "updating");
            if let Ok(mut inner) = app.state::<Desktop>().inner.lock() {
                inner.shutting_down = true;
            }
            stop(&app);
            let spawn_result = if ext.as_deref() == Some("msi") {
                std::process::Command::new("msiexec").arg("/i").arg(&file).spawn()
            } else {
                std::process::Command::new(&file).spawn()
            };
            match spawn_result {
                Ok(_) => {
                    log_line(&app, &format!("spawned installer for update {}; exiting", pending.version));
                    app.exit(0);
                }
                Err(e) => {
                    log_line(&app, &format!("failed to start installer {}: {e}", file.display()));
                    app.dialog()
                        .message(format!("Could not start the installer: {e}"))
                        .kind(MessageDialogKind::Error)
                        .blocking_show();
                    if let Ok(mut inner) = app.state::<Desktop>().inner.lock() {
                        inner.shutting_down = false;
                    }
                    show_splash(&app, "starting");
                    start(&app);
                }
            }
            return;
        }
    }
    log_line(&app, &format!("opening downloaded update {} ({})", pending.version, file.display()));
    if let Err(e) = app.opener().open_path(file.display().to_string(), None::<&str>) {
        log_line(&app, &format!("could not open {}, revealing in folder: {e}", file.display()));
        reveal_path(&app, Some(&file));
    }
}

/// The same guards and handlers for the main window and every popup: navigation stays on the app (other sites go
/// to the browser), new windows follow [`new_window_policy`], downloads go through [`on_download`].
macro_rules! wire {
    ($builder:expr, $app:expr) => {{
    let (builder, app): (_, &AppHandle) = ($builder, $app);
    let port = app.state::<Desktop>().port.clone();
    let (nav_app, nav_port) = (app.clone(), port.clone());
    let (popup_app, popup_port) = (app.clone(), port);
    let dl_app = app.clone();
    builder
        .on_navigation(move |url| {
            #[cfg(feature = "updater")]
            if url.path() == crate::updates::APPLY_PATH && is_app_url(url, nav_port.load(Ordering::SeqCst)) {
                updater::apply_in_background(nav_app.clone());
                return false;
            }
            if url.path() == crate::updates::INSTALL_DOWNLOADED_PATH && is_app_url(url, nav_port.load(Ordering::SeqCst)) {
                #[cfg(feature = "updater")]
                if updater::is_ready(&nav_app) {
                    updater::apply_in_background(nav_app.clone());
                    return false;
                }
                std::thread::spawn({
                    let app = nav_app.clone();
                    move || install_downloaded_update(app)
                });
                return false;
            }
            if is_app_url(url, nav_port.load(Ordering::SeqCst)) {
                return true;
            }
            if matches!(url.scheme(), "http" | "https" | "mailto") {
                let _ = nav_app.opener().open_url(url.as_str(), None::<&str>);
            }
            false
        })
        .on_new_window(move |url, features| new_window_response(&popup_app, popup_port.load(Ordering::SeqCst), url, features))
        .on_download(move |webview, event| on_download(&dl_app, &webview, event))
        .on_page_load(|window, payload| {
            #[cfg(feature = "updater")]
            if matches!(payload.event(), tauri::webview::PageLoadEvent::Finished) {
                updater::show_banner_if_ready(window.app_handle(), window.label());
            }
            let _ = (&window, &payload);
        })
    }};
}

/// A page asked for a new window (`target="_blank"`, `window.open`): an app popup, the system browser, or nothing.
fn new_window_response(app: &AppHandle, port: u16, url: Url, features: tauri::webview::NewWindowFeatures) -> NewWindowResponse<tauri::Wry> {
    match new_window_policy(&url, port) {
            NewWindow::Popup => {
                let label = format!("{POPUP_PREFIX}{}", POPUPS.fetch_add(1, Ordering::SeqCst));
                let built = wire!(
                    WebviewWindowBuilder::new(app, &label, WebviewUrl::External("about:blank".parse().unwrap())),
                    app
                )
                .window_features(features)
                .title("IBK-openBIM")
                .inner_size(1100.0, 800.0)
                .on_document_title_changed(|window, title| {
                    let _ = window.set_title(if title.trim().is_empty() { "IBK-openBIM" } else { &title });
                })
                .build();
                match built {
                    Ok(window) => NewWindowResponse::Create { window },
                    Err(e) => {
                        eprintln!("[ibk-openbim] popup failed ({e}); using the webview default");
                        NewWindowResponse::Allow
                    }
                }
            }
            NewWindow::Browser => {
                let _ = app.opener().open_url(url.as_str(), None::<&str>);
                NewWindowResponse::Deny
            }
            NewWindow::Deny => NewWindowResponse::Deny,
    }
}

/// Start everything needed to show the app. Errors are shown on the splash page. The state lock is not held while
/// the server boots, so the menu stays responsive.
fn start(app: &AppHandle) {
    let state = app.state::<Desktop>();
    let result = prepare(app).and_then(|spec| {
        let mut backend = Backend::start(&spec)
            .map_err(|e| (e.to_string(), Some(e.log_path().to_path_buf()), e.tail().to_string()))?;
        let mut inner = state.inner.lock().unwrap();
        if inner.shutting_down {
            backend.stop(STOP_GRACE); // Quit arrived while the server was booting
            return Err(("IBK-openBIM is quitting".to_string(), None, String::new()));
        }
        // OTP_DESKTOP_START_PATH: open the window at this page instead of "/" (tests and screenshots; a path of the app only)
        let start = std::env::var("OTP_DESKTOP_START_PATH").ok().filter(|p| p.starts_with('/') && !p.starts_with("//")).unwrap_or_else(|| "/".into());
        let url = launcher::session_url(backend.port(), &spec.secrets.local_token, &start);
        state.port.store(backend.port(), Ordering::SeqCst);
        inner.backend = Some(backend);
        Ok(url)
    });
    match result {
        Ok(url) => {
            if let (Some(w), Ok(url)) = (window(app), Url::parse(&url)) {
                let _ = w.navigate(url);
            }
            let notice = state.inner.lock().ok().and_then(|mut i| i.key_notice.take());
            if let Some(text) = notice {
                app.dialog().message(text).title("IBK-openBIM").show(|_| {});
            }
        }
        Err((message, log, detail)) => show_error(app, &message, log.as_ref(), &detail),
    }
}

/// While the app runs: keep the process-tree snapshot fresh, and notice a server that died by itself (crash, killed
/// by the OS for memory). Without this the window keeps showing the old page and every click fails silently.
/// A one-off crash is restarted; a server that keeps dying shows the error screen with its log.
fn watch_server(app: AppHandle) {
    let mut budget = launcher::CrashBudget::default();
    loop {
        std::thread::sleep(launcher::WATCH_EVERY);
        let dead = {
            let state = app.state::<Desktop>();
            let mut inner = match state.inner.lock() {
                Ok(inner) => inner,
                Err(poisoned) => poisoned.into_inner(),
            };
            if inner.shutting_down || inner.busy {
                continue;
            }
            let running = inner.backend.as_mut().map(|backend| backend.is_running());
            match running {
                Some(false) => {
                    state.port.store(0, Ordering::SeqCst);
                    let backend = inner.backend.take();
                    if let Some(lock) = inner.lock.take() {
                        lock.release();
                    }
                    backend
                }
                Some(true) => {
                    if let Some(backend) = inner.backend.as_mut() {
                        backend.snapshot_tree();
                    }
                    None
                }
                None => None,
            }
        };
        let Some(mut backend) = dead else { continue };
        let log = backend.log_path().to_path_buf();
        backend.stop(STOP_GRACE); // sweeps whatever the dead server left running
        log_line(&app, "the IBK-openBIM server stopped unexpectedly");
        if budget.allow_restart(std::time::Instant::now()) {
            show_splash(&app, "starting");
            start(&app);
        } else {
            let tail = launcher::log_tail(&log, 40);
            show_error(
                &app,
                "The IBK-openBIM server keeps stopping. Your plans and projects are safe on this computer.",
                Some(&log),
                &tail,
            );
        }
    }
}

/// Stop the server (gracefully, then the whole tree) and release the workspace lock.
fn stop(app: &AppHandle) {
    let Some(state) = app.try_state::<Desktop>() else { return };
    let mut inner = match state.inner.lock() {
        Ok(inner) => inner,
        Err(poisoned) => poisoned.into_inner(),
    };
    state.port.store(0, Ordering::SeqCst);
    if let Some(mut backend) = inner.backend.take() {
        backend.stop(STOP_GRACE);
    }
    if let Some(lock) = inner.lock.take() {
        lock.release();
    }
}

fn session_url(app: &AppHandle) -> Option<String> {
    let state = app.state::<Desktop>();
    let inner = state.inner.lock().ok()?;
    let backend = inner.backend.as_ref()?;
    Some(launcher::session_url(backend.port(), &inner.secrets.as_ref()?.local_token, "/"))
}

fn open_in_browser(app: &AppHandle) {
    match session_url(app) {
        Some(url) => {
            if let Err(e) = app.opener().open_url(url, None::<&str>) {
                app.dialog().message(format!("Could not open the browser: {e}")).kind(MessageDialogKind::Error).show(|_| {});
            }
        }
        None => {
            app.dialog().message("The IBK-openBIM server is not running.").kind(MessageDialogKind::Warning).show(|_| {});
        }
    }
}

fn open_folder(app: &AppHandle, folder: Option<PathBuf>) {
    if let Some(folder) = folder {
        let _ = std::fs::create_dir_all(&folder);
        if let Err(e) = app.opener().open_path(folder.display().to_string(), None::<&str>) {
            app.dialog().message(format!("Could not open {}: {e}", folder.display())).kind(MessageDialogKind::Error).show(|_| {});
        }
    }
}

fn current_paths(app: &AppHandle) -> Option<DesktopPaths> {
    app.state::<Desktop>().inner.lock().ok()?.paths.clone()
}

/// Menu: Move workspace… (pick folder → confirm → stop server → move → save setting → restart).
fn move_workspace(app: AppHandle) {
    std::thread::spawn(move || {
        let state = app.state::<Desktop>();
        {
            let mut inner = state.inner.lock().unwrap();
            if inner.busy {
                return;
            }
            inner.busy = true;
        }
        let finish = |app: &AppHandle| {
            app.state::<Desktop>().inner.lock().unwrap().busy = false;
        };
        let Some(paths) = current_paths(&app) else { return finish(&app) };
        let Some(picked) = app.dialog().file().set_title("Move the IBK-openBIM workspace to…").blocking_pick_folder() else {
            return finish(&app);
        };
        let Ok(picked) = picked.into_path() else { return finish(&app) };
        let target = workspace::target_for(&picked);
        if let Err(reason) = workspace::check_move(&paths.workspace, &target) {
            app.dialog().message(format!("Cannot move the workspace there: {reason}.")).kind(MessageDialogKind::Warning).blocking_show();
            return finish(&app);
        }
        let confirmed = app
            .dialog()
            .message(format!(
                "Move the workspace\n\nfrom {}\nto {}\n\nIBK-openBIM restarts its server while the files move.",
                paths.workspace.display(),
                target.display()
            ))
            .title("Move workspace")
            .buttons(MessageDialogButtons::OkCancel)
            .blocking_show();
        if !confirmed {
            return finish(&app);
        }
        show_splash(&app, "moving");
        stop(&app);
        let moved = workspace::move_workspace(&paths.workspace, &target).and_then(|new_place| {
            let mut settings = Settings::load(&paths.settings_file);
            settings.workspace = Some(new_place.clone());
            settings.save(&paths.settings_file)?;
            Ok(new_place)
        });
        match moved {
            Ok(new_place) => {
                if let Ok(mut inner) = state.inner.lock() {
                    if let Some(p) = inner.paths.as_mut() {
                        p.workspace = new_place;
                    }
                }
            }
            Err(e) => {
                app.dialog()
                    .message(format!("The workspace was not moved: {e}\nIBK-openBIM keeps using {}.", paths.workspace.display()))
                    .kind(MessageDialogKind::Error)
                    .blocking_show();
            }
        }
        show_splash(&app, "starting");
        start(&app);
        finish(&app);
    });
}

fn quit(app: &AppHandle) {
    if let Ok(mut inner) = app.state::<Desktop>().inner.lock() {
        inner.shutting_down = true;
    }
    show_splash(app, "stopping");
    let app = app.clone();
    std::thread::spawn(move || {
        stop(&app);
        app.exit(0);
    });
}

fn build_menu(app: &AppHandle) -> tauri::Result<Menu<tauri::Wry>> {
    let app_menu = Submenu::with_items(
        app,
        "IBK-openBIM",
        true,
        &[
            &MenuItem::with_id(app, MENU_OPEN_BROWSER, "Open in browser", true, Some("CmdOrCtrl+Shift+B"))?,
            &MenuItem::with_id(app, MENU_SHOW_WORKSPACE, "Show workspace folder", true, None::<&str>)?,
            &MenuItem::with_id(app, MENU_SHOW_DOWNLOADS, "Show downloads folder", true, None::<&str>)?,
            &MenuItem::with_id(app, MENU_MOVE_WORKSPACE, "Move workspace…", true, None::<&str>)?,
            &MenuItem::with_id(app, MENU_SHOW_LOGS, "Show logs folder", true, None::<&str>)?,
            &PredefinedMenuItem::separator(app)?,
            &MenuItem::with_id(app, MENU_QUIT, "Quit IBK-openBIM", true, Some("CmdOrCtrl+Q"))?,
        ],
    )?;
    #[cfg(feature = "updater")]
    {
        app_menu.insert_items(&updater::menu_items(app)?.iter().map(|i| i.as_ref()).collect::<Vec<_>>(), 5)?;
    }
    // Standard edit items: on macOS the clipboard shortcuts in the webview only work through these.
    let edit_menu = Submenu::with_items(
        app,
        "Edit",
        true,
        &[
            &PredefinedMenuItem::undo(app, None)?,
            &PredefinedMenuItem::redo(app, None)?,
            &PredefinedMenuItem::separator(app)?,
            &PredefinedMenuItem::cut(app, None)?,
            &PredefinedMenuItem::copy(app, None)?,
            &PredefinedMenuItem::paste(app, None)?,
            &PredefinedMenuItem::select_all(app, None)?,
        ],
    )?;
    Menu::with_items(app, &[&app_menu, &edit_menu])
}

fn on_menu(app: &AppHandle, id: &str) {
    match id {
        MENU_OPEN_BROWSER => open_in_browser(app),
        MENU_SHOW_WORKSPACE => open_folder(app, current_paths(app).map(|p| p.workspace)),
        MENU_SHOW_LOGS => open_folder(app, current_paths(app).map(|p| p.logs)),
        MENU_SHOW_DOWNLOADS => open_folder(app, Some(downloads_folder())),
        MENU_MOVE_WORKSPACE => move_workspace(app.clone()),
        MENU_QUIT => quit(app),
        #[cfg(feature = "updater")]
        MENU_CHECK_UPDATES => updater::check_in_background(app.clone(), true),
        #[cfg(feature = "updater")]
        MENU_APPLY_UPDATE => updater::apply_in_background(app.clone()),
        #[cfg(feature = "updater")]
        MENU_BETA_UPDATES => updater::toggle_beta(app),
        _ => {}
    }
}

pub fn run() {
    let port = Arc::new(AtomicU16::new(0));
    let builder = tauri::Builder::default()
        // Must be the first plugin: a second launch focuses this window and exits.
        .plugin(tauri_plugin_single_instance::init(|app, _argv, _cwd| {
            if let Some(w) = main_window(app) {
                let _ = w.unminimize();
                let _ = w.show();
                let _ = w.set_focus();
            }
        }))
        .plugin(tauri_plugin_opener::init())
        .plugin(tauri_plugin_dialog::init());
    #[cfg(feature = "updater")]
    let builder = builder.plugin(tauri_plugin_updater::Builder::new().build());

    let app = builder
        .manage(Desktop {
            inner: Mutex::new(Inner::default()),
            port: port.clone(),
            views: Mutex::default(),
            #[cfg(feature = "updater")]
            updates: updater::State::default(),
        })
        .menu(|app| build_menu(app))
        .on_menu_event(|app, event| on_menu(app, event.id().as_ref()))
        .setup(move |app| {
            let handle = app.handle().clone();
            #[cfg(target_os = "macos")]
            let _ = notify_rust::set_application(&handle.config().identifier);
            let window = tauri::window::WindowBuilder::new(&handle, FRAME)
                .title("IBK-openBIM")
                .inner_size(1440.0, 900.0)
                .min_inner_size(960.0, 600.0);
            // macOS: a content view that starts below the title bar (WebKit insets the page otherwise).
            #[cfg(target_os = "macos")]
            let window = window.title_bar_style(tauri::TitleBarStyle::Transparent);
            let window = window.build()?;
            let size: LogicalSize<f64> = window.inner_size()?.to_logical(window.scale_factor()?);
            let app_view = wire!(
                tauri::webview::WebviewBuilder::new(WINDOW, WebviewUrl::External(splash_url("starting"))).auto_resize(),
                &handle
            );
            window.add_child(app_view, LogicalPosition::new(0.0, 0.0), size)?;
            log_line(&handle, &format!("IBK-openBIM {} starting", handle.package_info().version));
            #[cfg(feature = "updater")]
            updater::spawn_loop(handle.clone());
            let watcher = handle.clone();
            std::thread::spawn(move || start(&handle));
            std::thread::spawn(move || watch_server(watcher));
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("error while building the IBK-openBIM app");

    app.run(|app, event| {
        if let RunEvent::Exit = event {
            if let Ok(mut inner) = app.state::<Desktop>().inner.lock() {
                inner.shutting_down = true;
            }
            stop(app);
        }
    });
}

/// In-app updates (feature `updater`): check at start and every 6 hours, download in the background, then show
/// "Update available — Restart to update" (banner in the page, menu item, notification). Nothing restarts until
/// the person chooses to: then the page leaves the canvas (flushing a pending save), the server stops cleanly,
/// the update is installed and the app restarts.
#[cfg(feature = "updater")]
mod updater {
    use super::*;
    use crate::updates::{self, Channel};
    use tauri::menu::{CheckMenuItem, IsMenuItem};
    use tauri_plugin_updater::{Update, UpdaterExt};

    pub struct Ready {
        update: Update,
        bytes: Vec<u8>,
    }

    #[derive(Default)]
    pub struct State {
        ready: Mutex<Option<Ready>>,
        apply_item: Mutex<Option<MenuItem<tauri::Wry>>>,
        beta_item: Mutex<Option<CheckMenuItem<tauri::Wry>>>,
        checking: std::sync::atomic::AtomicBool,
        applying: std::sync::atomic::AtomicBool,
    }

    pub fn is_ready(app: &AppHandle) -> bool {
        app.state::<Desktop>().updates.ready.lock().map(|r| r.is_some()).unwrap_or(false)
    }

    fn settings_file(app: &AppHandle) -> Option<PathBuf> {
        current_paths(app).map(|p| p.settings_file).or_else(|| DesktopPaths::for_current_user().ok().map(|p| p.settings_file))
    }

    fn beta_enabled(app: &AppHandle) -> bool {
        settings_file(app).map(|f| Settings::load(&f).beta_updates).unwrap_or(false)
    }

    pub fn menu_items(app: &AppHandle) -> tauri::Result<Vec<Box<dyn IsMenuItem<tauri::Wry>>>> {
        let state = app.state::<Desktop>();
        let apply = MenuItem::with_id(app, MENU_APPLY_UPDATE, "Restart to update", false, None::<&str>)?;
        let beta = CheckMenuItem::with_id(app, MENU_BETA_UPDATES, "Beta updates", true, beta_enabled(app), None::<&str>)?;
        *state.updates.apply_item.lock().unwrap() = Some(apply.clone());
        *state.updates.beta_item.lock().unwrap() = Some(beta.clone());
        Ok(vec![
            Box::new(PredefinedMenuItem::separator(app)?),
            Box::new(MenuItem::with_id(app, MENU_CHECK_UPDATES, "Check for updates…", true, None::<&str>)?),
            Box::new(apply),
            Box::new(beta),
        ])
    }

    fn pubkey(app: &AppHandle) -> String {
        app.config()
            .plugins
            .0
            .get("updater")
            .and_then(|v| v.get("pubkey"))
            .and_then(|v| v.as_str())
            .unwrap_or_default()
            .to_string()
    }

    pub fn toggle_beta(app: &AppHandle) {
        let state = app.state::<Desktop>();
        let on = state.updates.beta_item.lock().unwrap().as_ref().and_then(|i| i.is_checked().ok()).unwrap_or(false);
        if let Some(file) = settings_file(app) {
            let mut settings = Settings::load(&file);
            settings.beta_updates = on;
            if let Err(e) = settings.save(&file) {
                log_line(app, &format!("could not save the beta setting: {e}"));
            }
        }
        log_line(app, &format!("beta updates {}", if on { "on" } else { "off" }));
        if on {
            check_in_background(app.clone(), false);
        }
    }

    pub fn spawn_loop(app: AppHandle) {
        std::thread::spawn(move || {
            std::thread::sleep(Duration::from_secs(
                std::env::var("OTP_UPDATE_FIRST_CHECK_S").ok().and_then(|v| v.parse().ok()).unwrap_or(3),
            ));
            loop {
                check(&app, false);
                std::thread::sleep(updates::CHECK_EVERY);
            }
        });
    }

    pub fn check_in_background(app: AppHandle, manual: bool) {
        std::thread::spawn(move || check(&app, manual));
    }

    fn tell(app: &AppHandle, manual: bool, message: &str) {
        log_line(app, message);
        if manual {
            app.dialog().message(message).title("Updates").show(|_| {});
        }
    }

    fn check(app: &AppHandle, manual: bool) {
        let state = app.state::<Desktop>();
        if state.updates.checking.swap(true, Ordering::SeqCst) {
            return;
        }
        struct Done<'a>(&'a std::sync::atomic::AtomicBool);
        impl Drop for Done<'_> {
            fn drop(&mut self) {
                self.0.store(false, Ordering::SeqCst);
            }
        }
        let _done = Done(&state.updates.checking);

        if !updates::pubkey_configured(&pubkey(app)) {
            return tell(app, manual, "Updates are not set up in this build (no updater key).");
        }
        if let Some(ready) = state.updates.ready.lock().unwrap().as_ref() {
            return tell(app, manual, &format!("IBK-openBIM {} is ready: choose Restart to update.", ready.update.version));
        }
        let base = std::env::var("OTP_UPDATE_BASE_URL").ok();
        let repo = option_env!("OTP_UPDATE_REPO").unwrap_or(updates::DEFAULT_REPO);
        // Anonymous install count: the update server is asked first (with the install ID) at most once a day and only
        // while the person allows it; GitHub is the fallback and never gets the ID.
        let file = settings_file(app);
        let mut settings = file.as_ref().map(|f| Settings::load(f)).unwrap_or_default();
        if settings.sync_install_id() {
            if let Some(f) = &file {
                let _ = settings.save(f);
            }
        }
        let now = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_secs()).unwrap_or(0);
        let platform = updates::platform_base(std::env::var("OTP_UPDATE_PLATFORM_URL").ok().as_deref(), base.as_deref());
        let platform_due = updates::platform_due(settings.last_platform_check, now);
        let mut platform_answered = false;
        let mut offers: Vec<(Channel, Update)> = Vec::new();
        let mut failed: Vec<&'static str> = Vec::new();
        for &channel in updates::channels(settings.beta_updates) {
            let mut found: Option<Result<Option<Update>, String>> = None;
            for endpoint in updates::endpoints(channel, repo, base.as_deref(), platform.as_deref(), settings.id_to_send(), platform_due) {
                let answer = endpoint
                    .url
                    .parse()
                    .map_err(|e: url::ParseError| e.to_string())
                    .and_then(|url| app.updater_builder().endpoints(vec![url]).map_err(|e| e.to_string()))
                    .and_then(|b| match &endpoint.install_id {
                        Some(id) => b.header(updates::INSTALL_HEADER, id.as_str()).map_err(|e| e.to_string()),
                        None => Ok(b),
                    })
                    .and_then(|b| b.timeout(Duration::from_secs(30)).build().map_err(|e| e.to_string()))
                    .and_then(|u| tauri::async_runtime::block_on(u.check()).map_err(|e| e.to_string()));
                match answer {
                    Ok(update) => {
                        platform_answered |= endpoint.platform;
                        found = Some(Ok(update));
                        break;
                    }
                    Err(e) if endpoint.platform => {
                        log_line(app, &format!("update check ({}) via the update server failed: {e}; trying GitHub", channel.manifest_name()));
                    }
                    Err(e) => found = Some(Err(e)),
                }
            }
            match found {
                Some(Ok(Some(mut update))) => {
                    // The updater sends its request headers on the download as well. The install ID is for the
                    // update server's manifest only: never to the host that serves the installer.
                    update.headers.remove(updates::INSTALL_HEADER);
                    offers.push((channel, update));
                }
                Some(Ok(None)) => log_line(app, &format!("update check ({}): nothing newer", channel.manifest_name())),
                Some(Err(e)) => {
                    log_line(app, &format!("update check ({}) failed: {e}", channel.manifest_name()));
                    failed.push(channel.manifest_name());
                }
                None => {
                    log_line(app, &format!("update check ({}) failed: no answer", channel.manifest_name()));
                    failed.push(channel.manifest_name());
                }
            }
        }
        if platform_answered {
            if let Some(f) = &file {
                let mut latest = Settings::load(f);
                latest.last_platform_check = Some(now);
                let _ = latest.save(f);
            }
        }
        let best = updates::newest(offers.iter().map(|(_, u)| u.version.as_str())).map(str::to_owned);
        let Some((channel, update)) = best.and_then(|v| offers.into_iter().find(|(_, u)| u.version == v)) else {
            // Never say "up to date" when a channel could not be checked.
            return tell(app, manual, &updates::no_update_message(&app.package_info().version.to_string(), &failed));
        };
        log_line(app, &format!("update {} available ({:?}); downloading", update.version, channel));
        let bytes = match tauri::async_runtime::block_on(update.download(|_, _| {}, || {})) {
            Ok(bytes) => bytes,
            Err(e) => return tell(app, manual, &format!("The update {} could not be downloaded: {e}", update.version)),
        };
        let version = update.version.clone();
        *state.updates.ready.lock().unwrap() = Some(Ready { update, bytes });
        log_line(app, &format!("update {version} downloaded and verified; waiting for Restart to update"));
        announce(app, &version);
    }

    fn announce(app: &AppHandle, version: &str) {
        let state = app.state::<Desktop>();
        if let Some(item) = state.updates.apply_item.lock().unwrap().as_ref() {
            let _ = item.set_text(format!("Restart to update to {version}"));
            let _ = item.set_enabled(true);
        }
        if let Some(w) = window(app) {
            let _ = w.eval(updates::banner_js(version));
        }
        let mut note = notify_rust::Notification::new();
        note.summary("Update available").body(&format!("IBK-openBIM {version} is ready. Restart to update when it suits you.")).appname("IBK-openBIM");
        let _ = note.show();
    }

    /// After a page loaded (in the app's webview or a popup): show the update banner when one is ready.
    pub fn show_banner_if_ready(app: &AppHandle, label: &str) {
        let Some(window) = app.get_webview(label) else { return };
        let version = app.state::<Desktop>().updates.ready.lock().ok().and_then(|r| r.as_ref().map(|r| r.update.version.clone()));
        if let (Some(version), Ok(url)) = (version, window.url()) {
            if url.scheme() == "http" {
                let _ = window.eval(updates::banner_js(&version));
            }
        }
    }

    pub fn apply_in_background(app: AppHandle) {
        std::thread::spawn(move || apply(&app));
    }

    fn apply(app: &AppHandle) {
        let state = app.state::<Desktop>();
        if state.updates.ready.lock().unwrap().is_none() || state.updates.applying.swap(true, Ordering::SeqCst) {
            return;
        }
        let version = state.updates.ready.lock().unwrap().as_ref().map(|r| r.update.version.clone()).unwrap_or_default();
        log_line(app, &format!("installing update {version}: flushing the page, stopping the server"));
        // 1. Leave the canvas inside the app: React unmounts it and flushes a pending save.
        if let Some(w) = window(app) {
            let _ = w.eval(updates::FLUSH_JS);
        }
        for (label, w) in app.webview_windows() {
            if label.starts_with(POPUP_PREFIX) {
                let _ = w.close();
            }
        }
        std::thread::sleep(Duration::from_secs(3));
        // 2. Stop the server gracefully (in-flight requests finish) and release the workspace.
        show_splash(app, "updating");
        if let Ok(mut inner) = state.inner.lock() {
            inner.shutting_down = true;
        }
        stop(app);
        // 3. Install (verifies the signature again), then restart into the new version.
        let result = state.updates.ready.lock().unwrap().as_ref().map(|r| r.update.install(&r.bytes));
        match result {
            Some(Ok(())) => {
                log_line(app, &format!("update {version} installed; restarting"));
                app.request_restart();
            }
            Some(Err(e)) => {
                log_line(app, &format!("update {version} failed to install: {e}"));
                app.dialog()
                    .message(format!("The update could not be installed: {e}\nIBK-openBIM keeps running the current version."))
                    .kind(MessageDialogKind::Error)
                    .blocking_show();
                if let Ok(mut inner) = state.inner.lock() {
                    inner.shutting_down = false;
                }
                state.updates.applying.store(false, Ordering::SeqCst);
                show_splash(app, "starting");
                start(app);
            }
            None => state.updates.applying.store(false, Ordering::SeqCst),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_the_local_server_and_splash_stay_in_the_window() {
        let ok = |s: &str, port| is_app_url(&Url::parse(s).unwrap(), port);
        assert!(ok("http://127.0.0.1:4000/projects", 4000));
        assert!(!ok("http://127.0.0.1:4001/", 4000), "another local port");
        assert!(!ok("http://127.0.0.1:4000/", 0), "server stopped");
        assert!(!ok("http://localhost:4000/", 4000));
        assert!(!ok("https://example.com/", 4000));
        assert!(ok("tauri://localhost/index.html#starting", 0));
        assert!(ok("http://tauri.localhost/index.html#error=x", 0));
    }

    #[test]
    fn new_windows_stay_in_the_app_or_go_to_the_browser() {
        let policy = |s: &str, port| new_window_policy(&Url::parse(s).unwrap(), port);
        // Estimate PDFs, spec sources, "Open the original": app pages in a popup with the same session.
        assert_eq!(policy("http://127.0.0.1:4000/api/projects/p/versions/v/pdf", 4000), NewWindow::Popup);
        // Print previews built in the page (wall elevations) open as blob URLs and need their opener.
        assert_eq!(policy("blob:http://127.0.0.1:4000/5f0c", 4000), NewWindow::Popup);
        assert_eq!(policy("about:blank", 4000), NewWindow::Popup);
        // Vendor instructions, assistant citations, Gmail/Outlook drafts: the default browser.
        assert_eq!(policy("https://mail.google.com/mail/?view=cm", 4000), NewWindow::Browser);
        assert_eq!(policy("mailto:pm@example.com", 4000), NewWindow::Browser);
        assert_eq!(policy("http://127.0.0.1:4001/", 4000), NewWindow::Browser, "another local server is not the app");
        assert_eq!(policy("file:///etc/passwd", 4000), NewWindow::Deny);
        assert_eq!(policy("javascript:alert(1)", 4000), NewWindow::Deny);
    }

    #[test]
    fn downloads_get_a_free_name_and_never_a_path() {
        let dir = tempfile::tempdir().unwrap();
        assert_eq!(unique_in(dir.path(), "bid.pdf"), dir.path().join("bid.pdf"));
        std::fs::write(dir.path().join("bid.pdf"), b"").unwrap();
        std::fs::write(dir.path().join("bid (1).pdf"), b"").unwrap();
        assert_eq!(unique_in(dir.path(), "bid.pdf"), dir.path().join("bid (2).pdf"));
        assert_eq!(unique_in(dir.path(), "../../etc/passwd"), dir.path().join("....etcpasswd"));
        assert_eq!(unique_in(dir.path(), ""), dir.path().join("download"));
        assert_eq!(unique_in(dir.path(), ".."), dir.path().join("download"));
    }

    #[test]
    fn linux_views_app_pdfs_and_saves_everything_else() {
        let u = |s: &str| Url::parse(s).unwrap();
        let pdf = std::path::Path::new("/d/estimate.PDF");
        let csv = std::path::Path::new("/d/estimate.csv");
        let app_pdf = u("http://127.0.0.1:4000/api/projects/p/versions/v/pdf");
        assert_eq!(download_kind(&app_pdf, pdf, 4000, true), DownloadKind::ViewPdf);
        assert_eq!(download_kind(&app_pdf, pdf, 4000, false), DownloadKind::Save, "inline viewers on Windows/macOS");
        assert_eq!(download_kind(&app_pdf, csv, 4000, true), DownloadKind::Save);
        // The page's own "Download PDF" buttons are blob downloads: the person asked for a file.
        assert_eq!(download_kind(&u("blob:http://127.0.0.1:4000/9a1"), pdf, 4000, true), DownloadKind::Save);
        assert_eq!(download_kind(&u("http://127.0.0.1:4001/x.pdf"), pdf, 4000, true), DownloadKind::Save);
        assert_eq!(download_kind(&app_pdf, pdf, 0, true), DownloadKind::Save, "server stopped");
    }

    #[test]
    fn error_fragment_is_encoded() {
        let f = error_fragment("a & b", Some(&PathBuf::from("/l/backend.log")), "line1\nline2");
        assert_eq!(f, "error=a%20%26%20b&log=%2Fl%2Fbackend.log&detail=line1%0Aline2");
    }
}
