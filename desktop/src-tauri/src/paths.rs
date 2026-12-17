//! Per-user locations and the runtime the backend is started with.
//!
//! | what | Windows | macOS | Linux |
//! |---|---|---|---|
//! | workspace (default) | `%LOCALAPPDATA%\OpenTakeoff\workspace` | `~/Library/Application Support/OpenTakeoff/workspace` | `$XDG_DATA_HOME/OpenTakeoff/workspace` |
//! | cache (`OTP_CACHE_DIR`) | `%LOCALAPPDATA%\OpenTakeoff\Cache` | `~/Library/Caches/OpenTakeoff` | `$XDG_CACHE_HOME/OpenTakeoff` |
//! | logs | `%LOCALAPPDATA%\OpenTakeoff\logs` | `~/Library/Logs/OpenTakeoff` | `$XDG_STATE_HOME/OpenTakeoff/logs` |
//! | settings (`desktop.json`) | `%APPDATA%\OpenTakeoff` | `~/Library/Application Support/OpenTakeoff` | `$XDG_CONFIG_HOME/OpenTakeoff` |
//!
//! The cache matches the backend's own per-user default, so a browser-only run and the desktop app share it.

use serde::{Deserialize, Serialize};
use std::fs;
use std::io;
use std::path::{Path, PathBuf};

// Preserved as "OpenTakeoff" so existing %LOCALAPPDATA%\OpenTakeoff\workspace user projects stay intact on upgrade.
pub const APP_DIR_NAME: &str = "OpenTakeoff";
const SETTINGS_FILE: &str = "desktop.json";

/// Where this install keeps its data. Built once at start; `workspace` changes after "Move workspace…".
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct DesktopPaths {
    pub workspace: PathBuf,
    pub cache: PathBuf,
    pub logs: PathBuf,
    pub settings_file: PathBuf,
    /// Content-addressed writable runtime overlay (`<local_data>/OpenTakeoff/runtime` or `<OTP_DESKTOP_HOME>/runtime`).
    pub runtime_dir: PathBuf,
}

/// The few settings the shell keeps on disk. No secrets here: those are in the OS keychain.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Settings {
    /// A workspace the person moved away from the default location.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub workspace: Option<PathBuf>,
    /// Menu → Beta updates: also offer builds from the beta channel.
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub beta_updates: bool,
    /// "Help improve IBK-openBIM": send an anonymous install ID with the daily update check. On unless turned off.
    #[serde(default = "yes", skip_serializing_if = "is_true")]
    pub send_install_id: bool,
    /// The random install ID (UUID v4). Exists only while `send_install_id` is on; deleted when it is turned off.
    /// Not tied to an account, a workspace or anything the person made.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub install_id: Option<String>,
    /// The first-run notice about the install ID was shown.
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub usage_notice_seen: bool,
    /// Unix time of the last update check that went to the update server (it is asked at most once a day).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub last_platform_check: Option<u64>,
}

fn yes() -> bool {
    true
}

fn is_true(v: &bool) -> bool {
    *v
}

impl Default for Settings {
    fn default() -> Self {
        Settings {
            workspace: None,
            beta_updates: false,
            send_install_id: true,
            install_id: None,
            usage_notice_seen: false,
            last_platform_check: None,
        }
    }
}

/// A random UUID v4 (the anonymous install ID).
pub fn new_install_id() -> String {
    let mut b = [0u8; 16];
    getrandom::getrandom(&mut b).expect("no secure random source");
    b[6] = (b[6] & 0x0f) | 0x40;
    b[8] = (b[8] & 0x3f) | 0x80;
    let h: String = b.iter().map(|x| format!("{x:02x}")).collect();
    format!("{}-{}-{}-{}-{}", &h[0..8], &h[8..12], &h[12..16], &h[16..20], &h[20..32])
}

impl Settings {
    pub fn load(file: &Path) -> Settings {
        fs::read(file).ok().and_then(|raw| serde_json::from_slice(&raw).ok()).unwrap_or_default()
    }

    /// Bring the install ID in line with the choice: on and no ID yet → make one; off → delete it. True when it changed.
    pub fn sync_install_id(&mut self) -> bool {
        match (self.send_install_id, self.install_id.is_some()) {
            (true, false) => {
                self.install_id = Some(new_install_id());
                true
            }
            (false, true) => {
                self.install_id = None;
                true
            }
            _ => false,
        }
    }

