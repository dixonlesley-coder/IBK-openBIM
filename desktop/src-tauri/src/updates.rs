//! Update channels and the small decisions around them (no network, no window: unit-tested).
//!
//! * **stable** — `latest.json` on the newest GitHub Release (`/releases/latest/download/latest.json`), published
//!   by the release workflow for every `vX.Y.Z` tag.
//! * **beta** — `beta.json` on the rolling `updater-beta` release, refreshed by every build of `main`
//!   (versions like `0.2.1-beta.57`). People who turn on *Beta updates* get whichever of the two is newer, so a
//!   stable release that overtakes the last beta still reaches them.
//!
//! Every update is verified against the updater public key compiled into the app (`plugins.updater.pubkey`), so
//! the manifest host can only offer builds signed with the owner's private key.

use semver::Version;

/// GitHub repository that publishes releases (set by the release workflow; the public app repository by default).
pub const DEFAULT_REPO: &str = "dixonlesley-coder/IBK-openBIM";
/// The rolling release that holds `beta.json`.
pub const BETA_RELEASE_TAG: &str = "updater-beta";
/// How often a running app looks for updates (it also looks shortly after start).
pub const CHECK_EVERY: std::time::Duration = std::time::Duration::from_secs(6 * 60 * 60);
/// The placeholder in `tauri.conf.json` until the owner generates the updater key pair.
pub const PUBKEY_PLACEHOLDER: &str = "REPLACE_WITH_UPDATER_PUBLIC_KEY";

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Channel {
    Stable,
    Beta,
}

impl Channel {
    /// The channel's name in the platform's update URL.
    pub fn slug(self) -> &'static str {
        match self {
            Channel::Stable => "stable",
            Channel::Beta => "beta",
        }
    }

    pub fn manifest_name(self) -> &'static str {
        match self {
            Channel::Stable => "latest.json",
            Channel::Beta => "beta.json",
        }
    }
}

/// Where a channel's manifest lives. `base` (from `OTP_UPDATE_BASE_URL`) replaces GitHub for local tests; the
/// signature check still applies.
pub fn manifest_url(channel: Channel, repo: &str, base: Option<&str>) -> String {
    if let Some(base) = base.map(|b| b.trim_end_matches('/')).filter(|b| !b.is_empty()) {
        return format!("{base}/{}", channel.manifest_name());
    }
    match channel {
        Channel::Stable => format!("https://github.com/{repo}/releases/latest/download/latest.json"),
        Channel::Beta => format!("https://github.com/{repo}/releases/download/{BETA_RELEASE_TAG}/beta.json"),
    }
}

/// Where a channel's delta `patch-manifest.json` lives.
pub fn patch_manifest_url(channel: Channel, repo: &str, base: Option<&str>) -> String {
    if let Some(base) = base.map(|b| b.trim_end_matches('/')).filter(|b| !b.is_empty()) {
        return format!("{base}/{}", crate::patch_updater::PATCH_MANIFEST_NAME);
    }
    match channel {
        Channel::Stable => {
            format!("https://github.com/{repo}/releases/latest/download/{}", crate::patch_updater::PATCH_MANIFEST_NAME)
        }
        Channel::Beta => format!(
            "https://github.com/{repo}/releases/download/{BETA_RELEASE_TAG}/{}",
            crate::patch_updater::PATCH_MANIFEST_NAME
        ),
    }
}

/// Signature URL (`patch-manifest.json.sig`) corresponding to [`patch_manifest_url`].
pub fn patch_manifest_sig_url(channel: Channel, repo: &str, base: Option<&str>) -> String {
    format!("{}.sig", patch_manifest_url(channel, repo, base))
}

/// The one request header that carries the anonymous install ID (only to an explicit update server, never to GitHub).
pub const INSTALL_HEADER: &str = "X-OT-Install";
/// The update server is asked at most this often (seconds); the rest of the time updates come from GitHub directly.
pub const PLATFORM_EVERY_S: u64 = 24 * 60 * 60;

