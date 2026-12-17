//! Content-addressed layered delta patch updater (`ibk.patch_manifest.v1` + `ibk.patch_status.v1`).
//!
//! Layout under `<runtime_dir>` (`<local_data>/OpenTakeoff/runtime/` or `<OTP_DESKTOP_HOME>/runtime/`):
//! - `layers/<layer>/<sha256>/` — content-addressed extracted layer directories
//! - `releases/<version>/release.json` — immutable snapshot of each staged release
//! - `active.json` — currently active overlay (plus 1-level `previous` snapshot for automatic rollback)
//! - `staged.json` — downloaded & verified next release awaiting user restart or next app launch
//! - `failed_versions.json` — versions that failed to start (never auto-activated again)
//! - `downloads/` — transient `.part` archives while streaming to disk (deleted after extraction)
//!
//! Unified status file: `<cache>/github-updates/patch-status.json` (schema `ibk.patch_status.v1`),
//! written atomically by Rust so Python (`github_updater.py`) and the frontend display exact unified
//! progress and readiness without duplicate downloads.

use base64::Engine;
use flate2::read::GzDecoder;
use minisign_verify::{PublicKey, Signature};
use semver::Version;
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::collections::{BTreeMap, HashSet};
use std::fs::{self, File};
use std::io::{self, BufReader, BufWriter, Read, Write};
use std::path::{Component, Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

pub const MANIFEST_SCHEMA: &str = "ibk.patch_manifest.v1";
pub const STATUS_SCHEMA: &str = "ibk.patch_status.v1";
pub const PATCH_MANIFEST_NAME: &str = "patch-manifest.json";
pub const PATCH_MANIFEST_SIG_NAME: &str = "patch-manifest.json.sig";
pub const PATCH_STATUS_FILE: &str = "patch-status.json";

/// Canonical order of supported delta layers.
pub const LAYER_NAMES: &[&str] = &[
    "app_code",
    "frontend_static",
    "mcp_server",
    "python_deps",
    "dwg2dxf",
    "shell_bin",
];

/// Hard upper bound for manifest + signature downloads (2 MiB).
pub const MAX_MANIFEST_BYTES: u64 = 2 * 1024 * 1024;

/// Current platform identifier matching `patch-manifest.json` (`platform` field).
pub fn current_platform() -> &'static str {
    #[cfg(all(target_os = "windows", target_arch = "x86_64"))]
    {
        "windows-x86_64"
    }
    #[cfg(all(target_os = "windows", target_arch = "aarch64"))]
    {
        "windows-aarch64"
    }
    #[cfg(all(target_os = "macos", target_arch = "aarch64"))]
    {
        "darwin-aarch64"
    }
    #[cfg(all(target_os = "macos", target_arch = "x86_64"))]
    {
        "darwin-x86_64"
    }
    #[cfg(all(target_os = "linux", target_arch = "x86_64"))]
    {
        "linux-x86_64"
    }
    #[cfg(all(target_os = "linux", target_arch = "aarch64"))]
    {
        "linux-aarch64"
    }
    #[cfg(not(any(
        all(target_os = "windows", target_arch = "x86_64"),
        all(target_os = "windows", target_arch = "aarch64"),
        all(target_os = "macos", target_arch = "aarch64"),
        all(target_os = "macos", target_arch = "x86_64"),
        all(target_os = "linux", target_arch = "x86_64"),
        all(target_os = "linux", target_arch = "aarch64"),
    )))]
    {
        "unknown"
    }
}