    /// The ID to send, only while the person allows it.
    pub fn id_to_send(&self) -> Option<&str> {
        if self.send_install_id { self.install_id.as_deref() } else { None }
    }

    /// Write atomically (temp file + rename), so a crash never leaves half a settings file.
    pub fn save(&self, file: &Path) -> io::Result<()> {
        if let Some(parent) = file.parent() {
            fs::create_dir_all(parent)?;
        }
        let tmp = file.with_extension("json.tmp");
        fs::write(&tmp, serde_json::to_vec_pretty(self).map_err(io::Error::other)?)?;
        fs::rename(&tmp, file)
    }
}

fn base(dir: Option<PathBuf>, what: &str) -> io::Result<PathBuf> {
    dir.map(|d| d.join(APP_DIR_NAME))
        .ok_or_else(|| io::Error::new(io::ErrorKind::NotFound, format!("no per-user {what} directory on this system")))
}

impl DesktopPaths {
    /// The per-user defaults for this OS, with the workspace from `desktop.json` when the person moved it.
    /// `OTP_DESKTOP_HOME` (tests, portable runs) puts everything under one folder instead.
    pub fn for_current_user() -> io::Result<DesktopPaths> {
        if let Some(home) = std::env::var_os("OTP_DESKTOP_HOME").filter(|v| !v.is_empty()) {
            return Ok(DesktopPaths::under(Path::new(&home)));
        }
        let data = base(dirs::data_local_dir(), "data")?;
        let cache = if cfg!(windows) { base(dirs::cache_dir(), "cache")?.join("Cache") } else { base(dirs::cache_dir(), "cache")? };
        let logs = if cfg!(target_os = "macos") {
            dirs::home_dir().map(|h| h.join("Library/Logs").join(APP_DIR_NAME)).unwrap_or_else(|| data.join("logs"))
        } else if cfg!(windows) {
            data.join("logs")
        } else {
            base(dirs::state_dir(), "state").map(|d| d.join("logs")).unwrap_or_else(|_| data.join("logs"))
        };
        let settings_file = base(dirs::config_dir(), "config")?.join(SETTINGS_FILE);
        let runtime_dir = data.join("runtime");
        let mut paths = DesktopPaths { workspace: data.join("workspace"), cache, logs, settings_file, runtime_dir };
        paths.apply_settings();
        Ok(paths)
    }

    /// Everything under one root (portable layout).
    pub fn under(root: &Path) -> DesktopPaths {
        let mut paths = DesktopPaths {
            workspace: root.join("workspace"),
            cache: root.join("cache"),
            logs: root.join("logs"),
            settings_file: root.join(SETTINGS_FILE),
            runtime_dir: root.join("runtime"),
        };
        paths.apply_settings();
        paths
    }

    fn apply_settings(&mut self) {
        if let Some(moved) = Settings::load(&self.settings_file).workspace {
            self.workspace = moved;
        }
    }

    pub fn backend_log(&self) -> PathBuf {
        self.logs.join("backend.log")
    }

    pub fn create_dirs(&self) -> io::Result<()> {
        fs::create_dir_all(&self.workspace)?;
        fs::create_dir_all(&self.cache)?;
        fs::create_dir_all(&self.logs)
    }
}

/// The Python, backend and tools the server runs with.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Runtime {
    pub python: PathBuf,
    /// `backend/` (the server's cwd). Its parent holds `rules/`, `mcp/` and `frontend/` like the repository.
    pub backend_dir: PathBuf,
    /// `desktop/python/otp_desktop_entry.py` or `<app>/desktop/otp_desktop_entry.py`.
    pub entry: PathBuf,
    /// Bundled Node binary (`OTP_NODE`), when there is one.
    pub node: Option<PathBuf>,
    /// The self-contained opentakeoff-mcp server shipped with the app (`OTP_MCP_BUNDLE_DIR`), when there is one.
    pub mcp_bundle: Option<PathBuf>,
    /// Bundled ACadSharp DWG->DXF converter (`OTP_DWG2DXF`), when present.
    pub dwg2dxf: Option<PathBuf>,
    /// Active patched `frontend_static` directory (or bundled `backend/static` when `app_code` is overlaid), passed via `OTP_STATIC_DIR`.
    pub static_dir: Option<PathBuf>,
    /// Active patched `python_deps` site-packages overlay directory, passed via `PYTHONPATH`.
    pub python_deps: Option<PathBuf>,
    /// Active patched release version from `active.json` (overrides `CARGO_PKG_VERSION` for `OTP_APP_VERSION`).
    pub active_version: Option<String>,
    pub bundled: bool,
}