/// Where a custom update server is: only used when `OTP_UPDATE_PLATFORM_URL` is explicitly set (non-empty);
/// production builds go straight to GitHub Releases with zero third-party traffic.
pub fn platform_base(env_platform: Option<&str>, _env_base: Option<&str>) -> Option<String> {
    env_platform.map(|v| v.trim().trim_end_matches('/')).filter(|v| !v.is_empty()).map(str::to_owned)
}

pub fn platform_url(platform_base: &str, channel: Channel) -> String {
    format!(
        "{}/{}.json?target={{{{target}}}}&arch={{{{arch}}}}&version={{{{current_version}}}}",
        platform_base.trim_end_matches('/'),
        channel.slug()
    )
}

/// Has a day passed since the update server was last asked? (A clock that went backwards counts as due.)
pub fn platform_due(last_checked: Option<u64>, now: u64) -> bool {
    match last_checked {
        Some(last) if now >= last => now - last >= PLATFORM_EVERY_S,
        _ => true,
    }
}

/// One place to ask for a channel's manifest. `install_id` is set only on an explicit update server endpoint.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Endpoint {
    pub url: String,
    pub install_id: Option<String>,
    pub platform: bool,
}

/// The endpoints to try for a channel, in order: the custom update server first (when configured, allowed, and due);
/// GitHub (or the test base) always, without the header, so updates still work when the server is down or opted out.
pub fn endpoints(
    channel: Channel,
    repo: &str,
    base: Option<&str>,
    platform: Option<&str>,
    install_id: Option<&str>,
    platform_is_due: bool,
) -> Vec<Endpoint> {
    let mut list = Vec::new();
    if let (Some(platform), Some(id), true) = (platform, install_id, platform_is_due) {
        list.push(Endpoint { url: platform_url(platform, channel), install_id: Some(id.to_string()), platform: true });
    }
    list.push(Endpoint { url: manifest_url(channel, repo, base), install_id: None, platform: false });
    list
}

/// The channels to check: stable always, beta too when the person opted in.
pub fn channels(beta_updates: bool) -> &'static [Channel] {
    if beta_updates { &[Channel::Stable, Channel::Beta] } else { &[Channel::Stable] }
}

/// Is the compiled-in updater key a real one? Until the owner pastes theirs, the app does not check at all.
pub fn pubkey_configured(pubkey: &str) -> bool {
    let key = pubkey.trim();
    !key.is_empty() && key != PUBKEY_PLACEHOLDER
}

/// Of the versions the channels offered (each already newer than the running app), the one to install.
pub fn newest<'a>(offers: impl IntoIterator<Item = &'a str>) -> Option<&'a str> {
    offers
        .into_iter()
        .filter_map(|v| Version::parse(v.trim_start_matches('v')).ok().map(|parsed| (parsed, v)))
        .max_by(|a, b| a.0.cmp(&b.0))
        .map(|(_, v)| v)
}

/// What to say when no update was found: "up to date" only if every channel answered.
pub fn no_update_message(current: &str, failed_channels: &[&str]) -> String {
    if failed_channels.is_empty() {
        format!("IBK-openBIM {current} is up to date.")
    } else {
        format!(
            "Could not check for updates ({} unreachable); IBK-openBIM {current} keeps running. It tries again in 6 hours.",
            failed_channels.join(", ")
        )
    }
}

/// The "Update available" banner the shell injects into the app page. Its button is a link to
/// [`APPLY_PATH`], which the window's navigation guard turns into "restart to update" (the page has no IPC).
pub const APPLY_PATH: &str = "/__otp_desktop/restart-to-update";
/// Navigation trigger used by the frontend (`About.jsx`) to run an immediate silent Rust delta update check.
pub const CHECK_UPDATES_PATH: &str = "/__otp_desktop/check-updates";
/// Navigation trigger used by the frontend when a release installer was downloaded to `<cache>/github-updates`.
pub const INSTALL_DOWNLOADED_PATH: &str = "/__otp_desktop/install-downloaded-update";