pub fn now_unix_secs() -> u64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_secs()).unwrap_or(0)
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct PatchManifest {
    pub schema: String,
    pub version: String,
    #[serde(default)]
    pub published_at: String,
    #[serde(default)]
    pub notes: String,
    #[serde(default)]
    pub release_url: Option<String>,
    pub platform: String,
    #[serde(default)]
    pub layers: BTreeMap<String, LayerEntry>,
    #[serde(default)]
    pub fallback_installer: Option<FallbackInstaller>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct LayerEntry {
    pub filename: String,
    pub url: String,
    pub sha256: String,
    pub size: u64,
    pub content_sha256: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct FallbackInstaller {
    pub url: String,
    pub filename: String,
    pub sha256: String,
    pub size: u64,
}

/// Unified delta-updater status persisted atomically to `<cache>/github-updates/patch-status.json`.
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct PatchStatus {
    pub schema: String,
    pub state: String,
    pub current_version: String,
    pub latest_version: Option<String>,
    pub patch_mode: String,
    pub changed_layers: Vec<String>,
    pub download_bytes: u64,
    pub total_bytes: u64,
    pub percent: f64,
    pub ready_version: Option<String>,
    pub notes: String,
    pub release_url: Option<String>,
    pub checked_at: Option<u64>,
    pub error: Option<String>,
}

impl PatchStatus {
    pub fn idle(current_version: &str) -> Self {
        Self {
            schema: STATUS_SCHEMA.to_string(),
            state: "idle".to_string(),
            current_version: current_version.to_string(),
            latest_version: None,
            patch_mode: "delta".to_string(),
            changed_layers: Vec::new(),
            download_bytes: 0,
            total_bytes: 0,
            percent: 0.0,
            ready_version: None,
            notes: String::new(),
            release_url: None,
            checked_at: None,
            error: None,
        }
    }

    pub fn checking(current_version: &str) -> Self {
        Self {
            state: "checking".to_string(),
            checked_at: Some(now_unix_secs()),
            ..Self::idle(current_version)
        }
    }

    pub fn up_to_date(
        current_version: &str,
        latest_version: Option<String>,
        notes: String,
        release_url: Option<String>,
        patch_mode: &str,
    ) -> Self {
        Self {
            schema: STATUS_SCHEMA.to_string(),
            state: "up_to_date".to_string(),
            current_version: current_version.to_string(),
            latest_version,
            patch_mode: patch_mode.to_string(),
            changed_layers: Vec::new(),
            download_bytes: 0,
            total_bytes: 0,
            percent: 0.0,
            ready_version: None,
            notes: truncate_notes(&notes),
            release_url,
            checked_at: Some(now_unix_secs()),
            error: None,
        }
    }

    #[allow(clippy::too_many_arguments)]
    pub fn downloading(
        current_version: &str,
        latest_version: &str,
        patch_mode: &str,
        changed_layers: Vec<String>,
        download_bytes: u64,
        total_bytes: u64,
        notes: &str,
        release_url: Option<String>,
    ) -> Self {
        let percent = if total_bytes > 0 {
            ((download_bytes as f64 / total_bytes as f64) * 1000.0).min(1000.0).round() / 10.0
        } else {
            0.0
        };
        Self {
            schema: STATUS_SCHEMA.to_string(),
            state: "downloading".to_string(),
            current_version: current_version.to_string(),
            latest_version: Some(latest_version.to_string()),
            patch_mode: patch_mode.to_string(),
            changed_layers,
            download_bytes,
            total_bytes,
            percent,
            ready_version: None,
            notes: truncate_notes(notes),
            release_url,
            checked_at: Some(now_unix_secs()),
            error: None,
        }
    }

    #[allow(clippy::too_many_arguments)]
    pub fn ready(
        current_version: &str,
        ready_version: &str,
        patch_mode: &str,
        changed_layers: Vec<String>,
        total_bytes: u64,
        notes: &str,
        release_url: Option<String>,
    ) -> Self {
        Self {
            schema: STATUS_SCHEMA.to_string(),
            state: "ready".to_string(),
            current_version: current_version.to_string(),
            latest_version: Some(ready_version.to_string()),
            patch_mode: patch_mode.to_string(),
            changed_layers,
            download_bytes: total_bytes,
            total_bytes,
            percent: 100.0,
            ready_version: Some(ready_version.to_string()),
            notes: truncate_notes(notes),
            release_url,
            checked_at: Some(now_unix_secs()),
            error: None,
        }
    }

    pub fn error(
        current_version: &str,
        latest_version: Option<String>,
        patch_mode: &str,
        message: impl Into<String>,
        release_url: Option<String>,
    ) -> Self {
        Self {
            schema: STATUS_SCHEMA.to_string(),
            state: "error".to_string(),
            current_version: current_version.to_string(),
            latest_version,
            patch_mode: patch_mode.to_string(),
            changed_layers: Vec::new(),
            download_bytes: 0,
            total_bytes: 0,
            percent: 0.0,
            ready_version: None,
            notes: String::new(),
            release_url,
            checked_at: Some(now_unix_secs()),
            error: Some(message.into()),
        }
    }
}

fn truncate_notes(notes: &str) -> String {
    if notes.len() <= 4000 {
        notes.to_string()
    } else {
        notes.chars().take(4000).collect()
    }
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct ActiveLayer {
    /// Archive SHA-256 (directory name under `layers/<name>/<sha256>/`).
    pub sha256: String,
    /// Logical content SHA-256 (compared against future `patch-manifest.json` & `BUILD-INFO.json`).
    pub content_sha256: String,
    /// Relative path under `<runtime_dir>`, e.g. `layers/app_code/<sha256>`.
    pub rel_path: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct ReleaseState {
    pub version: String,
    #[serde(default)]
    pub platform: String,
    #[serde(default)]
    pub layers: BTreeMap<String, ActiveLayer>,
    /// Complete map of logical `content_sha256` across all layers in this release.
    #[serde(default)]
    pub content_hashes: BTreeMap<String, String>,
    /// True when this release carries a new `shell_bin` binary that has not yet been swapped into place.
    #[serde(default)]
    pub shell_bin_changed: bool,
    #[serde(default)]
    pub notes: String,
    #[serde(default)]
    pub release_url: Option<String>,
    #[serde(default)]
    pub total_download_bytes: u64,
    #[serde(default)]
    pub changed_layers: Vec<String>,
    /// Previous known-good `active.json` snapshot used for automatic rollback if backend startup fails.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub previous: Option<Box<ReleaseState>>,
    /// Set true once the backend starts cleanly on this release.
    #[serde(default)]
    pub verified: bool,
}

#[derive(Debug, Clone)]
pub struct StagedPatch {
    pub release: ReleaseState,
    pub status: PatchStatus,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct LayerDiff {
    pub changed: Vec<(String, LayerEntry)>,
    pub carried_forward: BTreeMap<String, ActiveLayer>,
    pub next_content_hashes: BTreeMap<String, String>,
    pub total_download_bytes: u64,
    pub shell_bin_changed: bool,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct RollbackReport {
    pub failed_version: String,
    pub restored_version: Option<String>,
}

#[derive(Debug, Clone, Deserialize, Default)]
struct BuildInfo {
    #[serde(default)]
    version: Option<String>,
    #[serde(default)]
    lock_sha256: Option<String>,
    #[serde(default)]
    layers: BTreeMap<String, String>,
}

pub fn sha256_bytes(bytes: &[u8]) -> String {
    let mut hasher = Sha256::new();
    hasher.update(bytes);
    format!("{:x}", hasher.finalize())
}

/// Stream a file through SHA-256 without loading it into memory.
pub fn sha256_file(path: &Path) -> io::Result<String> {
    let mut file = File::open(path)?;
    let mut hasher = Sha256::new();
    let mut buf = [0u8; 64 * 1024];
    loop {
        let n = file.read(&mut buf)?;
        if n == 0 {
            break;
        }
        hasher.update(&buf[..n]);
    }
    Ok(format!("{:x}", hasher.finalize()))
}

pub fn normalize_version(version: &str) -> &str {
    version.trim().trim_start_matches(['v', 'V'])
}

/// True when `candidate` is strictly newer than `current` according to semver.
pub fn is_newer_version(candidate: &str, current: &str) -> bool {
    let Ok(cand) = Version::parse(normalize_version(candidate)) else {
        return false;
    };
    let Ok(cur) = Version::parse(normalize_version(current)) else {
        return false;
    };
    cand > cur
}

/// True when `candidate` is older than `bundled` (e.g. a newer full installer overwrote the app).
pub fn is_older_than_bundled(candidate: &str, bundled: &str) -> bool {
    let Ok(cand) = Version::parse(normalize_version(candidate)) else {
        return false;
    };
    let Ok(base) = Version::parse(normalize_version(bundled)) else {
        return false;
    };
    cand < base
}

fn is_hex_sha256(s: &str) -> bool {
    let s = s.trim();
    s.len() == 64 && s.bytes().all(|b| b.is_ascii_hexdigit())
}

fn is_safe_filename(name: &str) -> bool {
    let name = name.trim();
    !name.is_empty()
        && name != "."
        && name != ".."
        && !name.contains('/')
        && !name.contains('\\')
        && !name.contains("..")
        && !name.contains('\0')
        && Path::new(name).file_name().and_then(|s| s.to_str()) == Some(name)
}

/// Decode either raw minisign text (`untrusted comment: ...`) or Tauri's base64-wrapped format.
pub fn decode_minisign_text(raw: &str) -> Result<String, String> {
    let trimmed = raw.trim();
    if trimmed.is_empty() {
        return Err("empty minisign key or signature".to_string());
    }
    if trimmed.starts_with("untrusted comment:") {
        return Ok(trimmed.to_string());
    }
    let compact: String = trimmed.chars().filter(|c| !c.is_whitespace()).collect();
    let decoded = base64::engine::general_purpose::STANDARD
        .decode(compact.as_bytes())
        .map_err(|e| format!("invalid base64 minisign data: {e}"))?;
    String::from_utf8(decoded).map_err(|e| format!("minisign data is not valid UTF-8: {e}"))
}

/// Verify Ed25519 minisign signature (`patch-manifest.json.sig`) against `plugins.updater.pubkey`.
pub fn verify_manifest_signature(manifest_bytes: &[u8], sig_raw: &str, pubkey_raw: &str) -> Result<(), String> {
    let pk_text = decode_minisign_text(pubkey_raw).map_err(|e| format!("invalid updater pubkey: {e}"))?;
    let sig_text = decode_minisign_text(sig_raw).map_err(|e| format!("invalid manifest signature: {e}"))?;
    let pk = PublicKey::decode(&pk_text).map_err(|e| format!("could not decode minisign pubkey: {e}"))?;
    let sig = Signature::decode(&sig_text).map_err(|e| format!("could not decode minisign signature: {e}"))?;
    pk.verify(manifest_bytes, &sig, true)
        .map_err(|e| format!("manifest signature verification failed: {e}"))
}

/// Parse and structurally validate a signed `patch-manifest.json`.
pub fn parse_and_validate_manifest(manifest_bytes: &[u8], expected_platform: &str) -> Result<PatchManifest, String> {
    let manifest: PatchManifest =
        serde_json::from_slice(manifest_bytes).map_err(|e| format!("invalid patch-manifest.json: {e}"))?;
    if manifest.schema != MANIFEST_SCHEMA {
        return Err(format!("unsupported patch manifest schema {:?}", manifest.schema));
    }
    if Version::parse(normalize_version(&manifest.version)).is_err() {
        return Err(format!("invalid semver version {:?} in patch manifest", manifest.version));
    }
    if manifest.platform != expected_platform {
        return Err(format!(
            "patch manifest platform mismatch (expected {expected_platform}, got {})",
            manifest.platform
        ));
    }
    if manifest.layers.is_empty() {
        return Err("patch manifest contains no layers".to_string());
    }
    for (name, entry) in &manifest.layers {
        if !LAYER_NAMES.contains(&name.as_str()) {
            continue;
        }
        if !is_safe_filename(&entry.filename) {
            return Err(format!("unsafe layer filename {:?} for layer {name}", entry.filename));
        }
        if entry.url.trim().is_empty() {
            return Err(format!("empty download url for layer {name}"));
        }
        if !is_hex_sha256(&entry.sha256) {
            return Err(format!("invalid archive sha256 for layer {name}"));
        }
        if entry.content_sha256.trim().is_empty() {
            return Err(format!("empty content_sha256 for layer {name}"));
        }
    }
    Ok(manifest)
}

/// Read `<resources>/BUILD-INFO.json` and return `(bundled_version, layer_content_hashes)`.
pub fn bundled_layer_hashes(resources: &Path) -> (Option<String>, BTreeMap<String, String>) {
    let path = resources.join("BUILD-INFO.json");
    let Ok(raw) = fs::read(&path) else {
        return (None, BTreeMap::new());
    };
    let Ok(info) = serde_json::from_slice::<BuildInfo>(&raw) else {
        return (None, BTreeMap::new());
    };
    let mut hashes = BTreeMap::new();
    for (k, v) in info.layers {
        let trimmed = v.trim().to_ascii_lowercase();
        if !trimmed.is_empty() {
            hashes.insert(k, trimmed);
        }
    }
    if !hashes.contains_key("python_deps") {
        if let Some(lock_sha) = info.lock_sha256.map(|s| s.trim().to_ascii_lowercase()).filter(|s| !s.is_empty()) {
            hashes.insert("python_deps".to_string(), lock_sha);
        }
    }
    let version = info.version.map(|s| s.trim().to_string()).filter(|s| !s.is_empty());
    (version, hashes)
}

/// Compute which layers changed between the running install (bundled + active overlay + running exe)
/// and the target `manifest`, preserving unchanged overlaid layers so sequential patches never revert.
pub fn diff_layers(
    manifest: &PatchManifest,
    bundled_hashes: &BTreeMap<String, String>,
    active: Option<&ReleaseState>,
    current_exe_sha256: Option<&str>,
) -> LayerDiff {
    let mut current_hashes = bundled_hashes.clone();
    if let Some(act) = active {
        for (k, v) in &act.content_hashes {
            if !v.trim().is_empty() {
                current_hashes.insert(k.clone(), v.trim().to_ascii_lowercase());
            }
        }
        for (k, layer) in &act.layers {
            if !layer.content_sha256.trim().is_empty() {
                current_hashes.insert(k.clone(), layer.content_sha256.trim().to_ascii_lowercase());
            }
        }
    }
    if let Some(exe_sha) = current_exe_sha256.map(str::trim).filter(|s| !s.is_empty()) {
        current_hashes.insert("shell_bin".to_string(), exe_sha.to_ascii_lowercase());
    }

    let mut changed = Vec::new();
    let mut carried_forward = BTreeMap::new();
    let mut next_content_hashes = BTreeMap::new();
    let mut total_download_bytes = 0u64;
    let mut shell_bin_changed = false;

    for &layer_name in LAYER_NAMES {
        let Some(entry) = manifest.layers.get(layer_name) else {
            if layer_name != "shell_bin" {
                if let Some(act) = active {
                    if let Some(existing) = act.layers.get(layer_name) {
                        carried_forward.insert(layer_name.to_string(), existing.clone());
                    }
                }
            }
            if let Some(cur) = current_hashes.get(layer_name) {
                next_content_hashes.insert(layer_name.to_string(), cur.clone());
            }
            continue;
        };

        let target_content = entry.content_sha256.trim().to_ascii_lowercase();
        next_content_hashes.insert(layer_name.to_string(), target_content.clone());

        let cur_matches = current_hashes
            .get(layer_name)
            .map(|h| h.eq_ignore_ascii_case(&target_content))
            .unwrap_or(false);
        if cur_matches {
            if layer_name != "shell_bin" {
                if let Some(act) = active {
                    if let Some(existing) = act.layers.get(layer_name) {
                        carried_forward.insert(layer_name.to_string(), existing.clone());
                    }
                }
            }
            continue;
        }

        // If a previous patch overlaid this layer and the new release reverted back to bundled contents,
        // drop the overlay instead of re-downloading what is already in <resources>/.
        let bundled_matches = layer_name != "shell_bin"
            && bundled_hashes
                .get(layer_name)
                .map(|h| h.eq_ignore_ascii_case(&target_content))
                .unwrap_or(false);
        if bundled_matches {
            continue;
        }

        total_download_bytes = total_download_bytes.saturating_add(entry.size);
        if layer_name == "shell_bin" {
            shell_bin_changed = true;
        }
        changed.push((layer_name.to_string(), entry.clone()));
    }

    LayerDiff {
        changed,
        carried_forward,
        next_content_hashes,
        total_download_bytes,
        shell_bin_changed,
    }
}

/// Validate that a layer download URL stays on GitHub Releases or an explicitly configured test/platform host.
pub fn allowed_layer_url(url_str: &str, test_base: Option<&str>, platform_base: Option<&str>) -> bool {
    let Ok(parsed) = url::Url::parse(url_str.trim()) else {
        return false;
    };
    if !parsed.username().is_empty() || parsed.password().is_some() {
        return false;
    }
    if let Some(base) = test_base.map(str::trim).filter(|s| !s.is_empty()) {
        if let Ok(base_url) = url::Url::parse(base) {
            return matches!(parsed.scheme(), "http" | "https")
                && parsed.scheme() == base_url.scheme()
                && parsed.host_str() == base_url.host_str()
                && parsed.port_or_known_default() == base_url.port_or_known_default();
        }
    }
    if parsed.scheme() != "https" {
        return false;
    }
    let Some(host) = parsed.host_str().map(|h| h.to_ascii_lowercase()) else {
        return false;
    };
    if matches!(
        host.as_str(),
        "github.com"
            | "objects.githubusercontent.com"
            | "release-assets.githubusercontent.com"
            | "github-releases.githubusercontent.com"
    ) {
        return true;
    }
    if let Some(plat) = platform_base.map(str::trim).filter(|s| !s.is_empty()) {
        if let Ok(plat_url) = url::Url::parse(plat) {
            if plat_url.scheme() == "https" && plat_url.host_str().map(|h| h.eq_ignore_ascii_case(&host)).unwrap_or(false) {
                return true;
            }
        }
    }
    false
}

/// Extract a verified `.tar.gz` layer archive atomically into `dest_dir` (content-addressed).
/// Rejects path traversal (`..`, absolute paths, Windows prefixes) and symlinks/hardlinks/devices.
pub fn extract_tar_gz_atomic(archive_path: &Path, dest_dir: &Path) -> Result<(), String> {
    if dest_dir.is_dir() {
        return Ok(());
    }
    let parent = dest_dir
        .parent()
        .ok_or_else(|| format!("invalid layer destination {}", dest_dir.display()))?;
    fs::create_dir_all(parent).map_err(|e| format!("could not create {}: {e}", parent.display()))?;

    let stem = dest_dir.file_name().and_then(|s| s.to_str()).unwrap_or("layer");
    let pid = std::process::id();
    let nonce = now_unix_secs();
    let tmp_dir = parent.join(format!(".extract-{stem}-{pid}-{nonce}"));
    if tmp_dir.exists() {
        let _ = fs::remove_dir_all(&tmp_dir);
    }
    fs::create_dir_all(&tmp_dir).map_err(|e| format!("could not create temp extract dir: {e}"))?;

    let extract_res = (|| -> Result<(), String> {
        let file = File::open(archive_path).map_err(|e| format!("could not open archive {}: {e}", archive_path.display()))?;
        let gz = GzDecoder::new(BufReader::new(file));
        let mut archive = tar::Archive::new(gz);
        let entries = archive.entries().map_err(|e| format!("corrupt tar archive: {e}"))?;
        for entry_res in entries {
            let mut entry = entry_res.map_err(|e| format!("invalid tar entry: {e}"))?;
            let entry_type = entry.header().entry_type();
            if entry_type.is_pax_global_extensions()
                || entry_type.is_pax_local_extensions()
                || entry_type.is_gnu_longname()
                || entry_type.is_gnu_longlink()
            {
                continue;
            }
            let rel = entry.path().map_err(|e| format!("invalid tar entry path: {e}"))?.into_owned();
            let mut clean_rel = PathBuf::new();
            for comp in rel.components() {
                match comp {
                    Component::Normal(part) => clean_rel.push(part),
                    Component::CurDir => {}
                    Component::ParentDir | Component::RootDir | Component::Prefix(_) => {
                        return Err(format!("unsafe path in layer archive: {}", rel.display()));
                    }
                }
            }
            if clean_rel.as_os_str().is_empty() {
                continue;
            }
            let target = tmp_dir.join(&clean_rel);
            if entry_type.is_dir() {
                fs::create_dir_all(&target).map_err(|e| format!("could not create dir {}: {e}", target.display()))?;
            } else if entry_type.is_file() {
                if let Some(p) = target.parent() {
                    fs::create_dir_all(p).map_err(|e| format!("could not create parent dir {}: {e}", p.display()))?;
                }
                let out_file = File::create(&target).map_err(|e| format!("could not create {}: {e}", target.display()))?;
                let mut writer = BufWriter::new(out_file);
                io::copy(&mut entry, &mut writer).map_err(|e| format!("failed writing {}: {e}", target.display()))?;
                writer.flush().map_err(|e| format!("failed flushing {}: {e}", target.display()))?;
                #[cfg(unix)]
                if let Ok(mode) = entry.header().mode() {
                    use std::os::unix::fs::PermissionsExt;
                    let perms = if mode & 0o111 != 0 { 0o755 } else { 0o644 };
                    let _ = fs::set_permissions(&target, fs::Permissions::from_mode(perms));
                }
            } else {
                return Err(format!("disallowed tar entry type {:?} at {}", entry_type, rel.display()));
            }
        }
        Ok(())
    })();

    if let Err(err) = extract_res {
        let _ = fs::remove_dir_all(&tmp_dir);
        return Err(err);
    }

    match fs::rename(&tmp_dir, dest_dir) {
        Ok(()) => Ok(()),
        Err(e) => {
            if dest_dir.is_dir() {
                let _ = fs::remove_dir_all(&tmp_dir);
                Ok(())
            } else {
                let _ = fs::remove_dir_all(&tmp_dir);
                Err(format!("failed to commit layer directory {}: {e}", dest_dir.display()))
            }
        }
    }
}

/// Write JSON atomically (temp file + sync + rename, with brief retry on Windows sharing violations).
pub fn atomic_write_json<T: Serialize>(path: &Path, value: &T) -> io::Result<()> {
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent)?;
    }
    let bytes = serde_json::to_vec_pretty(value).map_err(io::Error::other)?;
    let pid = std::process::id();
    let nanos = SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.subsec_nanos()).unwrap_or(0);
    let file_name = path.file_name().and_then(|s| s.to_str()).unwrap_or("state");
    let tmp = path.with_file_name(format!(".{file_name}.{pid}.{nanos}.tmp"));
    {
        let mut f = File::create(&tmp)?;
        f.write_all(&bytes)?;
        f.flush()?;
        let _ = f.sync_all();
    }
    let mut last_err = None;
    for attempt in 0..5 {
        match fs::rename(&tmp, path) {
            Ok(()) => return Ok(()),
            Err(e) => {
                last_err = Some(e);
                if attempt < 4 {
                    std::thread::sleep(std::time::Duration::from_millis(20));
                }
            }
        }
    }
    let _ = fs::remove_file(&tmp);
    Err(last_err.unwrap_or_else(|| io::Error::other("atomic rename failed")))
}

pub fn patch_status_path(cache_dir: &Path) -> PathBuf {
    cache_dir.join("github-updates").join(PATCH_STATUS_FILE)
}

pub fn write_patch_status(cache_dir: &Path, status: &PatchStatus) -> io::Result<()> {
    atomic_write_json(&patch_status_path(cache_dir), status)
}

pub fn read_patch_status(cache_dir: &Path) -> Option<PatchStatus> {
    let raw = fs::read(patch_status_path(cache_dir)).ok()?;
    let status: PatchStatus = serde_json::from_slice(&raw).ok()?;
    (status.schema == STATUS_SCHEMA).then_some(status)
}

/// Clear a stale `state == "ready"` entry in `patch-status.json` once the app is running that version.
pub fn reconcile_status_after_boot(cache_dir: &Path, running_version: &str) {
    let Some(existing) = read_patch_status(cache_dir) else {
        return;
    };
    let ready_matches = existing
        .ready_version
        .as_deref()
        .map(|v| normalize_version(v) == normalize_version(running_version))
        .unwrap_or(false);
    if existing.state == "ready" && ready_matches {
        let updated = PatchStatus::up_to_date(
            running_version,
            Some(running_version.to_string()),
            existing.notes,
            existing.release_url,
            &existing.patch_mode,
        );
        let _ = write_patch_status(cache_dir, &updated);
    }
}

pub fn active_json_path(runtime_dir: &Path) -> PathBuf {
    runtime_dir.join("active.json")
}

pub fn staged_json_path(runtime_dir: &Path) -> PathBuf {
    runtime_dir.join("staged.json")
}

pub fn failed_versions_path(runtime_dir: &Path) -> PathBuf {
    runtime_dir.join("failed_versions.json")
}

pub fn read_active(runtime_dir: &Path) -> Option<ReleaseState> {
    let raw = fs::read(active_json_path(runtime_dir)).ok()?;
    serde_json::from_slice(&raw).ok()
}

pub fn read_staged(runtime_dir: &Path) -> Option<ReleaseState> {
    let raw = fs::read(staged_json_path(runtime_dir)).ok()?;
    serde_json::from_slice(&raw).ok()
}

pub fn read_failed_versions(runtime_dir: &Path) -> Vec<String> {
    fs::read(failed_versions_path(runtime_dir))
        .ok()
        .and_then(|raw| serde_json::from_slice::<Vec<String>>(&raw).ok())
        .unwrap_or_default()
}

pub fn is_version_failed(runtime_dir: &Path, version: &str) -> bool {
    let target = normalize_version(version);
    read_failed_versions(runtime_dir)
        .iter()
        .any(|v| normalize_version(v) == target)
}

pub fn record_failed_version(runtime_dir: &Path, version: &str) -> io::Result<()> {
    let mut list = read_failed_versions(runtime_dir);
    let norm = normalize_version(version).to_string();
    if !list.iter().any(|v| normalize_version(v) == norm) {
        list.push(norm);
    }
    atomic_write_json(&failed_versions_path(runtime_dir), &list)
}

/// Verify that every layer referenced by `state` exists safely under `runtime_dir`.
pub fn validate_release_layers(runtime_dir: &Path, state: &ReleaseState) -> Result<(), String> {
    for (name, layer) in &state.layers {
        let rel = Path::new(&layer.rel_path);
        if rel.is_absolute()
            || rel.components().any(|c| matches!(c, Component::ParentDir | Component::RootDir | Component::Prefix(_)))
        {
            return Err(format!("unsafe layer path {:?} for {name}", layer.rel_path));
        }
        let full = runtime_dir.join(rel);
        if !full.is_dir() {
            return Err(format!("missing extracted layer {name} at {}", full.display()));
        }
    }
    Ok(())
}

/// Save a staged release snapshot under `releases/<version>/release.json`, write `staged.json`,
/// and update `<cache>/github-updates/patch-status.json` to `state: "ready"`.
pub fn stage_release(
    runtime_dir: &Path,
    cache_dir: &Path,
    current_version: &str,
    state: &ReleaseState,
) -> Result<PatchStatus, String> {
    validate_release_layers(runtime_dir, state)?;
    let release_dir = runtime_dir.join("releases").join(normalize_version(&state.version));
    fs::create_dir_all(&release_dir).map_err(|e| format!("could not create {}: {e}", release_dir.display()))?;
    atomic_write_json(&release_dir.join("release.json"), state)
        .map_err(|e| format!("could not write release.json: {e}"))?;
    atomic_write_json(&staged_json_path(runtime_dir), state)
        .map_err(|e| format!("could not write staged.json: {e}"))?;
    let status = PatchStatus::ready(
        current_version,
        &state.version,
        "delta",
        state.changed_layers.clone(),
        state.total_download_bytes,
        &state.notes,
        state.release_url.clone(),
    );
    let _ = write_patch_status(cache_dir, &status);
    Ok(status)
}

/// Promote `staged.json` -> `active.json`, keeping the previous active release as 1-level rollback state.
pub fn promote_staged(runtime_dir: &Path) -> Result<Option<ReleaseState>, String> {
    let Some(mut staged) = read_staged(runtime_dir) else {
        return Ok(None);
    };
    if is_version_failed(runtime_dir, &staged.version) {
        let _ = fs::remove_file(staged_json_path(runtime_dir));
        return Err(format!("refusing to promote previously failed version {}", staged.version));
    }
    if let Err(err) = validate_release_layers(runtime_dir, &staged) {
        let _ = fs::remove_file(staged_json_path(runtime_dir));
        return Err(err);
    }
    let prev = read_active(runtime_dir).map(|mut p| {
        p.previous = None; // keep rollback chain bounded to 1 level
        Box::new(p)
    });
    staged.previous = prev;
    staged.verified = false;
    atomic_write_json(&active_json_path(runtime_dir), &staged)
        .map_err(|e| format!("could not write active.json: {e}"))?;
    let _ = fs::remove_file(staged_json_path(runtime_dir));
    Ok(Some(staged))
}

/// Mark the currently active release as verified after the backend boots cleanly.
pub fn mark_active_verified(runtime_dir: &Path) -> io::Result<()> {
    let Some(mut active) = read_active(runtime_dir) else {
        return Ok(());
    };
    if active.verified {
        return Ok(());
    }
    active.verified = true;
    atomic_write_json(&active_json_path(runtime_dir), &active)
}

/// Record `failed_version` in `failed_versions.json` and revert `active.json` to `previous` (or remove it
/// so the app falls back cleanly to bundled resources).
pub fn rollback_active(runtime_dir: &Path, failed_version: &str) -> io::Result<RollbackReport> {
    record_failed_version(runtime_dir, failed_version)?;
    let failed_list = read_failed_versions(runtime_dir);
    let is_failed = |v: &str| failed_list.iter().any(|f| normalize_version(f) == normalize_version(v));

    let restored = read_active(runtime_dir)
        .and_then(|active| active.previous)
        .map(|prev| *prev)
        .filter(|prev| !is_failed(&prev.version))
        .filter(|prev| validate_release_layers(runtime_dir, prev).is_ok());

    match restored {
        Some(prev) => {
            let restored_ver = prev.version.clone();
            atomic_write_json(&active_json_path(runtime_dir), &prev)?;
            Ok(RollbackReport {
                failed_version: failed_version.to_string(),
                restored_version: Some(restored_ver),
            })
        }
        None => {
            let active_path = active_json_path(runtime_dir);
            if active_path.exists() {
                fs::remove_file(&active_path)?;
            }
            Ok(RollbackReport {
                failed_version: failed_version.to_string(),
                restored_version: None,
            })
        }
    }
}

/// Remove extracted layer directories not referenced by `active.json`, `active.previous`, or `staged.json`.
pub fn gc_unused_layers(runtime_dir: &Path) -> usize {
    let mut keep = HashSet::new();
    let mut collect = |state: &ReleaseState| {
        for layer in state.layers.values() {
            keep.insert(layer.rel_path.replace('\\', "/"));
        }
    };
    if let Some(active) = read_active(runtime_dir) {
        collect(&active);
        if let Some(prev) = active.previous.as_deref() {
            collect(prev);
        }
    }
    if let Some(staged) = read_staged(runtime_dir) {
        collect(&staged);
    }

    let mut removed = 0usize;
    let layers_root = runtime_dir.join("layers");
    let Ok(layer_types) = fs::read_dir(&layers_root) else {
        return 0;
    };
    for type_entry in layer_types.flatten() {
        if !type_entry.path().is_dir() {
            continue;
        }
        let type_name = type_entry.file_name();
        let Ok(hashes) = fs::read_dir(type_entry.path()) else {
            continue;
        };
        for hash_entry in hashes.flatten() {
            let hash_name = hash_entry.file_name();
            let rel = format!(
                "layers/{}/{}",
                type_name.to_string_lossy(),
                hash_name.to_string_lossy()
            );
            if !keep.contains(&rel) && fs::remove_dir_all(hash_entry.path()).is_ok() {
                removed += 1;
            }
        }
    }
    removed
}

/// Path to the `.old` backup left beside the running executable during a Windows self-swap.
pub fn old_exe_path(exe: &Path) -> PathBuf {
    let mut os = exe.as_os_str().to_os_string();
    os.push(".old");
    PathBuf::from(os)
}

/// Remove a leftover `<exe>.old` binary from an earlier `shell_bin` self-swap (best effort).
pub fn cleanup_old_exe_at(exe: &Path) -> bool {
    let old = old_exe_path(exe);
    if old.is_file() {
        fs::remove_file(&old).is_ok()
    } else {
        false
    }
}

/// Startup cleanup of any prior `opentakeoff.exe.old` beside `std::env::current_exe()`.
pub fn cleanup_old_shell_binary() -> bool {
    std::env::current_exe().ok().map(|exe| cleanup_old_exe_at(&exe)).unwrap_or(false)
}

/// Locate the extracted `shell_bin` executable for `state`, if present.
pub fn staged_shell_bin_path(runtime_dir: &Path, state: &ReleaseState) -> Option<PathBuf> {
    let layer = state.layers.get("shell_bin")?;
    let dir = runtime_dir.join(&layer.rel_path);
    let candidates: &[&str] = if cfg!(windows) {
        &["opentakeoff.exe", "IBK-openBIM.exe"]
    } else {
        &["opentakeoff"]
    };
    candidates.iter().map(|name| dir.join(name)).find(|p| p.is_file())
}

/// Windows-style atomic self-swap: rename `current_exe` -> `current_exe.old`, then copy `new_exe` into `current_exe`.
/// On copy failure, restores `current_exe.old` back to `current_exe`.
pub fn swap_executable_rename_and_copy(current_exe: &Path, new_exe: &Path) -> Result<PathBuf, String> {
    let meta = fs::metadata(new_exe).map_err(|e| format!("new shell binary missing ({}): {e}", new_exe.display()))?;
    if !meta.is_file() || meta.len() == 0 {
        return Err(format!("new shell binary is empty: {}", new_exe.display()));
    }
    let old = old_exe_path(current_exe);
    if old.exists() {
        let _ = fs::remove_file(&old);
    }
    fs::rename(current_exe, &old).map_err(|e| {
        format!(
            "could not rename running binary {} -> {}: {e}",
            current_exe.display(),
            old.display()
        )
    })?;
    if let Err(copy_err) = fs::copy(new_exe, current_exe) {
        let _ = fs::rename(&old, current_exe);
        return Err(format!(
            "could not install new shell binary to {}: {copy_err}",
            current_exe.display()
        ));
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let _ = fs::set_permissions(current_exe, fs::Permissions::from_mode(0o755));
    }
    Ok(old)
}

/// Remove stale `staged.json` and/or `active.json` left behind by an earlier install when a newer full
/// installer overwrote the bundled app (`overlay.version < bundled_version`). Also GCs orphaned layers.
pub fn prune_stale_overlays(runtime_dir: &Path, bundled_version: &str) -> bool {
    let mut pruned = false;
    if let Some(staged) = read_staged(runtime_dir) {
        if is_older_than_bundled(&staged.version, bundled_version) {
            let _ = fs::remove_file(staged_json_path(runtime_dir));
            pruned = true;
        }
    }
    if let Some(active) = read_active(runtime_dir) {
        if is_older_than_bundled(&active.version, bundled_version) {
            let _ = fs::remove_file(active_json_path(runtime_dir));
            pruned = true;
        }
    }
    if pruned {
        let _ = gc_unused_layers(runtime_dir);
    }
    pruned
}

/// Verify the staged `shell_bin` hash, rename `current_exe` -> `.old`, copy the new binary into place,
/// and persist `active.shell_bin_changed = false`.
pub fn swap_shell_binary_at(runtime_dir: &Path, active: &mut ReleaseState, current_exe: &Path) -> Result<PathBuf, String> {
    let new_exe = staged_shell_bin_path(runtime_dir, active)
        .ok_or_else(|| "staged shell_bin layer is missing the opentakeoff executable".to_string())?;
    if let Some(layer) = active.layers.get("shell_bin") {
        let actual = sha256_file(&new_exe).map_err(|e| format!("could not hash staged shell binary: {e}"))?;
        if !actual.eq_ignore_ascii_case(&layer.content_sha256) {
            return Err(format!(
                "staged shell_bin content hash mismatch (expected {}, got {actual})",
                layer.content_sha256
            ));
        }
    }
    let old = swap_executable_rename_and_copy(current_exe, &new_exe)?;
    active.shell_bin_changed = false;
    let _ = atomic_write_json(&active_json_path(runtime_dir), active);
    Ok(old)
}

/// Swap the running shell binary with the staged `shell_bin` layer, persist `shell_bin_changed = false`,
/// invoke `before_spawn` (e.g. `tauri_plugin_single_instance::destroy(app)` so the replacement instance
/// does not race the exiting process's single-instance lock), and spawn the replacement executable.
/// Caller should exit(0) on `Ok(())`.
pub fn swap_and_relaunch<F: FnOnce()>(
    runtime_dir: &Path,
    active: &mut ReleaseState,
    before_spawn: F,
) -> Result<(), String> {
    let current_exe = std::env::current_exe().map_err(|e| format!("could not locate current executable: {e}"))?;
    swap_shell_binary_at(runtime_dir, active, &current_exe)?;
    before_spawn();
    std::process::Command::new(&current_exe)
        .spawn()
        .map_err(|e| format!("could not launch updated shell binary {}: {e}", current_exe.display()))?;
    Ok(())
}

/// True if `staged.json` exists, is valid, is not failed, and requires a `shell_bin` swap on launch.
pub fn pending_shell_bin_swap(runtime_dir: &Path) -> Option<ReleaseState> {
    let staged = read_staged(runtime_dir)?;
    if !staged.shell_bin_changed || is_version_failed(runtime_dir, &staged.version) {
        return None;
    }
    validate_release_layers(runtime_dir, &staged).ok()?;
    staged_shell_bin_path(runtime_dir, &staged)?;
    Some(staged)
}

#[cfg(feature = "updater")]
pub mod net {
    use super::*;
    use futures_util::StreamExt;
    use std::time::{Duration, Instant};

    #[derive(Debug)]
    pub enum FetchManifestOutcome {
        Found(PatchManifest),
        /// Manifest does not exist (e.g. HTTP 404 on an older release) or is for another platform:
        /// caller may safely fall back to the legacy Tauri full-installer updater.
        NotAvailable(String),
        /// Network or cryptographic verification error (must NOT silently downgrade!).
        Error(String),
    }

    pub fn build_http_client(user_agent: &str) -> Result<reqwest::Client, String> {
        if rustls::crypto::CryptoProvider::get_default().is_none() {
            let _ = rustls::crypto::ring::default_provider().install_default();
        }
        reqwest::Client::builder()
            .user_agent(user_agent)
            .connect_timeout(Duration::from_secs(15))
            .read_timeout(Duration::from_secs(60))
            .build()
            .map_err(|e| format!("could not build HTTP client: {e}"))
    }

    async fn fetch_small_bytes(client: &reqwest::Client, url: &str) -> Result<Option<Vec<u8>>, String> {
        let resp = client.get(url).send().await.map_err(|e| format!("request failed for {url}: {e}"))?;
        let status = resp.status();
        if status == reqwest::StatusCode::NOT_FOUND {
            return Ok(None);
        }
        if !status.is_success() {
            return Err(format!("HTTP {} for {url}", status.as_u16()));
        }
        let mut out = Vec::new();
        let mut stream = resp.bytes_stream();
        while let Some(chunk) = stream.next().await {
            let chunk = chunk.map_err(|e| format!("read error for {url}: {e}"))?;
            if (out.len() as u64).saturating_add(chunk.len() as u64) > MAX_MANIFEST_BYTES {
                return Err(format!("response exceeded {} bytes for {url}", MAX_MANIFEST_BYTES));
            }
            out.extend_from_slice(&chunk);
        }
        Ok(Some(out))
    }

    /// Fetch `patch-manifest.json` + `patch-manifest.json.sig`, verify the Ed25519 minisign signature
    /// against `pubkey_raw`, and parse/validate the manifest for `expected_platform`.
    pub async fn fetch_verified_manifest(
        client: &reqwest::Client,
        manifest_url: &str,
        sig_url: &str,
        pubkey_raw: &str,
        expected_platform: &str,
    ) -> FetchManifestOutcome {
        let manifest_bytes = match fetch_small_bytes(client, manifest_url).await {
            Ok(Some(bytes)) => bytes,
            Ok(None) => return FetchManifestOutcome::NotAvailable(format!("no patch manifest at {manifest_url} (404)")),
            Err(e) => return FetchManifestOutcome::Error(e),
        };
        let sig_bytes = match fetch_small_bytes(client, sig_url).await {
            Ok(Some(bytes)) => bytes,
            Ok(None) => return FetchManifestOutcome::Error(format!("missing patch manifest signature at {sig_url}")),
            Err(e) => return FetchManifestOutcome::Error(e),
        };
        let sig_text = match String::from_utf8(sig_bytes) {
            Ok(s) => s,
            Err(e) => return FetchManifestOutcome::Error(format!("signature is not UTF-8: {e}")),
        };
        if let Err(e) = verify_manifest_signature(&manifest_bytes, &sig_text, pubkey_raw) {
            return FetchManifestOutcome::Error(e);
        }
        match parse_and_validate_manifest(&manifest_bytes, expected_platform) {
            Ok(manifest) => FetchManifestOutcome::Found(manifest),
            Err(e) if e.contains("platform mismatch") => FetchManifestOutcome::NotAvailable(e),
            Err(e) => FetchManifestOutcome::Error(e),
        }
    }

    /// Stream a single layer archive directly to disk while computing SHA-256 incrementally (zero RAM buffering).
    pub async fn stream_layer_to_disk<F>(
        client: &reqwest::Client,
        url: &str,
        dest_part: &Path,
        expected_size: u64,
        expected_sha256: &str,
        mut on_chunk: F,
    ) -> Result<u64, String>
    where
        F: FnMut(u64),
    {
        if let Some(parent) = dest_part.parent() {
            fs::create_dir_all(parent).map_err(|e| format!("could not create {}: {e}", parent.display()))?;
        }
        let resp = client.get(url).send().await.map_err(|e| format!("download failed for {url}: {e}"))?;
        if !resp.status().is_success() {
            return Err(format!("HTTP {} downloading {url}", resp.status().as_u16()));
        }
        let file = File::create(dest_part).map_err(|e| format!("could not create {}: {e}", dest_part.display()))?;
        let mut writer = BufWriter::with_capacity(64 * 1024, file);
        let mut hasher = Sha256::new();
        let mut downloaded = 0u64;

        let mut stream = resp.bytes_stream();
        while let Some(chunk_res) = stream.next().await {
            let chunk = match chunk_res {
                Ok(c) => c,
                Err(e) => {
                    drop(writer);
                    let _ = fs::remove_file(dest_part);
                    return Err(format!("stream read error for {url}: {e}"));
                }
            };
            if let Err(e) = writer.write_all(&chunk) {
                drop(writer);
                let _ = fs::remove_file(dest_part);
                return Err(format!("disk write error for {}: {e}", dest_part.display()));
            }
            hasher.update(&chunk);
            downloaded = downloaded.saturating_add(chunk.len() as u64);
            on_chunk(chunk.len() as u64);
        }

        if let Err(e) = writer.flush() {
            let _ = fs::remove_file(dest_part);
            return Err(format!("disk flush error for {}: {e}", dest_part.display()));
        }
        drop(writer);

        if expected_size > 0 && downloaded != expected_size {
            let _ = fs::remove_file(dest_part);
            return Err(format!("layer size mismatch (expected {expected_size}, got {downloaded})"));
        }
        let actual_sha = format!("{:x}", hasher.finalize());
        if !actual_sha.eq_ignore_ascii_case(expected_sha256.trim()) {
            let _ = fs::remove_file(dest_part);
            return Err(format!(
                "layer sha256 mismatch (expected {}, got {actual_sha})",
                expected_sha256.trim()
            ));
        }
        Ok(downloaded)
    }

    /// Download only changed layers for `manifest`, verify SHA-256, extract atomically into
    /// `<runtime_dir>/layers/<layer>/<sha256>/`, assemble `releases/<version>/release.json` + `staged.json`,
    /// and continuously emit throttled `PatchStatus` updates.
    #[allow(clippy::too_many_arguments)]
    pub async fn download_and_stage_manifest<F>(
        client: &reqwest::Client,
        manifest: &PatchManifest,
        diff: &LayerDiff,
        runtime_dir: &Path,
        cache_dir: &Path,
        current_version: &str,
        test_base: Option<&str>,
        platform_base: Option<&str>,
        mut on_status: F,
    ) -> Result<StagedPatch, String>
    where
        F: FnMut(&PatchStatus),
    {
        let changed_names: Vec<String> = diff.changed.iter().map(|(n, _)| n.clone()).collect();
        let total_bytes = diff.total_download_bytes;
        let mut downloaded_so_far = 0u64;
        let mut last_emit = Instant::now() - Duration::from_secs(1);

        let initial = PatchStatus::downloading(
            current_version,
            &manifest.version,
            "delta",
            changed_names.clone(),
            0,
            total_bytes,
            &manifest.notes,
            manifest.release_url.clone(),
        );
        let _ = write_patch_status(cache_dir, &initial);
        on_status(&initial);

        let mut layers = diff.carried_forward.clone();
        let downloads_dir = runtime_dir.join("downloads");

        for (layer_name, entry) in &diff.changed {
            let sha = entry.sha256.trim().to_ascii_lowercase();
            let rel_path = format!("layers/{layer_name}/{sha}");
            let layer_dir = runtime_dir.join(&rel_path);

            if layer_dir.is_dir() {
                downloaded_so_far = downloaded_so_far.saturating_add(entry.size);
                let progress = PatchStatus::downloading(
                    current_version,
                    &manifest.version,
                    "delta",
                    changed_names.clone(),
                    downloaded_so_far,
                    total_bytes,
                    &manifest.notes,
                    manifest.release_url.clone(),
                );
                let _ = write_patch_status(cache_dir, &progress);
                on_status(&progress);
            } else {
                if !allowed_layer_url(&entry.url, test_base, platform_base) {
                    return Err(format!("untrusted download URL for layer {layer_name}: {}", entry.url));
                }
                let part_path = downloads_dir.join(format!("{layer_name}-{sha}.tar.gz.part"));
                stream_layer_to_disk(client, &entry.url, &part_path, entry.size, &sha, |delta| {
                    downloaded_so_far = downloaded_so_far.saturating_add(delta);
                    if last_emit.elapsed() >= Duration::from_millis(250) {
                        last_emit = Instant::now();
                        let progress = PatchStatus::downloading(
                            current_version,
                            &manifest.version,
                            "delta",
                            changed_names.clone(),
                            downloaded_so_far,
                            total_bytes,
                            &manifest.notes,
                            manifest.release_url.clone(),
                        );
                        let _ = write_patch_status(cache_dir, &progress);
                        on_status(&progress);
                    }
                })
                .await?;

                let extract_res = extract_tar_gz_atomic(&part_path, &layer_dir);
                let _ = fs::remove_file(&part_path);
                extract_res?;
            }

            layers.insert(
                layer_name.clone(),
                ActiveLayer {
                    sha256: sha,
                    content_sha256: entry.content_sha256.trim().to_ascii_lowercase(),
                    rel_path,
                },
            );
        }

        let release = ReleaseState {
            version: manifest.version.clone(),
            platform: manifest.platform.clone(),
            layers,
            content_hashes: diff.next_content_hashes.clone(),
            shell_bin_changed: diff.shell_bin_changed,
            notes: truncate_notes(&manifest.notes),
            release_url: manifest.release_url.clone(),
            total_download_bytes: total_bytes,
            changed_layers: changed_names,
            previous: None,
            verified: false,
        };

        let status = stage_release(runtime_dir, cache_dir, current_version, &release)?;
        on_status(&status);
        Ok(StagedPatch { release, status })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use flate2::write::GzEncoder;
    use flate2::Compression;

    // Public `test` payload vector from minisign-verify.
    const TEST_MINISIGN_PUBKEY: &str =
        "untrusted comment: minisign public key E7620F1842B4E81F\nRWQf6LRCGA9i53mlYecO4IzT51TGPpvWucNSCh1CBM0QTaLn73Y7GFO3";
    const TEST_MINISIGN_SIG: &str = "untrusted comment: signature from minisign secret key\n\
RUQf6LRCGA9i559r3g7V1qNyJDApGip8MfqcadIgT9CuhV3EMhHoN1mGTkUidF/z7SrlQgXdy8ofjb7bNJJylDOocrCo8KLzZwo=\n\
trusted comment: timestamp:1633700835\tfile:test\tprehashed\n\
wLMDjy9FLAuxZ3q4NlEvkgtyhrr0gtTu6KC4KBJdITbbOeAi1zBIYo0v4iTgt8jJpIidRJnp94ABQkJAgAooBQ==";

    fn make_tar_gz(path: &Path, files: &[(&str, &[u8])]) -> (String, u64) {
        let fh = File::create(path).unwrap();
        let gz = GzEncoder::new(fh, Compression::default());
        let mut builder = tar::Builder::new(gz);
        for (rel, data) in files {
            let mut header = tar::Header::new_gnu();
            header.set_size(data.len() as u64);
            header.set_mode(0o644);
            header.set_cksum();
            builder.append_data(&mut header, rel, *data).unwrap();
        }
        let gz = builder.into_inner().unwrap();
        gz.finish().unwrap();
        let sha = sha256_file(path).unwrap();
        let size = fs::metadata(path).unwrap().len();
        (sha, size)
    }

    fn sample_layer(filename: &str, sha256: &str, size: u64, content_sha256: &str) -> LayerEntry {
        LayerEntry {
            filename: filename.to_string(),
            url: format!("https://github.com/dixonlesley-coder/IBK-openBIM/releases/download/v1.7.0/{filename}"),
            sha256: sha256.to_string(),
            size,
            content_sha256: content_sha256.to_string(),
        }
    }

    #[test]
    fn minisign_signature_verifies_raw_and_base64_and_rejects_tampering() {
        let pubkey_b64 = base64::engine::general_purpose::STANDARD.encode(TEST_MINISIGN_PUBKEY);
        let sig_b64 = base64::engine::general_purpose::STANDARD.encode(TEST_MINISIGN_SIG);

        // Both Tauri base64-wrapped and raw minisign text succeed on authentic bytes.
        verify_manifest_signature(b"test", &sig_b64, &pubkey_b64).expect("b64 sig + b64 pubkey");
        verify_manifest_signature(b"test", TEST_MINISIGN_SIG, &pubkey_b64).expect("raw sig + b64 pubkey");
        verify_manifest_signature(b"test", &sig_b64, TEST_MINISIGN_PUBKEY).expect("b64 sig + raw pubkey");

        // Tampered payload or wrong key is rejected.
        assert!(verify_manifest_signature(b"tampered", &sig_b64, &pubkey_b64).is_err());
        let bad_key = base64::engine::general_purpose::STANDARD.encode(TEST_MINISIGN_PUBKEY.replace("RWQf", "RWQg"));
        assert!(verify_manifest_signature(b"test", &sig_b64, &bad_key).is_err());
    }

    #[test]
    fn manifest_parsing_validates_schema_platform_version_and_layer_safety() {
        let valid_sha = "a".repeat(64);
        let raw = serde_json::json!({
            "schema": MANIFEST_SCHEMA,
            "version": "1.7.0",
            "published_at": "2026-12-13T16:00:00Z",
            "notes": "Fast delta patch",
            "release_url": "https://github.com/dixonlesley-coder/IBK-openBIM/releases/tag/v1.7.0",
            "platform": "windows-x86_64",
            "layers": {
                "app_code": {
                    "filename": "layer-app_code-1.7.0.tar.gz",
                    "url": "https://github.com/dixonlesley-coder/IBK-openBIM/releases/download/v1.7.0/layer-app_code-1.7.0.tar.gz",
                    "sha256": valid_sha,
                    "size": 1024,
                    "content_sha256": "b".repeat(64)
                }
            }
        });
        let parsed = parse_and_validate_manifest(raw.to_string().as_bytes(), "windows-x86_64").unwrap();
        assert_eq!(parsed.version, "1.7.0");
        assert_eq!(parsed.layers.len(), 1);

        // Wrong platform rejected
        assert!(parse_and_validate_manifest(raw.to_string().as_bytes(), "linux-x86_64").is_err());

        // Path traversal filename rejected
        let mut bad = raw.clone();
        bad["layers"]["app_code"]["filename"] = serde_json::json!("../evil.tar.gz");
        assert!(parse_and_validate_manifest(bad.to_string().as_bytes(), "windows-x86_64").is_err());

        // Bad schema rejected
        let mut bad_schema = raw;
        bad_schema["schema"] = serde_json::json!("unknown.v9");
        assert!(parse_and_validate_manifest(bad_schema.to_string().as_bytes(), "windows-x86_64").is_err());
    }

    #[test]
    fn diff_layers_skips_unchanged_carries_forward_and_reverts_to_base() {
        let sha_a = "1".repeat(64);
        let sha_b = "2".repeat(64);
        let sha_c = "3".repeat(64);
        let mut bundled = BTreeMap::new();
        bundled.insert("app_code".to_string(), "code-v1".to_string());
        bundled.insert("frontend_static".to_string(), "fe-v1".to_string());
        bundled.insert("python_deps".to_string(), "py-v1".to_string());

        // Previous patch updated app_code -> code-v2 and python_deps -> py-v2.
        let mut active_layers = BTreeMap::new();
        active_layers.insert(
            "app_code".to_string(),
            ActiveLayer {
                sha256: sha_a.clone(),
                content_sha256: "code-v2".to_string(),
                rel_path: format!("layers/app_code/{sha_a}"),
            },
        );
        active_layers.insert(
            "python_deps".to_string(),
            ActiveLayer {
                sha256: sha_b.clone(),
                content_sha256: "py-v2".to_string(),
                rel_path: format!("layers/python_deps/{sha_b}"),
            },
        );
        let active = ReleaseState {
            version: "1.7.0".to_string(),
            platform: "windows-x86_64".to_string(),
            layers: active_layers,
            content_hashes: BTreeMap::from([
                ("app_code".to_string(), "code-v2".to_string()),
                ("frontend_static".to_string(), "fe-v1".to_string()),
                ("python_deps".to_string(), "py-v2".to_string()),
            ]),
            shell_bin_changed: false,
            notes: String::new(),
            release_url: None,
            total_download_bytes: 0,
            changed_layers: vec![],
            previous: None,
            verified: true,
        };

        // v1.7.1: app_code changes to code-v3, python_deps stays py-v2 (carry forward!),
        // frontend_static stays fe-v1 (bundled!), shell_bin unchanged.
        let manifest = PatchManifest {
            schema: MANIFEST_SCHEMA.to_string(),
            version: "1.7.1".to_string(),
            published_at: String::new(),
            notes: String::new(),
            release_url: None,
            platform: "windows-x86_64".to_string(),
            layers: BTreeMap::from([
                ("app_code".to_string(), sample_layer("app.tar.gz", &sha_c, 500, "code-v3")),
                ("frontend_static".to_string(), sample_layer("fe.tar.gz", &sha_a, 900, "fe-v1")),
                ("python_deps".to_string(), sample_layer("py.tar.gz", &sha_b, 50_000, "py-v2")),
                ("shell_bin".to_string(), sample_layer("shell.tar.gz", &sha_a, 4_000, "exe-v1")),
            ]),
            fallback_installer: None,
        };

        let diff = diff_layers(&manifest, &bundled, Some(&active), Some("exe-v1"));
        assert_eq!(diff.changed.len(), 1);
        assert_eq!(diff.changed[0].0, "app_code");
        assert_eq!(diff.total_download_bytes, 500);
        assert!(!diff.shell_bin_changed);
        assert!(diff.carried_forward.contains_key("python_deps"), "unchanged overlaid layer must be carried forward");
        assert!(!diff.carried_forward.contains_key("frontend_static"));

        // If v1.7.2 reverts python_deps back to bundled py-v1, no download and overlay dropped.
        let mut revert_manifest = manifest;
        revert_manifest.layers.insert("app_code".to_string(), sample_layer("app.tar.gz", &sha_a, 500, "code-v2"));
        revert_manifest.layers.insert("python_deps".to_string(), sample_layer("py.tar.gz", &sha_b, 50_000, "py-v1"));
        let diff_revert = diff_layers(&revert_manifest, &bundled, Some(&active), Some("exe-v1"));
        assert!(diff_revert.changed.is_empty());
        assert!(!diff_revert.carried_forward.contains_key("python_deps"));
        assert!(diff_revert.carried_forward.contains_key("app_code"));
    }

    #[test]
    fn extract_tar_gz_atomic_extracts_cleanly_and_blocks_traversal() {
        let dir = tempfile::tempdir().unwrap();
        let ok_tar = dir.path().join("ok.tar.gz");
        make_tar_gz(&ok_tar, &[("backend/local_server.py", b"print('hi')"), ("rules/a.json", b"{}")]);
        let dest = dir.path().join("layers/app_code/abc");
        extract_tar_gz_atomic(&ok_tar, &dest).expect("valid tar extracts");
        assert_eq!(fs::read_to_string(dest.join("backend/local_server.py")).unwrap(), "print('hi')");
        assert_eq!(fs::read_to_string(dest.join("rules/a.json")).unwrap(), "{}");

        // Build a malicious tar containing `../escape.txt` directly with raw header bytes.
        let bad_tar = dir.path().join("bad.tar.gz");
        {
            let fh = File::create(&bad_tar).unwrap();
            let gz = GzEncoder::new(fh, Compression::default());
            let mut builder = tar::Builder::new(gz);
            let mut header = tar::Header::new_gnu();
            let payload = b"pwned";
            header.set_size(payload.len() as u64);
            header.set_mode(0o644);
            // Write raw `../escape.txt` into the tar header name field (bypasses Builder::append_data check).
            let raw_name = b"../escape.txt";
            header.as_gnu_mut().unwrap().name[..raw_name.len()].copy_from_slice(raw_name);
            header.set_cksum();
            builder.append(&header, &payload[..]).unwrap();
            builder.into_inner().unwrap().finish().unwrap();
        }
        let bad_dest = dir.path().join("layers/app_code/evil");
        assert!(extract_tar_gz_atomic(&bad_tar, &bad_dest).is_err());
        assert!(!bad_dest.exists());
        assert!(!dir.path().join("layers/app_code/escape.txt").exists());
    }

    #[test]
    fn stage_promote_verify_rollback_and_gc_lifecycle() {
        let dir = tempfile::tempdir().unwrap();
        let runtime_dir = dir.path().join("runtime");
        let cache_dir = dir.path().join("cache");

        // Create extracted layer dirs for v1.7.0 and v1.8.0 plus an orphan layer.
        let l1 = runtime_dir.join("layers/app_code/sha1");
        let l2 = runtime_dir.join("layers/app_code/sha2");
        let orphan = runtime_dir.join("layers/app_code/orphan");
        fs::create_dir_all(&l1).unwrap();
        fs::create_dir_all(&l2).unwrap();
        fs::create_dir_all(&orphan).unwrap();

        let make_state = |ver: &str, sha: &str| ReleaseState {
            version: ver.to_string(),
            platform: "windows-x86_64".to_string(),
            layers: BTreeMap::from([(
                "app_code".to_string(),
                ActiveLayer {
                    sha256: sha.to_string(),
                    content_sha256: format!("c-{sha}"),
                    rel_path: format!("layers/app_code/{sha}"),
                },
            )]),
            content_hashes: BTreeMap::from([("app_code".to_string(), format!("c-{sha}"))]),
            shell_bin_changed: false,
            notes: format!("Release {ver}"),
            release_url: Some(format!("https://github.com/x/y/releases/tag/v{ver}")),
            total_download_bytes: 2048,
            changed_layers: vec!["app_code".to_string()],
            previous: None,
            verified: false,
        };

        // Stage and promote v1.7.0.
        let status1 = stage_release(&runtime_dir, &cache_dir, "1.6.0", &make_state("1.7.0", "sha1")).unwrap();
        assert_eq!(status1.state, "ready");
        assert_eq!(status1.ready_version.as_deref(), Some("1.7.0"));
        assert_eq!(read_patch_status(&cache_dir).unwrap().schema, STATUS_SCHEMA);

        let promoted1 = promote_staged(&runtime_dir).unwrap().expect("v1.7.0 promoted");
        assert_eq!(promoted1.version, "1.7.0");
        assert!(read_staged(&runtime_dir).is_none());
        mark_active_verified(&runtime_dir).unwrap();
        assert!(read_active(&runtime_dir).unwrap().verified);
        reconcile_status_after_boot(&cache_dir, "1.7.0");
        assert_eq!(read_patch_status(&cache_dir).unwrap().state, "up_to_date");

        // Stage and promote v1.8.0 (keeps v1.7.0 as previous).
        stage_release(&runtime_dir, &cache_dir, "1.7.0", &make_state("1.8.0", "sha2")).unwrap();
        let promoted2 = promote_staged(&runtime_dir).unwrap().expect("v1.8.0 promoted");
        assert_eq!(promoted2.version, "1.8.0");
        assert_eq!(promoted2.previous.as_ref().unwrap().version, "1.7.0");

        // GC removes orphan but keeps sha1 (previous) and sha2 (active).
        assert_eq!(gc_unused_layers(&runtime_dir), 1);
        assert!(l1.is_dir() && l2.is_dir() && !orphan.exists());

        // Rollback v1.8.0 -> restores v1.7.0 and records 1.8.0 as failed.
        let rb = rollback_active(&runtime_dir, "1.8.0").unwrap();
        assert_eq!(rb.failed_version, "1.8.0");
        assert_eq!(rb.restored_version.as_deref(), Some("1.7.0"));
        assert!(is_version_failed(&runtime_dir, "1.8.0"));
        assert_eq!(read_active(&runtime_dir).unwrap().version, "1.7.0");

        // Re-staging failed v1.8.0 is refused during promotion.
        stage_release(&runtime_dir, &cache_dir, "1.7.0", &make_state("1.8.0", "sha2")).unwrap();
        assert!(promote_staged(&runtime_dir).is_err());

        // Rolling back v1.7.0 (no previous) removes active.json -> falls back to bundled resources.
        let rb2 = rollback_active(&runtime_dir, "1.7.0").unwrap();
        assert_eq!(rb2.restored_version, None);
        assert!(read_active(&runtime_dir).is_none());
    }

    #[test]
    fn shell_bin_swap_renames_old_copies_new_and_cleans_up() {
        let dir = tempfile::tempdir().unwrap();
        let cur = dir.path().join("opentakeoff.exe");
        let next = dir.path().join("new_opentakeoff.exe");
        fs::write(&cur, b"old-binary-v1").unwrap();
        fs::write(&next, b"new-binary-v2").unwrap();

        let old = swap_executable_rename_and_copy(&cur, &next).expect("swap succeeds");
        assert_eq!(old, dir.path().join("opentakeoff.exe.old"));
        assert_eq!(fs::read(&cur).unwrap(), b"new-binary-v2");
        assert_eq!(fs::read(&old).unwrap(), b"old-binary-v1");

        assert!(cleanup_old_exe_at(&cur));
        assert!(!old.exists());

        // Verify swap_shell_binary_at checks content_sha256, swaps files, and clears shell_bin_changed.
        let rt = dir.path().join("runtime");
        let layer_dir = rt.join("layers/shell_bin/sha_shell");
        fs::create_dir_all(&layer_dir).unwrap();
        let bin_name = if cfg!(windows) { "opentakeoff.exe" } else { "opentakeoff" };
        let staged_bin = layer_dir.join(bin_name);
        fs::write(&staged_bin, b"new-shell-v3").unwrap();
        let staged_hash = sha256_bytes(b"new-shell-v3");
        let target_exe = dir.path().join(bin_name);
        fs::write(&target_exe, b"running-shell-v2").unwrap();
        let mut active = ReleaseState {
            version: "1.7.0".to_string(),
            platform: current_platform().to_string(),
            layers: BTreeMap::from([(
                "shell_bin".to_string(),
                ActiveLayer {
                    sha256: "sha_shell".to_string(),
                    content_sha256: staged_hash,
                    rel_path: "layers/shell_bin/sha_shell".to_string(),
                },
            )]),
            content_hashes: BTreeMap::new(),
            shell_bin_changed: true,
            notes: String::new(),
            release_url: None,
            total_download_bytes: 12,
            changed_layers: vec!["shell_bin".to_string()],
            previous: None,
            verified: false,
        };
        swap_shell_binary_at(&rt, &mut active, &target_exe).expect("swap_shell_binary_at succeeds");
        assert!(!active.shell_bin_changed);
        assert_eq!(fs::read(&target_exe).unwrap(), b"new-shell-v3");
        assert!(!read_active(&rt).unwrap().shell_bin_changed);

        // prune_stale_overlays deletes active.json older than bundled version and GCs unused layers.
        assert!(prune_stale_overlays(&rt, "1.8.0"));
        assert!(read_active(&rt).is_none());
        assert!(!layer_dir.exists());
    }

    #[test]
    fn allowed_layer_url_enforces_https_github_or_test_origin() {
        assert!(allowed_layer_url(
            "https://github.com/dixonlesley-coder/IBK-openBIM/releases/download/v1.7.0/layer.tar.gz",
            None,
            None
        ));
        assert!(allowed_layer_url("https://objects.githubusercontent.com/abc/layer.tar.gz", None, None));
        assert!(!allowed_layer_url("http://github.com/x/y/layer.tar.gz", None, None));
        assert!(!allowed_layer_url("https://evil.example/layer.tar.gz", None, None));
        assert!(!allowed_layer_url("https://user:pass@github.com/x/y/layer.tar.gz", None, None));
        assert!(allowed_layer_url(
            "http://127.0.0.1:8912/layer.tar.gz",
            Some("http://127.0.0.1:8912"),
            None
        ));
        assert!(!allowed_layer_url(
            "http://127.0.0.1:9999/layer.tar.gz",
            Some("http://127.0.0.1:8912"),
            None
        ));
    }

    #[test]
    fn bundled_layer_hashes_reads_build_info_and_lock_fallback() {
        let dir = tempfile::tempdir().unwrap();
        fs::write(
            dir.path().join("BUILD-INFO.json"),
            serde_json::json!({
                "version": "1.6.0",
                "lock_sha256": "LOCKHASH",
                "layers": {
                    "app_code": "APPHASH",
                    "frontend_static": "FEHASH"
                }
            })
            .to_string(),
        )
        .unwrap();
        let (ver, hashes) = bundled_layer_hashes(dir.path());
        assert_eq!(ver.as_deref(), Some("1.6.0"));
        assert_eq!(hashes.get("app_code").map(String::as_str), Some("apphash"));
        assert_eq!(hashes.get("frontend_static").map(String::as_str), Some("fehash"));
        assert_eq!(hashes.get("python_deps").map(String::as_str), Some("lockhash"));
    }

    #[cfg(feature = "updater")]
    #[test]
    fn stream_layer_to_disk_and_stage_from_local_http_server() {
        use std::io::{Read, Write};
        use std::net::TcpListener;

        let dir = tempfile::tempdir().unwrap();
        let archive_path = dir.path().join("src-layer.tar.gz");
        let (archive_sha, archive_size) = make_tar_gz(
            &archive_path,
            &[("index.html", b"<!doctype html><h1>v1.7</h1>"), ("assets/app.js", b"console.log(1);")],
        );
        let archive_bytes = fs::read(&archive_path).unwrap();

        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let port = listener.local_addr().unwrap().port();
        let server_bytes = archive_bytes.clone();
        let server = std::thread::spawn(move || {
            let (mut stream, _) = listener.accept().unwrap();
            let mut req_buf = [0u8; 1024];
            let _ = stream.read(&mut req_buf);
            let header = format!(
                "HTTP/1.1 200 OK\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
                server_bytes.len()
            );
            stream.write_all(header.as_bytes()).unwrap();
            stream.write_all(&server_bytes).unwrap();
            stream.flush().unwrap();
        });

        let base = format!("http://127.0.0.1:{port}");
        let manifest = PatchManifest {
            schema: MANIFEST_SCHEMA.to_string(),
            version: "1.7.0".to_string(),
            published_at: "2026-12-13T16:00:00Z".to_string(),
            notes: "Metric splash & delta patch".to_string(),
            release_url: Some("https://github.com/dixonlesley-coder/IBK-openBIM/releases/tag/v1.7.0".to_string()),
            platform: current_platform().to_string(),
            layers: BTreeMap::from([(
                "frontend_static".to_string(),
                LayerEntry {
                    filename: "layer-frontend_static-1.7.0.tar.gz".to_string(),
                    url: format!("{base}/layer-frontend_static-1.7.0.tar.gz"),
                    sha256: archive_sha.clone(),
                    size: archive_size,
                    content_sha256: "fe-v17".to_string(),
                },
            )]),
            fallback_installer: None,
        };
        let diff = diff_layers(&manifest, &BTreeMap::new(), None, None);
        let runtime_dir = dir.path().join("runtime");
        let cache_dir = dir.path().join("cache");
        let client = net::build_http_client("IBK-openBIM-test/1.6.0").unwrap();
        let mut seen_states = Vec::new();

        let staged = tauri::async_runtime::block_on(net::download_and_stage_manifest(
            &client,
            &manifest,
            &diff,
            &runtime_dir,
            &cache_dir,
            "1.6.0",
            Some(&base),
            None,
            |s| seen_states.push(s.state.clone()),
        ))
        .expect("delta download & stage succeeds");

        server.join().unwrap();
        assert_eq!(staged.release.version, "1.7.0");
        assert_eq!(staged.status.state, "ready");
        assert_eq!(staged.status.patch_mode, "delta");
        assert_eq!(staged.status.changed_layers, vec!["frontend_static"]);
        assert!(seen_states.first().map(String::as_str) == Some("downloading"));
        assert!(seen_states.last().map(String::as_str) == Some("ready"));

        let extracted = runtime_dir.join(format!("layers/frontend_static/{archive_sha}/index.html"));
        assert_eq!(fs::read_to_string(extracted).unwrap(), "<!doctype html><h1>v1.7</h1>");
        assert_eq!(read_patch_status(&cache_dir).unwrap().ready_version.as_deref(), Some("1.7.0"));
    }

    #[cfg(feature = "updater")]
    #[test]
    fn fetch_verified_manifest_handles_404_fallback_and_rejects_tampered_sig() {
        use std::io::{Read, Write};
        use std::net::TcpListener;

        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let port = listener.local_addr().unwrap().port();
        let server = std::thread::spawn(move || {
            for _ in 0..3 {
                let (mut stream, _) = listener.accept().unwrap();
                let mut req_buf = [0u8; 1024];
                let n = stream.read(&mut req_buf).unwrap();
                let req = String::from_utf8_lossy(&req_buf[..n]);
                let resp = if req.starts_with("GET /missing/") {
                    "HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".to_string()
                } else if req.starts_with("GET /tampered/patch-manifest.json ") {
                    let body = r#"{"schema":"ibk.patch_manifest.v1","version":"1.7.0","platform":"windows-x86_64","layers":{}}"#;
                    format!(
                        "HTTP/1.1 200 OK\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",
                        body.len(),
                        body
                    )
                } else {
                    let sig = base64::engine::general_purpose::STANDARD.encode(TEST_MINISIGN_SIG);
                    format!(
                        "HTTP/1.1 200 OK\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",
                        sig.len(),
                        sig
                    )
                };
                stream.write_all(resp.as_bytes()).unwrap();
                stream.flush().unwrap();
            }
        });

        let client = net::build_http_client("IBK-openBIM-test/1.6.0").unwrap();
        let pubkey_b64 = base64::engine::general_purpose::STANDARD.encode(TEST_MINISIGN_PUBKEY);

        // 404 -> NotAvailable (safe fallback to legacy Tauri updater)
        let missing = tauri::async_runtime::block_on(net::fetch_verified_manifest(
            &client,
            &format!("http://127.0.0.1:{port}/missing/patch-manifest.json"),
            &format!("http://127.0.0.1:{port}/missing/patch-manifest.json.sig"),
            &pubkey_b64,
            "windows-x86_64",
        ));
        assert!(matches!(missing, net::FetchManifestOutcome::NotAvailable(_)));

        // Tampered payload -> Error (never silently downgraded)
        let tampered = tauri::async_runtime::block_on(net::fetch_verified_manifest(
            &client,
            &format!("http://127.0.0.1:{port}/tampered/patch-manifest.json"),
            &format!("http://127.0.0.1:{port}/tampered/patch-manifest.json.sig"),
            &pubkey_b64,
            "windows-x86_64",
        ));
        assert!(matches!(tampered, net::FetchManifestOutcome::Error(_)));

        server.join().unwrap();
    }

    #[cfg(feature = "updater")]
    #[test]
    fn stream_layer_to_disk_rejects_sha256_mismatch_and_deletes_part_file() {
        use std::io::{Read, Write};
        use std::net::TcpListener;

        let dir = tempfile::tempdir().unwrap();
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let port = listener.local_addr().unwrap().port();
        let server = std::thread::spawn(move || {
            let (mut stream, _) = listener.accept().unwrap();
            let mut req_buf = [0u8; 1024];
            let _ = stream.read(&mut req_buf);
            let body = b"corrupted-layer-bytes";
            let header = format!(
                "HTTP/1.1 200 OK\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
                body.len()
            );
            stream.write_all(header.as_bytes()).unwrap();
            stream.write_all(body).unwrap();
            stream.flush().unwrap();
        });

        let client = net::build_http_client("IBK-openBIM-test/1.6.0").unwrap();
        let part = dir.path().join("downloads/layer.tar.gz.part");
        let res = tauri::async_runtime::block_on(net::stream_layer_to_disk(
            &client,
            &format!("http://127.0.0.1:{port}/layer.tar.gz"),
            &part,
            21,
            &"0".repeat(64),
            |_| {},
        ));
        server.join().unwrap();
        assert!(res.is_err());
        assert!(!part.exists(), ".part file must be removed on SHA-256 mismatch");
    }
}