fn first_existing(candidates: impl IntoIterator<Item = PathBuf>) -> Option<PathBuf> {
    candidates.into_iter().find(|p| p.is_file())
}

fn venv_python(venv: &Path) -> PathBuf {
    if cfg!(windows) { venv.join("Scripts").join("python.exe") } else { venv.join("bin").join("python") }
}

/// Strip Windows' `\\?\` extended-length verbatim path prefix (`\\?\C:\...` -> `C:\...`,
/// `\\?\UNC\server\share\...` -> `\\server\share\...`) so paths work in CLIs and MCP JSON configs.
pub fn clean_verbatim_path(path: PathBuf) -> PathBuf {
    let Some(s) = path.to_str() else {
        return path;
    };
    let Some(rest) = s.strip_prefix(r"\\?\") else {
        return path;
    };
    if rest.len() >= 4 && rest[..4].eq_ignore_ascii_case(r"UNC\") {
        return PathBuf::from(format!(r"\\{}", &rest[4..]));
    }
    let mut chars = rest.chars();
    if matches!((chars.next(), chars.next(), chars.next()), (Some(d), Some(':'), Some('\\' | '/')) if d.is_ascii_alphabetic()) {
        return PathBuf::from(rest);
    }
    path
}

fn env_path(name: &str) -> Option<PathBuf> {
    std::env::var_os(name).filter(|v| !v.is_empty()).map(|v| clean_verbatim_path(PathBuf::from(v)))
}

fn apply_overlay_to_runtime(runtime: &mut Runtime, resources: &Path, runtime_dir: &Path) -> bool {
    let runtime_dir = match std::path::absolute(runtime_dir) {
        Ok(p) => clean_verbatim_path(p),
        Err(_) => return false,
    };

    // Check bundled version FIRST so a newer full installer immediately cleans stale pre-reinstall
    // staged.json / active.json overlays instead of promoting them or leaving them to leak into future diffs.
    let (build_info_ver, _) = crate::patch_updater::bundled_layer_hashes(resources);
    let bundled_ver = build_info_ver.as_deref().unwrap_or(env!("CARGO_PKG_VERSION"));
    crate::patch_updater::prune_stale_overlays(&runtime_dir, bundled_ver);

    // Promote any ready non-shell_bin staged delta release automatically on app launch.
    if let Some(staged) = crate::patch_updater::read_staged(&runtime_dir) {
        if !staged.shell_bin_changed && !crate::patch_updater::is_older_than_bundled(&staged.version, bundled_ver) {
            let _ = crate::patch_updater::promote_staged(&runtime_dir);
        }
    }

    let mut active = match crate::patch_updater::read_active(&runtime_dir) {
        Some(a) => a,
        None => return false,
    };

    if crate::patch_updater::is_version_failed(&runtime_dir, &active.version) {
        let _ = crate::patch_updater::rollback_active(&runtime_dir, &active.version);
        active = match crate::patch_updater::read_active(&runtime_dir) {
            Some(a) => a,
            None => return false,
        };
    }

    if crate::patch_updater::is_older_than_bundled(&active.version, bundled_ver) {
        crate::patch_updater::prune_stale_overlays(&runtime_dir, bundled_ver);
        return false;
    }

    if crate::patch_updater::validate_release_layers(&runtime_dir, &active).is_err() {
        return false;
    }

    // Validate every overlaid target before mutating `runtime` so a corrupt overlay never applies partially.
    let mut next_backend = runtime.backend_dir.clone();
    let mut next_entry = runtime.entry.clone();
    let mut next_static = runtime.static_dir.clone();
    let mut next_mcp = runtime.mcp_bundle.clone();
    let mut next_python_deps = runtime.python_deps.clone();
    let mut next_dwg = runtime.dwg2dxf.clone();

    if let Some(app_layer) = active.layers.get("app_code") {
        let dir = runtime_dir.join(&app_layer.rel_path);
        let backend_dir = dir.join("backend");
        let entry = dir.join("desktop").join("otp_desktop_entry.py");
        if !backend_dir.join("local_server.py").is_file() || !entry.is_file() {
            return false;
        }
        next_backend = backend_dir;
        next_entry = entry;
        // `app_code` omits `backend/static/`; preserve bundled static unless `frontend_static` overrides it below.
        let base_static = resources.join("app").join("backend").join("static");
        if base_static.is_dir() {
            next_static = Some(base_static);
        }
    }

    if let Some(fe_layer) = active.layers.get("frontend_static") {
        let dir = runtime_dir.join(&fe_layer.rel_path);
        let candidate = if dir.join("index.html").is_file() {
            Some(dir)
        } else if dir.join("static").join("index.html").is_file() {
            Some(dir.join("static"))
        } else {
            None
        };
        let Some(static_dir) = candidate else {
            return false;
        };
        next_static = Some(static_dir);
    }

    if let Some(mcp_layer) = active.layers.get("mcp_server") {
        let dir = runtime_dir.join(&mcp_layer.rel_path);
        if !dir.join("index.js").is_file() {
            return false;
        }
        next_mcp = Some(dir);
    }

    if let Some(py_layer) = active.layers.get("python_deps") {
        let dir = runtime_dir.join(&py_layer.rel_path);
        if !dir.is_dir() {
            return false;
        }
        next_python_deps = Some(dir);
    }

    if let Some(dwg_layer) = active.layers.get("dwg2dxf") {
        let dir = runtime_dir.join(&dwg_layer.rel_path);
        let found = if cfg!(windows) {
            first_existing([dir.join("dwg2dxf.exe"), dir.join("Dwg2Dxf.exe")])
        } else {
            first_existing([dir.join("dwg2dxf")])
        };
        let Some(exe) = found else {
            return false;
        };
        next_dwg = Some(exe);
    }

    runtime.backend_dir = next_backend;
    runtime.entry = next_entry;
    runtime.static_dir = next_static;
    runtime.mcp_bundle = next_mcp;
    runtime.python_deps = next_python_deps;
    runtime.dwg2dxf = next_dwg;
    runtime.active_version = Some(active.version);
    true
}