fn sanitize_js_json(raw_json: &str) -> String {
    raw_json
        .replace('<', "\\u003c")
        .replace('>', "\\u003e")
        .replace('&', "\\u0026")
        .replace('\u{2028}', "\\u2028")
        .replace('\u{2029}', "\\u2029")
}

/// Push the unified `PatchStatus` JSON object into the webview without navigating or reloading.
pub fn state_event_js(status: &crate::patch_updater::PatchStatus) -> String {
    let raw = serde_json::to_string(status).unwrap_or_else(|_| "{}".to_string());
    let safe = sanitize_js_json(&raw);
    format!(
        r#"(function(){{
  var s = {safe};
  window.__OTP_DESKTOP_UPDATE_STATE = s;
  if (s && s.state === 'ready' && s.ready_version) {{
    window.__OTP_DESKTOP_UPDATE_READY = String(s.ready_version);
  }}
  try {{ window.dispatchEvent(new CustomEvent('otp:desktop-update-state', {{ detail: s }})); }} catch(e) {{}}
}})();"#
    )
}

pub fn banner_js(version: &str) -> String {
    banner_js_with_details(version, "full", 0, &[])
}

pub fn banner_js_with_details(version: &str, patch_mode: &str, total_bytes: u64, changed_layers: &[String]) -> String {
    let version: String = version.chars().filter(|c| c.is_ascii_alphanumeric() || matches!(c, '.' | '-' | '+')).collect();
    let mode = if patch_mode == "delta" { "delta" } else { "full" };
    let layers_json = sanitize_js_json(&serde_json::to_string(changed_layers).unwrap_or_else(|_| "[]".to_string()));
    format!(
        r#"(function(){{
  window.__OTP_DESKTOP_UPDATE_READY = '{version}';
  try {{ window.dispatchEvent(new CustomEvent('otp:desktop-update-ready', {{ detail: {{ version: '{version}', patch_mode: '{mode}', total_bytes: {total_bytes}, changed_layers: {layers_json} }} }})); }} catch(e) {{}}
  if (document.getElementById('otp-desktop-update') || document.querySelector('[data-testid="top-update-btn"]')) return;
  var bar = document.createElement('div');
  bar.id = 'otp-desktop-update';
  bar.setAttribute('role', 'status');
  bar.style.cssText = 'position:fixed;right:16px;bottom:16px;z-index:2147483647;display:flex;gap:12px;align-items:center;'
    + 'padding:10px 14px;border-radius:10px;background:#15191c;color:#e8eced;font:14px/1.4 system-ui,-apple-system,Segoe UI,sans-serif;'
    + 'box-shadow:0 6px 24px rgba(0,0,0,.25)';
  var text = document.createElement('span');
  text.textContent = 'Update available — IBK-openBIM {version}';
  var go = document.createElement('a');
  go.href = '{APPLY_PATH}';
  go.textContent = 'Restart to update';
  go.style.cssText = 'color:#0c0e0f;background:#62d4dc;padding:6px 10px;border-radius:6px;text-decoration:none;font-weight:600';
  var later = document.createElement('button');
  later.type = 'button';
  later.textContent = 'Later';
  later.style.cssText = 'background:none;border:0;color:#9aa6ad;cursor:pointer;font:inherit';
  later.onclick = function(){{ bar.remove(); }};
  bar.append(text, go, later);
  (document.body || document.documentElement).appendChild(bar);
}})();"#
    )
}

/// Before installing: leave the current page inside the app (React unmounts the canvas, which flushes a pending
/// save), so the next navigation does not interrupt a save in flight.
pub const FLUSH_JS: &str = "try{history.pushState(null,'','/');window.dispatchEvent(new PopStateEvent('popstate'));}catch(e){}";

#[derive(Debug, Clone, serde::Deserialize, PartialEq, Eq)]
pub struct PendingUpdate {
    #[serde(default)]
    pub version: String,
    pub filename: String,
    #[serde(default)]
    pub sha256: String,
    #[serde(default)]
    pub size: Option<u64>,
}