impl Runtime {
    /// The runtime inside an installed app: `<resources>/python`, `<resources>/app/{backend,…}`, `<resources>/node`.
    /// Layout written by `desktop/scripts/assemble-resources.*`.
    pub fn bundled(resources: &Path) -> Option<Runtime> {
        // Absolute (the server runs with cwd = backend/), without Windows' \\?\ verbatim prefix.
        let resources = &clean_verbatim_path(std::path::absolute(resources).ok()?);
        let python_root = resources.join("python");
        let python = if cfg!(windows) {
            first_existing([python_root.join("python.exe")])
        } else {
            first_existing([python_root.join("bin").join("python3"), python_root.join("bin").join("python")])
        }?;
        let backend_dir = resources.join("app").join("backend");
        let entry = resources.join("app").join("desktop").join("otp_desktop_entry.py");
        if !backend_dir.join("local_server.py").is_file() || !entry.is_file() {
            return None;
        }
        let node_root = resources.join("node");
        let node = if cfg!(windows) {
            first_existing([node_root.join("node.exe")])
        } else {
            first_existing([node_root.join("bin").join("node")])
        };
        let mcp = resources.join("mcp-server");
        let mcp_bundle = mcp.join("index.js").is_file().then_some(mcp);
        let dwg_dir = resources.join("dwg2dxf");
        let dwg2dxf = if cfg!(windows) {
            first_existing([dwg_dir.join("dwg2dxf.exe"), dwg_dir.join("Dwg2Dxf.exe")])
        } else {
            first_existing([dwg_dir.join("dwg2dxf")])
        };
        Some(Runtime {
            python,
            backend_dir,
            entry,
            node,
            mcp_bundle,
            dwg2dxf,
            static_dir: None,
            python_deps: None,
            active_version: None,
            bundled: true,
        })
    }

    /// Development: the repository checkout and a local virtualenv. The Python is, in order: `OTP_DESKTOP_PYTHON`,
    /// the active `VIRTUAL_ENV`, `backend/.venv`, `.venv` at the repo root, then `python3`/`python` on PATH.
    pub fn development(repo_root: &Path) -> Option<Runtime> {
        let repo_root = &clean_verbatim_path(std::path::absolute(repo_root).ok()?);
        let backend_dir = repo_root.join("backend");
        let entry = repo_root.join("desktop").join("python").join("otp_desktop_entry.py");
        if !backend_dir.join("local_server.py").is_file() || !entry.is_file() {
            return None;
        }
        let python = env_path("OTP_DESKTOP_PYTHON")
            .or_else(|| first_existing(env_path("VIRTUAL_ENV").map(|v| venv_python(&v))))
            .or_else(|| first_existing([venv_python(&backend_dir.join(".venv")), venv_python(&repo_root.join(".venv"))]))
            .unwrap_or_else(|| PathBuf::from(if cfg!(windows) { "python" } else { "python3" }));
        Some(Runtime {
            python,
            backend_dir,
            entry,
            node: env_path("OTP_NODE"),
            mcp_bundle: env_path("OTP_MCP_BUNDLE_DIR"),
            dwg2dxf: env_path("OTP_DWG2DXF"),
            static_dir: env_path("OTP_STATIC_DIR"),
            python_deps: None,
            active_version: None,
            bundled: false,
        })
    }

    /// Bundled runtime overlaid with any active/staged delta layers under `runtime_dir`, falling back to
    /// the development checkout when no bundled runtime exists.
    pub fn resolve_with_overlay(resources: Option<&Path>, runtime_dir: Option<&Path>) -> Result<Runtime, String> {
        if let Some(res) = resources {
            if let Some(mut runtime) = Runtime::bundled(res) {
                let abs_res = clean_verbatim_path(std::path::absolute(res).unwrap_or_else(|_| res.to_path_buf()));
                if let Some(rd) = runtime_dir {
                    apply_overlay_to_runtime(&mut runtime, &abs_res, rd);
                }
                if let Some(python) = env_path("OTP_DESKTOP_PYTHON") {
                    runtime.python = python;
                }
                return Ok(runtime);
            }
        }
        let repo = env_path("OTP_DESKTOP_REPO").unwrap_or_else(dev_repo_root);
        Runtime::development(&repo).ok_or_else(|| {
            format!(
                "no backend found: the app's resources have no bundled runtime and {} is not an IBK-openBIM checkout \
                 (set OTP_DESKTOP_REPO, or build the resources with desktop/scripts/assemble-resources)",
                repo.display()
            )
        })
    }

    /// Bundled when the resources hold a runtime (applying the current user's delta runtime overlay if present),
    /// else the development checkout (`OTP_DESKTOP_REPO`, or the repository this crate was built from).
    /// `OTP_DESKTOP_PYTHON` overrides the interpreter either way.
    pub fn resolve(resources: Option<&Path>) -> Result<Runtime, String> {
        let runtime_dir = DesktopPaths::for_current_user().ok().map(|p| p.runtime_dir);
        Runtime::resolve_with_overlay(resources, runtime_dir.as_deref())
    }
}