/// Compute lowercase hex SHA-256 of a byte reader (FIPS 180-4, zero external crates).
pub fn sha256_reader<R: std::io::Read>(mut reader: R) -> std::io::Result<String> {
    const K: [u32; 64] = [
        0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
        0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
        0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
        0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
        0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
        0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
        0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
        0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
    ];
    let mut state: [u32; 8] = [
        0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19,
    ];
    let compress = |state: &mut [u32; 8], block: &[u8; 64]| {
        let mut w = [0u32; 64];
        for (i, chunk) in block.chunks_exact(4).enumerate() {
            w[i] = u32::from_be_bytes([chunk[0], chunk[1], chunk[2], chunk[3]]);
        }
        for i in 16..64 {
            let s0 = w[i - 15].rotate_right(7) ^ w[i - 15].rotate_right(18) ^ (w[i - 15] >> 3);
            let s1 = w[i - 2].rotate_right(17) ^ w[i - 2].rotate_right(19) ^ (w[i - 2] >> 10);
            w[i] = w[i - 16].wrapping_add(s0).wrapping_add(w[i - 7]).wrapping_add(s1);
        }
        let [mut a, mut b, mut c, mut d, mut e, mut f, mut g, mut h] = *state;
        for i in 0..64 {
            let s1 = e.rotate_right(6) ^ e.rotate_right(11) ^ e.rotate_right(25);
            let ch = (e & f) ^ ((!e) & g);
            let temp1 = h.wrapping_add(s1).wrapping_add(ch).wrapping_add(K[i]).wrapping_add(w[i]);
            let s0 = a.rotate_right(2) ^ a.rotate_right(13) ^ a.rotate_right(22);
            let maj = (a & b) ^ (a & c) ^ (b & c);
            let temp2 = s0.wrapping_add(maj);
            h = g;
            g = f;
            f = e;
            e = d.wrapping_add(temp1);
            d = c;
            c = b;
            b = a;
            a = temp1.wrapping_add(temp2);
        }
        for (s, v) in state.iter_mut().zip([a, b, c, d, e, f, g, h]) {
            *s = s.wrapping_add(v);
        }
    };

    let mut buf = [0u8; 64 * 1024];
    let mut rem = [0u8; 64];
    let mut rem_len = 0usize;
    let mut total_bytes: u64 = 0;

    loop {
        let n = reader.read(&mut buf)?;
        if n == 0 {
            break;
        }
        total_bytes = total_bytes.saturating_add(n as u64);
        let mut slice = &buf[..n];
        if rem_len > 0 {
            let take = (64 - rem_len).min(slice.len());
            rem[rem_len..rem_len + take].copy_from_slice(&slice[..take]);
            rem_len += take;
            slice = &slice[take..];
            if rem_len == 64 {
                compress(&mut state, &rem);
                rem_len = 0;
            }
        }
        for chunk in slice.chunks_exact(64) {
            let block: &[u8; 64] = chunk.try_into().expect("64-byte chunk");
            compress(&mut state, block);
        }
        let tail = slice.chunks_exact(64).remainder();
        if !tail.is_empty() {
            rem[..tail.len()].copy_from_slice(tail);
            rem_len = tail.len();
        }
    }

    rem[rem_len] = 0x80;
    rem_len += 1;
    if rem_len > 56 {
        rem[rem_len..].fill(0);
        compress(&mut state, &rem);
        rem.fill(0);
        rem_len = 0;
    }
    rem[rem_len..56].fill(0);
    rem[56..64].copy_from_slice(&(total_bytes * 8).to_be_bytes());
    compress(&mut state, &rem);

    let mut out = String::with_capacity(64);
    for w in state {
        out.push_str(&format!("{w:08x}"));
    }
    Ok(out)
}