/// The repository this crate sits in (`desktop/src-tauri/../..`): the development fallback.
pub fn dev_repo_root() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("..").join("..")
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::patch_updater::{self, ActiveLayer, ReleaseState};
    use std::collections::BTreeMap;

    #[test]
    fn settings_round_trip_and_moved_workspace_applies() {
        let dir = tempfile::tempdir().unwrap();
        let paths = DesktopPaths::under(dir.path());
        assert_eq!(paths.workspace, dir.path().join("workspace"));
        assert_eq!(paths.runtime_dir, dir.path().join("runtime"));
        let moved = dir.path().join("elsewhere");
        Settings { workspace: Some(moved.clone()), beta_updates: true, ..Settings::default() }.save(&paths.settings_file).unwrap();
        assert!(Settings::load(&paths.settings_file).beta_updates);
        assert_eq!(DesktopPaths::under(dir.path()).workspace, moved);
        assert!(!paths.settings_file.with_extension("json.tmp").exists());
    }

    #[test]
    fn older_settings_files_still_load() {
        let dir = tempfile::tempdir().unwrap();
        let file = dir.path().join(SETTINGS_FILE);
        fs::write(&file, br#"{"workspace":"/w"}"#).unwrap();
        let s = Settings::load(&file);
        assert_eq!(s.workspace.as_deref(), Some(Path::new("/w")));
        assert!(!s.beta_updates, "beta is off unless chosen");
        Settings::default().save(&file).unwrap();
        assert_eq!(fs::read_to_string(&file).unwrap().trim(), "{}", "defaults are not written out");
    }

    #[test]
    fn unreadable_settings_fall_back_to_defaults() {
        let dir = tempfile::tempdir().unwrap();
        fs::write(dir.path().join(SETTINGS_FILE), b"{not json").unwrap();
        assert_eq!(DesktopPaths::under(dir.path()).workspace, dir.path().join("workspace"));
    }

    #[test]
    fn development_runtime_finds_this_checkout() {
        let runtime = Runtime::development(&dev_repo_root()).expect("repo checkout");
        assert!(runtime.backend_dir.join("local_server.py").is_file());
        assert!(runtime.entry.ends_with("otp_desktop_entry.py"));
        assert!(!runtime.bundled);
    }

    #[test]
    fn bundled_runtime_needs_python_backend_and_entry() {
        let dir = tempfile::tempdir().unwrap();
        let r = dir.path();
        assert!(Runtime::bundled(r).is_none());
        let python = if cfg!(windows) { r.join("python/python.exe") } else { r.join("python/bin/python3") };
        fs::create_dir_all(python.parent().unwrap()).unwrap();
        fs::write(&python, b"").unwrap();
        fs::create_dir_all(r.join("app/backend")).unwrap();
        fs::write(r.join("app/backend/local_server.py"), b"").unwrap();
        assert!(Runtime::bundled(r).is_none(), "entry script missing");
        fs::create_dir_all(r.join("app/desktop")).unwrap();
        fs::write(r.join("app/desktop/otp_desktop_entry.py"), b"").unwrap();
        let runtime = Runtime::bundled(r).expect("complete bundle");
        assert_eq!(runtime.python, python);
        assert!(runtime.bundled && runtime.node.is_none() && runtime.mcp_bundle.is_none());
        fs::create_dir_all(r.join("mcp-server")).unwrap();
        assert!(Runtime::bundled(r).unwrap().mcp_bundle.is_none(), "an empty folder is not the MCP server");
        fs::write(r.join("mcp-server/index.js"), b"").unwrap();
        assert_eq!(Runtime::bundled(r).unwrap().mcp_bundle, Some(std::path::absolute(r).unwrap().join("mcp-server")));
    }

    #[test]
    fn resolve_with_overlay_promotes_staged_and_resolves_all_layers() {
        let dir = tempfile::tempdir().unwrap();
        let res = dir.path().join("resources");
        let rt_dir = dir.path().join("runtime");
        let cache_dir = dir.path().join("cache");

        // Build base bundled resources at v1.6.0.
        let python = if cfg!(windows) { res.join("python/python.exe") } else { res.join("python/bin/python3") };
        fs::create_dir_all(python.parent().unwrap()).unwrap();
        fs::write(&python, b"").unwrap();
        fs::create_dir_all(res.join("app/backend/static")).unwrap();
        fs::write(res.join("app/backend/local_server.py"), b"v16").unwrap();
        fs::write(res.join("app/backend/static/index.html"), b"old-ui").unwrap();
        fs::create_dir_all(res.join("app/desktop")).unwrap();
        fs::write(res.join("app/desktop/otp_desktop_entry.py"), b"v16").unwrap();
        fs::write(res.join("BUILD-INFO.json"), br#"{"version":"1.6.0","layers":{}}"#).unwrap();

        // Populate extracted delta layers for v1.7.0.
        let app_layer = rt_dir.join("layers/app_code/sha_app");
        fs::create_dir_all(app_layer.join("backend")).unwrap();
        fs::write(app_layer.join("backend/local_server.py"), b"v17").unwrap();
        fs::create_dir_all(app_layer.join("desktop")).unwrap();
        fs::write(app_layer.join("desktop/otp_desktop_entry.py"), b"v17").unwrap();

        let fe_layer = rt_dir.join("layers/frontend_static/sha_fe");
        fs::create_dir_all(&fe_layer).unwrap();
        fs::write(fe_layer.join("index.html"), b"new-ui").unwrap();

        let mcp_layer = rt_dir.join("layers/mcp_server/sha_mcp");
        fs::create_dir_all(&mcp_layer).unwrap();
        fs::write(mcp_layer.join("index.js"), b"// mcp").unwrap();

        let py_layer = rt_dir.join("layers/python_deps/sha_py");
        fs::create_dir_all(&py_layer).unwrap();

        let dwg_layer = rt_dir.join("layers/dwg2dxf/sha_dwg");
        fs::create_dir_all(&dwg_layer).unwrap();
        let dwg_name = if cfg!(windows) { "dwg2dxf.exe" } else { "dwg2dxf" };
        fs::write(dwg_layer.join(dwg_name), b"bin").unwrap();

        let staged = ReleaseState {
            version: "1.7.0".to_string(),
            platform: patch_updater::current_platform().to_string(),
            layers: BTreeMap::from([
                ("app_code".to_string(), ActiveLayer { sha256: "sha_app".into(), content_sha256: "c1".into(), rel_path: "layers/app_code/sha_app".into() }),
                ("frontend_static".to_string(), ActiveLayer { sha256: "sha_fe".into(), content_sha256: "c2".into(), rel_path: "layers/frontend_static/sha_fe".into() }),
                ("mcp_server".to_string(), ActiveLayer { sha256: "sha_mcp".into(), content_sha256: "c3".into(), rel_path: "layers/mcp_server/sha_mcp".into() }),
                ("python_deps".to_string(), ActiveLayer { sha256: "sha_py".into(), content_sha256: "c4".into(), rel_path: "layers/python_deps/sha_py".into() }),
                ("dwg2dxf".to_string(), ActiveLayer { sha256: "sha_dwg".into(), content_sha256: "c5".into(), rel_path: "layers/dwg2dxf/sha_dwg".into() }),
            ]),
            content_hashes: BTreeMap::new(),
            shell_bin_changed: false,
            notes: "v1.7.0".to_string(),
            release_url: None,
            total_download_bytes: 1234,
            changed_layers: vec!["app_code".into(), "frontend_static".into()],
            previous: None,
            verified: false,
        };
        patch_updater::stage_release(&rt_dir, &cache_dir, "1.6.0", &staged).unwrap();

        let resolved = Runtime::resolve_with_overlay(Some(&res), Some(&rt_dir)).expect("overlay resolves");
        assert_eq!(resolved.active_version.as_deref(), Some("1.7.0"));
        assert_eq!(resolved.backend_dir, app_layer.join("backend"));
        assert_eq!(resolved.entry, app_layer.join("desktop/otp_desktop_entry.py"));
        assert_eq!(resolved.static_dir, Some(fe_layer));
        assert_eq!(resolved.mcp_bundle, Some(mcp_layer));
        assert_eq!(resolved.python_deps, Some(py_layer));
        assert_eq!(resolved.dwg2dxf, Some(dwg_layer.join(dwg_name)));
        assert!(patch_updater::read_staged(&rt_dir).is_none(), "staged.json promoted on launch");
        assert_eq!(patch_updater::read_active(&rt_dir).unwrap().version, "1.7.0");

        // Newer full installer (v1.8.0 in BUILD-INFO.json) prunes both stale active.json (v1.7.0) and stale staged.json (v1.7.1).
        let stale_staged = ReleaseState {
            version: "1.7.1".to_string(),
            ..staged
        };
        patch_updater::stage_release(&rt_dir, &cache_dir, "1.7.0", &stale_staged).unwrap();
        assert!(patch_updater::read_staged(&rt_dir).is_some());
        fs::write(res.join("BUILD-INFO.json"), br#"{"version":"1.8.0","layers":{}}"#).unwrap();
        let fresh = Runtime::resolve_with_overlay(Some(&res), Some(&rt_dir)).expect("bundled resolves");
        assert_eq!(fresh.active_version, None);
        assert_eq!(fresh.backend_dir, res.join("app/backend"));
        assert!(patch_updater::read_active(&rt_dir).is_none(), "stale active.json must be removed from disk");
        assert!(patch_updater::read_staged(&rt_dir).is_none(), "stale staged.json must be removed, not promoted");
    }

    #[test]
    fn app_code_only_overlay_preserves_bundled_static_dir() {
        let dir = tempfile::tempdir().unwrap();
        let res = dir.path().join("resources");
        let rt_dir = dir.path().join("runtime");
        let cache_dir = dir.path().join("cache");

        let python = if cfg!(windows) { res.join("python/python.exe") } else { res.join("python/bin/python3") };
        fs::create_dir_all(python.parent().unwrap()).unwrap();
        fs::write(&python, b"").unwrap();
        fs::create_dir_all(res.join("app/backend/static")).unwrap();
        fs::write(res.join("app/backend/local_server.py"), b"v16").unwrap();
        fs::write(res.join("app/backend/static/index.html"), b"bundled-ui").unwrap();
        fs::create_dir_all(res.join("app/desktop")).unwrap();
        fs::write(res.join("app/desktop/otp_desktop_entry.py"), b"v16").unwrap();
        fs::write(res.join("BUILD-INFO.json"), br#"{"version":"1.6.0","layers":{}}"#).unwrap();

        let app_layer = rt_dir.join("layers/app_code/sha_only");
        fs::create_dir_all(app_layer.join("backend")).unwrap();
        fs::write(app_layer.join("backend/local_server.py"), b"v17").unwrap();
        fs::create_dir_all(app_layer.join("desktop")).unwrap();
        fs::write(app_layer.join("desktop/otp_desktop_entry.py"), b"v17").unwrap();

        let staged = ReleaseState {
            version: "1.6.1".to_string(),
            platform: patch_updater::current_platform().to_string(),
            layers: BTreeMap::from([(
                "app_code".to_string(),
                ActiveLayer { sha256: "sha_only".into(), content_sha256: "c1".into(), rel_path: "layers/app_code/sha_only".into() },
            )]),
            content_hashes: BTreeMap::new(),
            shell_bin_changed: false,
            notes: String::new(),
            release_url: None,
            total_download_bytes: 100,
            changed_layers: vec!["app_code".into()],
            previous: None,
            verified: false,
        };
        patch_updater::stage_release(&rt_dir, &cache_dir, "1.6.0", &staged).unwrap();

        let resolved = Runtime::resolve_with_overlay(Some(&res), Some(&rt_dir)).unwrap();
        assert_eq!(resolved.backend_dir, app_layer.join("backend"));
        assert_eq!(resolved.static_dir, Some(res.join("app/backend/static")));
    }

    #[test]
    fn the_install_id_is_a_random_uuid4_that_persists_and_is_deleted_on_opt_out() {
        let dir = tempfile::tempdir().unwrap();
        let file = dir.path().join("desktop.json");
        // first launch: no file → on by default, an ID is made and saved
        let mut first = Settings::load(&file);
        assert!(first.send_install_id && first.install_id.is_none());
        assert!(first.sync_install_id());
        first.save(&file).unwrap();
        let id = first.install_id.clone().unwrap();
        let parts: Vec<&str> = id.split('-').collect();
        assert_eq!(parts.iter().map(|p| p.len()).collect::<Vec<_>>(), [8, 4, 4, 4, 12], "{id}");
        assert!(parts[2].starts_with('4') && "89ab".contains(&parts[3][..1]), "version 4, RFC 4122 variant: {id}");
        // a later launch reads the same ID and does not change it
        let mut again = Settings::load(&file);
        assert_eq!(again.install_id.as_deref(), Some(id.as_str()));
        assert!(!again.sync_install_id());
        assert_eq!(again.id_to_send(), Some(id.as_str()));
        // opt out: the ID is deleted from the file, nothing is sent
        again.send_install_id = false;
        assert_eq!(again.id_to_send(), None, "never sent once off, even before the sync");
        assert!(again.sync_install_id());
        again.save(&file).unwrap();
        assert!(!std::fs::read_to_string(&file).unwrap().contains(&id), "the ID is gone from disk");
        let off = Settings::load(&file);
        assert!(!off.send_install_id && off.install_id.is_none());
        // opting back in makes a NEW id, not the old one
        let mut on = off;
        on.send_install_id = true;
        on.sync_install_id();
        assert_ne!(on.install_id.as_deref(), Some(id.as_str()));
        assert_ne!(new_install_id(), new_install_id());
    }

    #[test]
    fn clean_verbatim_path_strips_windows_prefixes() {
        assert_eq!(
            clean_verbatim_path(PathBuf::from(r"\\?\C:\Users\Dixon Lesley\AppData\Local\OpenTakeoff\resources\node\node.exe")),
            PathBuf::from(r"C:\Users\Dixon Lesley\AppData\Local\OpenTakeoff\resources\node\node.exe")
        );
        assert_eq!(
            clean_verbatim_path(PathBuf::from(r"\\?\C:/Users/Dixon/node.exe")),
            PathBuf::from(r"C:/Users/Dixon/node.exe")
        );
        assert_eq!(
            clean_verbatim_path(PathBuf::from(r"\\?\UNC\srv\share\node.exe")),
            PathBuf::from(r"\\srv\share\node.exe")
        );
        assert_eq!(
            clean_verbatim_path(PathBuf::from(r"\\?\unc\srv\share\node.exe")),
            PathBuf::from(r"\\srv\share\node.exe")
        );
        assert_eq!(
            clean_verbatim_path(PathBuf::from("/usr/local/bin/node")),
            PathBuf::from("/usr/local/bin/node")
        );
    }
}