/// Locate `<cache>/github-updates/pending.json`, validate its fields and confined file path, and verify its
/// size / SHA-256 (when provided) before handing the installer path to the shell.
pub fn resolve_pending_installer(cache_dir: &std::path::Path) -> Result<(PendingUpdate, std::path::PathBuf), String> {
    let updates_dir = cache_dir.join("github-updates");
    let pending_path = updates_dir.join("pending.json");
    let raw = std::fs::read(&pending_path).map_err(|e| format!("could not read {}: {e}", pending_path.display()))?;
    let pending: PendingUpdate = serde_json::from_slice(&raw).map_err(|e| format!("invalid pending.json: {e}"))?;
    let name = pending.filename.trim();
    if name.is_empty()
        || name.contains('/')
        || name.contains('\\')
        || name.contains("..")
        || name.contains('\0')
        || std::path::Path::new(name).file_name().and_then(|s| s.to_str()) != Some(name)
    {
        return Err("invalid installer filename in pending.json".to_string());
    }
    let canon_dir = updates_dir.canonicalize().map_err(|e| format!("updates directory missing: {e}"))?;
    let file = updates_dir.join(name);
    let canon_file = file.canonicalize().map_err(|e| format!("downloaded installer missing: {e}"))?;
    if canon_file.parent() != Some(canon_dir.as_path()) {
        return Err("downloaded installer escapes updates directory".to_string());
    }
    let meta = std::fs::metadata(&canon_file).map_err(|e| format!("cannot inspect installer: {e}"))?;
    if !meta.is_file() || meta.len() == 0 {
        return Err("downloaded installer is not a non-empty regular file".to_string());
    }
    if let Some(expected_size) = pending.size {
        if expected_size == 0 || meta.len() != expected_size {
            return Err(format!("installer size mismatch (expected {expected_size}, got {})", meta.len()));
        }
    }
    let expected_sha = pending.sha256.trim();
    if !expected_sha.is_empty() {
        let fh = std::fs::File::open(&canon_file).map_err(|e| format!("cannot open installer for verification: {e}"))?;
        let actual_sha = sha256_reader(fh).map_err(|e| format!("cannot hash installer: {e}"))?;
        if !actual_sha.eq_ignore_ascii_case(expected_sha) {
            return Err("installer sha256 mismatch".to_string());
        }
    }
    Ok((pending, canon_file))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn manifests_live_on_github_releases_or_a_test_server() {
        assert_eq!(
            manifest_url(Channel::Stable, "dixonlesley-coder/IBK-openBIM", None),
            "https://github.com/dixonlesley-coder/IBK-openBIM/releases/latest/download/latest.json"
        );
        assert_eq!(
            manifest_url(Channel::Beta, "dixonlesley-coder/IBK-openBIM", None),
            "https://github.com/dixonlesley-coder/IBK-openBIM/releases/download/updater-beta/beta.json"
        );
        assert_eq!(manifest_url(Channel::Beta, "x/y", Some("http://127.0.0.1:8900/")), "http://127.0.0.1:8900/beta.json");
        assert_eq!(manifest_url(Channel::Stable, "x/y", Some("")), "https://github.com/x/y/releases/latest/download/latest.json");
    }

    #[test]
    fn beta_adds_a_channel_and_the_newest_offer_wins() {
        assert_eq!(channels(false), &[Channel::Stable]);
        assert_eq!(channels(true), &[Channel::Stable, Channel::Beta]);
        assert_eq!(newest(["0.2.0", "0.2.1-beta.7"]), Some("0.2.1-beta.7"));
        // A stable release overtakes the last beta of its line.
        assert_eq!(newest(["0.3.0", "0.3.0-beta.12"]), Some("0.3.0"));
        assert_eq!(newest(["v0.2.0"]), Some("v0.2.0"));
        assert_eq!(newest(["not-a-version"]), None);
        assert_eq!(newest(Vec::<&str>::new()), None);
    }

    #[test]
    fn a_failed_check_is_not_reported_as_up_to_date() {
        assert_eq!(no_update_message("1.4.0", &[]), "IBK-openBIM 1.4.0 is up to date.");
        let m = no_update_message("1.4.0", &["beta.json"]);
        assert!(m.starts_with("Could not check for updates (beta.json unreachable)") && !m.contains("up to date"), "{m}");
    }

    #[test]
    fn placeholder_key_disables_updates() {
        assert!(!pubkey_configured(PUBKEY_PLACEHOLDER));
        assert!(!pubkey_configured("  "));
        assert!(pubkey_configured("dW50cnVzdGVkIGNvbW1lbnQ6IG1pbmlzaWduIHB1YmxpYyBrZXk6"));
    }

    #[test]
    fn banner_links_to_the_apply_path_and_cannot_be_injected_into() {
        let js = banner_js("1.4.1-beta.3");
        assert!(js.contains(APPLY_PATH) && js.contains("IBK-openBIM 1.4.1-beta.3") && js.contains("Restart to update"));
        assert!(js.contains("window.__OTP_DESKTOP_UPDATE_READY = '1.4.1-beta.3';"));
        assert!(js.contains("otp:desktop-update-ready"));
        assert!(js.contains("[data-testid=\"top-update-btn\"]"));
        let hostile = banner_js("1.0.0'</script><script>alert(1)//");
        assert!(!hostile.contains('\'') || !hostile.contains("alert(1)//'"), "{hostile}");
        assert!(hostile.contains("IBK-openBIM 1.0.0scriptscriptalert1"));
    }

    #[test]
    fn the_install_id_goes_only_to_the_platform_and_only_when_allowed_and_due() {
        let repo = "x/y";
        let plat = Some("https://updates.example.test/v1/updates");
        let urls = |id: Option<&str>, due: bool, base: Option<&str>, platform: Option<&str>| {
            endpoints(Channel::Stable, repo, base, platform, id, due)
        };
        // on, due: platform first with the header, GitHub second without
        let on = urls(Some("id-1"), true, None, plat);
        assert_eq!(on.len(), 2);
        assert!(on[0].platform && on[0].install_id.as_deref() == Some("id-1"));
        assert_eq!(
            on[0].url,
            "https://updates.example.test/v1/updates/stable.json?target={{target}}&arch={{arch}}&version={{current_version}}"
        );
        assert!(!on[1].platform && on[1].install_id.is_none() && on[1].url.contains("github.com"), "fallback has no header");
        // off (no ID to send): GitHub only, nothing for the platform
        let off = urls(None, true, None, plat);
        assert_eq!(off.len(), 1);
        assert!(off[0].install_id.is_none() && !off[0].platform);
        // not due yet: GitHub only
        assert_eq!(urls(Some("id-1"), false, None, plat).len(), 1);
        // beta keeps its own manifest and slug
        let beta = endpoints(Channel::Beta, repo, None, plat, Some("id-1"), true);
        assert!(beta[0].url.contains("/beta.json?") && beta[1].url.ends_with("/updater-beta/beta.json"));
        // platform is only contacted when explicitly configured
        assert_eq!(platform_base(None, Some("http://127.0.0.1:9")), None);
        assert_eq!(platform_base(Some("http://127.0.0.1:8/"), Some("http://127.0.0.1:9")).as_deref(), Some("http://127.0.0.1:8"));
        assert_eq!(platform_base(None, None), None);
        assert_eq!(platform_base(Some("  "), None), None);
    }

    #[test]
    fn the_platform_is_asked_at_most_once_a_day() {
        assert!(platform_due(None, 1_000));
        assert!(!platform_due(Some(1_000), 1_000 + PLATFORM_EVERY_S - 1));
        assert!(platform_due(Some(1_000), 1_000 + PLATFORM_EVERY_S));
        assert!(platform_due(Some(5_000), 1_000), "a clock that went backwards asks again");
    }

    #[test]
    fn sha256_matches_nist_vectors() {
        assert_eq!(
            sha256_reader(std::io::Cursor::new(b"")).unwrap(),
            "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
        );
        assert_eq!(
            sha256_reader(std::io::Cursor::new(b"abc")).unwrap(),
            "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
        );
        assert_eq!(
            sha256_reader(std::io::Cursor::new(b"abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmnomnopnopq")).unwrap(),
            "248d6a61d20638b8e5c026930c3e6039a33ce45964ff2167f6ecedd419db06c1"
        );
    }

    #[test]
    fn resolve_pending_installer_verifies_filename_confinement_size_and_sha256() {
        let dir = tempfile::tempdir().unwrap();
        let updates = dir.path().join("github-updates");
        std::fs::create_dir_all(&updates).unwrap();
        let payload = b"installer-bytes";
        let installer = updates.join("IBK-openBIM_1.4.0.exe");
        std::fs::write(&installer, payload).unwrap();
        let digest = sha256_reader(std::io::Cursor::new(payload)).unwrap();

        std::fs::write(
            updates.join("pending.json"),
            serde_json::json!({
                "version": "1.4.0",
                "filename": "IBK-openBIM_1.4.0.exe",
                "sha256": digest,
                "size": payload.len(),
            })
            .to_string(),
        )
        .unwrap();
        let (pending, path) = resolve_pending_installer(dir.path()).expect("valid pending update");
        assert_eq!(pending.version, "1.4.0");
        assert_eq!(path, installer.canonicalize().unwrap());

        // Traversal rejected
        for bad in ["../evil.exe", "sub/file.exe", "a\\b.exe", "", ".."] {
            std::fs::write(
                updates.join("pending.json"),
                serde_json::json!({ "version": "1.4.0", "filename": bad, "sha256": "" }).to_string(),
            )
            .unwrap();
            assert!(resolve_pending_installer(dir.path()).is_err(), "expected rejection for {bad:?}");
        }

        // SHA-256 mismatch rejected
        std::fs::write(
            updates.join("pending.json"),
            serde_json::json!({ "version": "1.4.0", "filename": "IBK-openBIM_1.4.0.exe", "sha256": "0000" }).to_string(),
        )
        .unwrap();
        assert!(resolve_pending_installer(dir.path()).is_err());

        // Size mismatch rejected
        std::fs::write(
            updates.join("pending.json"),
            serde_json::json!({ "version": "1.4.0", "filename": "IBK-openBIM_1.4.0.exe", "size": 999 }).to_string(),
        )
        .unwrap();
        assert!(resolve_pending_installer(dir.path()).is_err());
    }

    #[test]
    fn patch_manifest_urls_and_state_events_are_safe() {
        assert_eq!(
            patch_manifest_url(Channel::Stable, "dixonlesley-coder/IBK-openBIM", None),
            "https://github.com/dixonlesley-coder/IBK-openBIM/releases/latest/download/patch-manifest.json"
        );
        assert_eq!(
            patch_manifest_sig_url(Channel::Beta, "dixonlesley-coder/IBK-openBIM", None),
            "https://github.com/dixonlesley-coder/IBK-openBIM/releases/download/updater-beta/patch-manifest.json.sig"
        );
        assert_eq!(
            patch_manifest_url(Channel::Stable, "x/y", Some("http://127.0.0.1:8888/")),
            "http://127.0.0.1:8888/patch-manifest.json"
        );
        let status = crate::patch_updater::PatchStatus::ready(
            "1.6.0",
            "1.7.0",
            "delta",
            vec!["app_code".to_string()],
            123_456,
            "</script><img onerror=alert(1)>",
            None,
        );
        let js = state_event_js(&status);
        assert!(js.contains("otp:desktop-update-state"));
        assert!(js.contains("__OTP_DESKTOP_UPDATE_STATE"));
        assert!(!js.contains("</script>"), "HTML angle brackets must be escaped: {js}");
        let ready_js = banner_js_with_details("1.7.0", "delta", 123_456, &["app_code".to_string()]);
        assert!(ready_js.contains("patch_mode: 'delta'") && ready_js.contains("total_bytes: 123456"));
    }
}
