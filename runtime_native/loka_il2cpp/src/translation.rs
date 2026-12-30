use crate::{http, log};
use regex::{Captures, Regex};
use serde::Deserialize;
use std::collections::{BTreeMap, HashMap, HashSet, VecDeque};
use std::fs::{self, OpenOptions};
use std::io::Write;
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Mutex, OnceLock};
use std::time::{Duration, Instant, SystemTime};

#[derive(Debug, Deserialize)]
struct RuntimeConfig {
    #[serde(rename = "sourceLanguage")]
    source_language: Option<String>,
    #[serde(rename = "targetLanguage")]
    target_language: Option<String>,
    #[serde(rename = "onlineFallback")]
    online_fallback: Option<bool>,
    #[serde(rename = "bridgeUrl")]
    bridge_url: Option<String>,
    #[serde(rename = "dumpAssetBundles")]
    dump_asset_bundles: Option<bool>,
}

struct Template {
    target: String,
    pattern: Regex,
}

struct State {
    source_lang: String,
    target_lang: String,
    online_fallback: bool,
    bridge_url: String,
    dump_asset_bundles: bool,
    map_path: PathBuf,
    last_mtime: Option<SystemTime>,
    next_reload_check: Instant,
    map: BTreeMap<String, String>,
    plain_map: BTreeMap<String, String>,
    templates: Vec<Template>,
    missing: HashSet<String>,
    queued: HashSet<String>,
    online_queue: VecDeque<String>,
    online_started: bool,
    ratios: HashMap<usize, (usize, usize)>,
    last_translated: HashMap<usize, (String, String)>,
    last_seen: HashMap<usize, (String, Instant)>,
    pending_typewriter: HashMap<usize, (String, Instant)>,
}

static STATE: OnceLock<Mutex<State>> = OnceLock::new();
static RESOLVED_QUEUE: OnceLock<Mutex<VecDeque<(String, String)>>> = OnceLock::new();
static HAS_RESOLVED_UPDATES: AtomicBool = AtomicBool::new(false);
static PLACEHOLDER_RE: OnceLock<Regex> = OnceLock::new();
static VERTICAL_TAG_RE: OnceLock<Regex> = OnceLock::new();

#[derive(Debug, PartialEq, Eq)]
pub enum TranslateResult {
    Translated(String),
    Pending {
        replace_with: Option<String>,
        folded: String,
        raw: String,
    },
    Passthrough,
}

fn resolved_queue() -> &'static Mutex<VecDeque<(String, String)>> {
    RESOLVED_QUEUE.get_or_init(|| Mutex::new(VecDeque::new()))
}

fn push_resolved_update(folded_src: String, dst: String) {
    if folded_src.is_empty() || dst.is_empty() {
        return;
    }
    if let Ok(mut q) = resolved_queue().lock() {
        if q.len() >= 128 {
            q.pop_front();
        }
        q.push_back((folded_src, dst));
        HAS_RESOLVED_UPDATES.store(true, Ordering::Release);
    }
}

pub fn has_resolved_updates() -> bool {
    HAS_RESOLVED_UPDATES.load(Ordering::Acquire)
}

pub fn take_resolved_updates() -> Vec<(String, String)> {
    HAS_RESOLVED_UPDATES.store(false, Ordering::Release);
    let Ok(mut q) = resolved_queue().lock() else {
        return Vec::new();
    };
    q.drain(..).collect()
}

pub fn online_live_refresh_enabled() -> bool {
    state_lock()
        .lock()
        .map(|st| st.online_fallback || !st.bridge_url.is_empty())
        .unwrap_or(false)
}

pub fn fold_for_lookup(s: &str) -> String {
    let norm = normalize(s);
    let stripped = strip_vertical_tags(&norm);
    let mut out = String::with_capacity(stripped.len());
    for ch in stripped.chars() {
        match ch {
            '\u{FF01}'..='\u{FF5E}' => {
                if let Some(ascii) = char::from_u32((ch as u32) - 0xFEE0) {
                    out.push(ascii);
                }
            }
            '\u{3000}' => out.push(' '),
            _ => out.push(ch),
        }
    }
    out
}

fn placeholder_re() -> &'static Regex {
    PLACEHOLDER_RE.get_or_init(|| Regex::new(r"\{(\d+)(?::[^}]*)?\}").unwrap())
}

fn vertical_tag_re() -> &'static Regex {
    VERTICAL_TAG_RE.get_or_init(|| Regex::new(r"(?i)</?(?:rotate|voffset)(?:=[^>]*)?>").unwrap())
}

fn has_vertical_tags(s: &str) -> bool {
    let bytes = s.as_bytes();
    if !bytes.contains(&b'<') {
        return false;
    }
    let lower = s.to_ascii_lowercase();
    lower.contains("<rotate=")
        || lower.contains("</rotate>")
        || lower.contains("<voffset=")
        || lower.contains("</voffset>")
}

fn strip_vertical_tags(s: &str) -> String {
    if !has_vertical_tags(s) {
        return s.to_string();
    }
    vertical_tag_re().replace_all(s, "").into_owned()
}

fn is_vertical_typewriter_junk(s: &str) -> bool {
    if !has_vertical_tags(s) {
        return false;
    }
    let lower = s.to_ascii_lowercase();
    if lower.matches("<rotate=").count() >= 2 {
        return true;
    }
    strip_vertical_tags(s).trim().chars().count() <= 1
}

fn is_strict_prefix_of_known(map: &BTreeMap<String, String>, prefix: &str) -> bool {
    if prefix.is_empty() {
        return false;
    }
    for (k, _) in map.range(prefix.to_string()..) {
        if k == prefix {
            continue;
        }
        return k.starts_with(prefix);
    }
    false
}

fn state_lock() -> &'static Mutex<State> {
    STATE.get_or_init(|| {
        Mutex::new(State {
            source_lang: "ja".to_string(),
            target_lang: "en".to_string(),
            online_fallback: true,
            bridge_url: String::new(),
            dump_asset_bundles: false,
            map_path: PathBuf::new(),
            last_mtime: None,
            next_reload_check: Instant::now(),
            map: BTreeMap::new(),
            plain_map: BTreeMap::new(),
            templates: Vec::new(),
            missing: HashSet::new(),
            queued: HashSet::new(),
            online_queue: VecDeque::new(),
            online_started: false,
            ratios: HashMap::new(),
            last_translated: HashMap::new(),
            last_seen: HashMap::new(),
            pending_typewriter: HashMap::new(),
        })
    })
}

pub fn init() {
    let mut cfg_sl = "ja".to_string();
    let mut cfg_tl = "en".to_string();
    let mut cfg_online = true;
    let mut cfg_bridge = String::new();
    let mut cfg_dump_bundles = false;

    if let Ok(raw) = fs::read_to_string(log::config_path()) {
        let clean = raw.trim_start_matches('\u{feff}');
        match serde_json::from_str::<RuntimeConfig>(clean) {
            Ok(cfg) => {
                if let Some(sl) = cfg.source_language {
                    if !sl.trim().is_empty() {
                        cfg_sl = sl.trim().to_string();
                    }
                }
                if let Some(tl) = cfg.target_language {
                    if !tl.trim().is_empty() {
                        cfg_tl = tl.trim().to_string();
                    }
                }
                if let Some(of) = cfg.online_fallback {
                    cfg_online = of;
                }
                if let Some(bu) = cfg.bridge_url {
                    cfg_bridge = bu.trim().to_string();
                }
                if let Some(db) = cfg.dump_asset_bundles {
                    cfg_dump_bundles = db;
                }
            }
            Err(e) => log::write_line(&format!("config parse error: {e}")),
        }
    }

    let map_path = log::translator_dir().join(format!("translations_{cfg_tl}.json"));
    log::write_line(&format!(
        "loading {} sl={} tl={} online={} dump_bundles={} bridge={}",
        map_path.display(),
        cfg_sl,
        cfg_tl,
        cfg_online,
        cfg_dump_bundles,
        if cfg_bridge.is_empty() { "<none>" } else { &cfg_bridge }
    ));

    if let Ok(mut st) = state_lock().lock() {
        st.source_lang = cfg_sl;
        st.target_lang = cfg_tl;
        st.online_fallback = cfg_online;
        st.bridge_url = cfg_bridge;
        st.dump_asset_bundles = cfg_dump_bundles;
        st.map_path = map_path;
        load_map_locked(&mut st);
    }
}

pub fn dump_asset_bundles_enabled() -> bool {
    state_lock()
        .lock()
        .map(|st| st.dump_asset_bundles)
        .unwrap_or(false)
}

fn build_template(source: &str, target: &str) -> Option<Template> {
    let re = placeholder_re();
    let mut pattern_str = String::from("(?s)^");
    let mut last = 0;
    let mut found = false;
    for m in re.find_iter(source) {
        found = true;
        pattern_str.push_str(&regex::escape(&source[last..m.start()]));
        pattern_str.push_str("(.*?)");
        last = m.end();
    }
    if !found {
        return None;
    }
    pattern_str.push_str(&regex::escape(&source[last..]));
    pattern_str.push('$');
    let pattern = Regex::new(&pattern_str).ok()?;
    Some(Template {
        target: target.to_string(),
        pattern,
    })
}

fn insert_map_entry_locked(st: &mut State, k: String, v: String) {
    if k.is_empty() || is_vertical_typewriter_junk(&k) {
        return;
    }
    let folded_k = fold_for_lookup(&k);
    let plain_v = if has_vertical_tags(&k) {
        strip_vertical_tags(&v)
    } else {
        v.clone()
    };
    if k.contains('{') {
        if let Some(tpl) = build_template(&k, &v) {
            st.templates.push(tpl);
        }
        if folded_k != k && folded_k.contains('{') {
            if let Some(tpl) = build_template(&folded_k, &plain_v) {
                st.templates.push(tpl);
            }
        }
    }
    if has_vertical_tags(&k) {
        if !folded_k.is_empty() && !plain_v.is_empty() {
            st.plain_map.entry(folded_k).or_insert(plain_v);
        }
    } else if !folded_k.is_empty() && !v.is_empty() {
        st.plain_map.insert(folded_k, v.clone());
    }
    st.map.insert(k, v);
}

fn load_map_locked(st: &mut State) {
    st.map.clear();
    st.plain_map.clear();
    st.templates.clear();
    if st.map_path.is_file() {
        if let Ok(raw) = fs::read_to_string(&st.map_path) {
            let clean = raw.trim_start_matches('\u{feff}');
            if let Ok(parsed) = serde_json::from_str::<BTreeMap<String, String>>(clean) {
                for (k, v) in parsed {
                    insert_map_entry_locked(st, k, v);
                }
            }
        }
        st.last_mtime = fs::metadata(&st.map_path).and_then(|m| m.modified()).ok();
    }
    log::write_line(&format!(
        "loaded {} strings, {} templates",
        st.map.len(),
        st.templates.len()
    ));
}

pub fn maybe_hot_reload() {
    let Ok(mut st) = state_lock().lock() else { return };
    let now = Instant::now();
    if now < st.next_reload_check {
        return;
    }
    st.next_reload_check = now + Duration::from_secs(2);
    if !st.map_path.is_file() {
        return;
    }
    let mtime = fs::metadata(&st.map_path).and_then(|m| m.modified()).ok();
    if mtime.is_some() && mtime != st.last_mtime {
        log::write_line("hot-reloading updated dictionary");
        load_map_locked(&mut st);
    }
}

pub fn has_translatable(s: &str, source_lang: &str) -> bool {
    let sl = source_lang.to_ascii_lowercase();
    if sl.starts_with("ja") {
        return s.chars().any(|c| {
            let cp = c as u32;
            (0x3040..=0x30FF).contains(&cp)
                || (0x4E00..=0x9FFF).contains(&cp)
                || (0xFF66..=0xFF9F).contains(&cp)
        });
    }
    if sl.starts_with("zh") {
        return s.chars().any(|c| {
            let cp = c as u32;
            (0x3400..=0x4DBF).contains(&cp)
                || (0x4E00..=0x9FFF).contains(&cp)
                || (0xF900..=0xFAFF).contains(&cp)
        });
    }
    if sl.starts_with("ko") {
        return s.chars().any(|c| {
            let cp = c as u32;
            (0xAC00..=0xD7AF).contains(&cp)
                || (0x1100..=0x11FF).contains(&cp)
                || (0x3130..=0x318F).contains(&cp)
        });
    }
    s.chars().any(|c| c.is_alphabetic())
}

fn normalize(s: &str) -> String {
    s.replace("\r\n", "\n").replace('\u{00A0}', " ")
}

fn lookup_in_map(map: &BTreeMap<String, String>, templates: &[Template], key: &str) -> Option<String> {
    if let Some(v) = map.get(key) {
        if !v.is_empty() {
            return Some(v.clone());
        }
    }
    let trimmed = key.trim_end();
    if trimmed.len() > 1 && trimmed.len() != key.len() {
        if let Some(v) = map.get(trimmed) {
            if !v.is_empty() {
                return Some(v.clone());
            }
        }
    }
    if let Some(last_ch) = trimmed.chars().last() {
        if trimmed.chars().count() > 1 && last_ch.is_ascii_alphabetic() {
            let cut = &trimmed[..trimmed.len() - 1];
            if let Some(v) = map.get(cut) {
                if !v.is_empty() {
                    return Some(v.clone());
                }
            }
        }
    }
    for tpl in templates {
        if let Some(caps) = tpl.pattern.captures(key) {
            let replaced = placeholder_re().replace_all(&tpl.target, |mm: &Captures| {
                if let Ok(idx) = mm[1].parse::<usize>() {
                    if let Some(val) = caps.get(idx + 1).or_else(|| caps.get(idx)) {
                        return val.as_str().to_string();
                    }
                }
                mm[0].to_string()
            });
            return Some(replaced.into_owned());
        }
    }
    None
}

fn lookup_multiline(
    map: &BTreeMap<String, String>,
    templates: &[Template],
    key: &str,
) -> Option<(String, Vec<String>)> {
    if !key.contains('\n') {
        return None;
    }
    let mut out = String::with_capacity(key.len());
    let mut changed = false;
    let mut missed = Vec::new();
    for (idx, line) in key.split('\n').enumerate() {
        if idx > 0 {
            out.push('\n');
        }
        if line.is_empty() {
            continue;
        }
        if let Some(t) = lookup_in_map(map, templates, line) {
            out.push_str(&t);
            changed = true;
        } else {
            out.push_str(line);
            missed.push(line.to_string());
        }
    }
    if changed {
        Some((out, missed))
    } else {
        None
    }
}

fn remember_missing_locked(st: &mut State, source: &str) {
    if source.is_empty() || is_vertical_typewriter_junk(source) {
        return;
    }
    if st.missing.insert(source.to_string()) {
        let escaped = source.replace('\n', "\\n");
        if let Ok(mut f) = OpenOptions::new()
            .create(true)
            .append(true)
            .open(log::missing_path())
        {
            let _ = writeln!(f, "{escaped}");
        }
        log::write_line(&format!("missing: {escaped}"));
    }
    if (st.online_fallback || !st.bridge_url.is_empty())
        && has_translatable(source, &st.source_lang)
        && st.queued.insert(source.to_string())
    {
        st.online_queue.push_back(source.to_string());
    }
}

fn flush_settled_typewriters_locked(st: &mut State, now: Instant) {
    const TYPEWRITER_IDLE_MS: u64 = 220;
    let settled_keys: Vec<usize> = st
        .pending_typewriter
        .iter()
        .filter_map(|(&inst, (_, ts))| {
            if now.duration_since(*ts) >= Duration::from_millis(TYPEWRITER_IDLE_MS) {
                Some(inst)
            } else {
                None
            }
        })
        .collect();
    for inst in settled_keys {
        if let Some((plain, _)) = st.pending_typewriter.remove(&inst) {
            let folded = fold_for_lookup(&plain);
            if lookup_in_map(&st.plain_map, &st.templates, &folded).is_none()
                && has_translatable(&plain, &st.source_lang)
            {
                remember_missing_locked(st, &plain);
            }
        }
    }
}

fn translate_locked(
    st: &mut State,
    instance: usize,
    source: &str,
    now: Instant,
) -> TranslateResult {
    if source.is_empty() {
        if instance != 0 {
            st.last_translated.remove(&instance);
            st.last_seen.remove(&instance);
            st.pending_typewriter.remove(&instance);
        }
        return TranslateResult::Passthrough;
    }

    let mut raw = normalize(source);
    let mut reconstructed = false;
    if instance != 0 {
        if let Some((orig_raw, written_dst)) = st.last_translated.get(&instance).cloned() {
            if raw == written_dst {
                return TranslateResult::Passthrough;
            }
            if !written_dst.is_empty()
                && raw.len() > written_dst.len()
                && raw.starts_with(&written_dst)
            {
                let suffix = &raw[written_dst.len()..];
                raw = format!("{orig_raw}{suffix}");
                reconstructed = true;
            } else {
                st.last_translated.remove(&instance);
            }
        }
    }

    let vertical = has_vertical_tags(&raw);
    let plain = if vertical {
        strip_vertical_tags(&raw)
    } else {
        raw.clone()
    };

    if !has_translatable(&plain, &st.source_lang) {
        if instance != 0 {
            st.last_seen.remove(&instance);
            st.pending_typewriter.remove(&instance);
        }
        return TranslateResult::Passthrough;
    }

    let folded = fold_for_lookup(&plain);

    let mut growing_typewriter = false;
    if instance != 0 {
        if let Some((prev_folded, prev_ts)) = st.last_seen.get(&instance) {
            if now.duration_since(*prev_ts) <= Duration::from_millis(500)
                && folded.len() > prev_folded.len()
                && folded.starts_with(prev_folded.as_str())
            {
                growing_typewriter = true;
            }
        }
        if st.last_seen.len() > 4096 {
            st.last_seen.clear();
        }
        st.last_seen.insert(instance, (folded.clone(), now));
    }

    let has_longer_known = is_strict_prefix_of_known(&st.plain_map, &folded);
    let defer_short_prefix =
        (vertical || growing_typewriter) && has_longer_known && folded.chars().count() <= 2;

    if !defer_short_prefix {
        let mut hit: Option<String> = None;
        let mut partial_missed: Vec<String> = Vec::new();

        if !vertical {
            hit = lookup_in_map(&st.map, &st.templates, &raw);
            if hit.is_none() {
                hit = lookup_in_map(&st.plain_map, &st.templates, &folded);
            }
            if hit.is_none() {
                if let Some((joined, missed)) = lookup_multiline(&st.map, &st.templates, &raw) {
                    hit = Some(joined);
                    partial_missed = missed;
                } else if let Some((joined, missed)) =
                    lookup_multiline(&st.plain_map, &st.templates, &folded)
                {
                    hit = Some(joined);
                    partial_missed = missed;
                }
            }
        } else {
            if !is_vertical_typewriter_junk(&raw) {
                hit = lookup_in_map(&st.map, &st.templates, &raw);
            }
            if hit.is_none() {
                hit = lookup_in_map(&st.plain_map, &st.templates, &folded);
            }
            if hit.is_none() {
                if let Some((joined, missed)) =
                    lookup_multiline(&st.plain_map, &st.templates, &folded)
                {
                    hit = Some(joined);
                    partial_missed = missed;
                }
            }
        }

        if let Some(dst) = hit {
            if instance != 0 {
                st.pending_typewriter.remove(&instance);
                if st.last_translated.len() > 4096 {
                    st.last_translated.clear();
                }
                st.last_translated.insert(instance, (raw, dst.clone()));
            }
            if !vertical && !growing_typewriter {
                for line in partial_missed {
                    if has_translatable(&line, &st.source_lang) {
                        remember_missing_locked(st, &line);
                    }
                }
            }
            return TranslateResult::Translated(dst);
        }
    }

    let can_live = st.online_fallback || !st.bridge_url.is_empty();

    if vertical || growing_typewriter || has_longer_known {
        if instance != 0 && !(has_longer_known && folded.chars().count() <= 2) {
            if st.pending_typewriter.len() > 1024 {
                st.pending_typewriter.clear();
            }
            st.pending_typewriter.insert(instance, (plain, now));
        }
        let replace_with = if reconstructed {
            st.last_translated.remove(&instance);
            Some(raw.clone())
        } else {
            None
        };
        if can_live && !(has_longer_known && folded.chars().count() <= 2) {
            return TranslateResult::Pending {
                replace_with,
                folded,
                raw,
            };
        }
        if let Some(s) = replace_with {
            return TranslateResult::Translated(s);
        }
        return TranslateResult::Passthrough;
    }

    remember_missing_locked(st, &raw);
    if can_live {
        return TranslateResult::Pending {
            replace_with: None,
            folded,
            raw,
        };
    }
    TranslateResult::Passthrough
}

pub fn translate_for_instance(instance: usize, source: &str) -> TranslateResult {
    let Ok(mut st) = state_lock().lock() else {
        return TranslateResult::Passthrough;
    };
    let now = Instant::now();
    flush_settled_typewriters_locked(&mut st, now);
    translate_locked(&mut st, instance, source, now)
}

pub fn record_live_applied(instance: usize, raw_source: &str, dst: &str) {
    if instance == 0 {
        return;
    }
    if let Ok(mut st) = state_lock().lock() {
        st.pending_typewriter.remove(&instance);
        if st.last_translated.len() > 4096 {
            st.last_translated.clear();
        }
        st.last_translated
            .insert(instance, (normalize(raw_source), dst.to_string()));
        let src_len = strip_vertical_tags(raw_source).chars().count();
        let dst_len = dst.chars().count();
        if src_len > 0 && dst_len > 0 {
            if st.ratios.len() > 4096 {
                st.ratios.clear();
            }
            st.ratios.insert(instance, (src_len, dst_len));
        }
    }
}

pub fn record_ratio(instance: usize, source_len: usize, target_len: usize) {
    if instance == 0 || source_len == 0 || target_len == 0 {
        return;
    }
    if let Ok(mut st) = state_lock().lock() {
        if st.ratios.len() > 4096 {
            st.ratios.clear();
        }
        st.ratios.insert(instance, (source_len, target_len));
    }
}

pub fn scale_visible(instance: usize, value: i32) -> i32 {
    if instance == 0 || value <= 0 {
        return value;
    }
    let Ok(st) = state_lock().lock() else { return value };
    let Some(&(src_len, dst_len)) = st.ratios.get(&instance) else {
        return value;
    };
    if src_len == 0 {
        return value;
    }
    if value >= i32::MAX / 2 {
        return dst_len.min(i32::MAX as usize) as i32;
    }
    let scaled = ((value as i64) * (dst_len as i64) + (src_len as i64) / 2) / (src_len as i64);
    scaled.min(dst_len as i64).min(i32::MAX as i64) as i32
}

fn save_map_snapshot(path: &PathBuf, json: &str) -> Option<SystemTime> {
    let tmp = path.with_extension("json.tmp");
    fs::write(&tmp, json).ok()?;
    let _ = fs::remove_file(path);
    fs::rename(&tmp, path).ok()?;
    fs::metadata(path).and_then(|m| m.modified()).ok()
}

pub fn start_online_worker() {
    let should_start = if let Ok(mut st) = state_lock().lock() {
        if st.online_started {
            false
        } else {
            st.online_started = true;
            true
        }
    } else {
        false
    };
    if !should_start {
        return;
    }

    let _ = std::thread::Builder::new()
        .name("loka-il2cpp-online".to_string())
        .spawn(|| {
            log::write_line("online/bridge worker started");
            loop {
                let task = {
                    let Ok(mut st) = state_lock().lock() else {
                        std::thread::sleep(Duration::from_millis(200));
                        continue;
                    };
                    flush_settled_typewriters_locked(&mut st, Instant::now());
                    st.online_queue.pop_front().map(|src| {
                        (
                            src,
                            st.source_lang.clone(),
                            st.target_lang.clone(),
                            st.online_fallback,
                            st.bridge_url.clone(),
                        )
                    })
                };
                let Some((src, sl, tl, online, bridge)) = task else {
                    std::thread::sleep(Duration::from_millis(60));
                    continue;
                };

                let mut translated = None;
                if !bridge.is_empty() {
                    translated = http::try_bridge_translate(&bridge, &src, &sl, &tl, online);
                }
                if translated.is_none() && online {
                    translated = http::google_translate(&src, &sl, &tl);
                }

                if let Some(dst) = translated {
                    let folded_src = fold_for_lookup(&src);
                    let snapshot = if let Ok(mut st) = state_lock().lock() {
                        let norm = normalize(&src);
                        insert_map_entry_locked(&mut st, norm, dst.clone());
                        serde_json::to_string_pretty(&st.map)
                            .ok()
                            .map(|json| (st.map_path.clone(), json))
                    } else {
                        None
                    };
                    push_resolved_update(folded_src, dst.clone());
                    if let Some((path, json)) = snapshot {
                        if let Some(mtime) = save_map_snapshot(&path, &json) {
                            if let Ok(mut st) = state_lock().lock() {
                                st.last_mtime = Some(mtime);
                            }
                        }
                    }
                    log::write_line(&format!(
                        "resolved: {} => {}",
                        src.replace('\n', "\\n"),
                        dst.replace('\n', "\\n")
                    ));
                }

                std::thread::sleep(Duration::from_millis(50));
            }
        });
}

#[cfg(test)]
mod tests {
    use super::*;

    fn make_state(entries: &[(&str, &str)]) -> State {
        let mut st = State {
            source_lang: "ja".to_string(),
            target_lang: "en".to_string(),
            online_fallback: false,
            bridge_url: String::new(),
            dump_asset_bundles: false,
            map_path: PathBuf::new(),
            last_mtime: None,
            next_reload_check: Instant::now(),
            map: BTreeMap::new(),
            plain_map: BTreeMap::new(),
            templates: Vec::new(),
            missing: HashSet::new(),
            queued: HashSet::new(),
            online_queue: VecDeque::new(),
            online_started: false,
            ratios: HashMap::new(),
            last_translated: HashMap::new(),
            last_seen: HashMap::new(),
            pending_typewriter: HashMap::new(),
        };
        for &(k, v) in entries {
            insert_map_entry_locked(&mut st, k.to_string(), v.to_string());
        }
        st
    }

    #[test]
    fn strip_vertical_tags_cleans_rotate_and_voffset() {
        let raw = "…<rotate=90>池</rotate><rotate=90>袋</rotate><rotate=90><voffset=0.5em>、</voffset></rotate><rotate=90>フ</rotate>";
        assert_eq!(strip_vertical_tags(raw), "…池袋、フ");
        assert!(is_vertical_typewriter_junk(raw));
        assert!(!is_vertical_typewriter_junk("<rotate=90>それ以上近寄らないでください。</rotate>"));
    }

    #[test]
    fn vertical_typewriter_matches_clean_bundle_without_corrupting_frames() {
        let mut st = make_state(&[
            ("気持ちが悪いですね…", "You're disgusting..."),
            ("<rotate=90>気</rotate>", "<rotate=90>Ki</rotate>"),
        ]);
        let inst = 0x1234usize;
        let base = Instant::now();
        let chars = ["気", "持", "ち", "が", "悪", "い", "で", "す", "ね"];
        let mut acc = String::new();
        for (i, ch) in chars.iter().enumerate() {
            acc.push_str(&format!("<rotate=90>{ch}</rotate>"));
            let out = translate_locked(&mut st, inst, &acc, base + Duration::from_millis((i as u64) * 33));
            assert_eq!(out, TranslateResult::Passthrough, "partial frame {i} must not translate");
        }
        acc.push('…');
        let final_out = translate_locked(&mut st, inst, &acc, base + Duration::from_millis(330));
        assert_eq!(final_out, TranslateResult::Translated("You're disgusting...".to_string()));
        assert!(st.missing.is_empty());
        assert!(st.pending_typewriter.is_empty());
    }

    #[test]
    fn fullwidth_alphanumeric_in_vertical_dialogue_matches_halfwidth_bundle() {
        let mut st = make_state(&[
            ("本日は40分お試しのフェラ抜きコースです。", "Today is the 40-minute trial course."),
            (
                "言っておきますが、私は喉奥NGです\nサイズによっては入りきらないので",
                "Just so you know, deep throat is off-limits.\nDepending on size, it won't fit.",
            ),
            ("…それもオプションです\nあと顔はNG", "...That's also an option.\nAlso, no face."),
            (
                "「次は標準の60分コースでルナを屈服させてくださいね」",
                "\"Next time, submit Luna in the standard 60-minute course.\"",
            ),
        ]);
        let base = Instant::now();
        assert_eq!(
            translate_locked(&mut st, 1, "本日は４０分お試しのフェラ抜きコースです。", base),
            TranslateResult::Translated("Today is the 40-minute trial course.".to_string())
        );
        assert_eq!(
            translate_locked(
                &mut st,
                2,
                "<rotate=90>言っておきますが、私は喉奥ＮＧです\nサイズによっては入りきらないので</rotate>",
                base
            ),
            TranslateResult::Translated(
                "Just so you know, deep throat is off-limits.\nDepending on size, it won't fit.".to_string()
            )
        );
        assert_eq!(
            translate_locked(&mut st, 3, "…それもオプションです\nあと顔はＮＧ", base),
            TranslateResult::Translated("...That's also an option.\nAlso, no face.".to_string())
        );
        assert_eq!(
            translate_locked(&mut st, 4, "「次は標準の６０分コースでルナを屈服させてくださいね」", base),
            TranslateResult::Translated(
                "\"Next time, submit Luna in the standard 60-minute course.\"".to_string()
            )
        );
    }

    #[test]
    fn midstream_translation_reconstructs_appended_characters() {
        let mut st = make_state(&[
            ("…池袋セクサロイド女学園", "...Ikebukuro Academy"),
            ("…池袋セクサロイド女学園所属", "...From Ikebukuro Academy"),
        ]);
        let inst = 0x5678usize;
        let base = Instant::now();
        let prefix = "…<rotate=90>池</rotate><rotate=90>袋</rotate><rotate=90>セ</rotate><rotate=90>ク</rotate><rotate=90>サ</rotate><rotate=90>ロ</rotate><rotate=90>イ</rotate><rotate=90>ド</rotate><rotate=90>女</rotate><rotate=90>学</rotate><rotate=90>園</rotate>";
        let mid = translate_locked(&mut st, inst, prefix, base);
        assert_eq!(mid, TranslateResult::Translated("...Ikebukuro Academy".to_string()));

        // Next frame: game reads tmp.text ("...Ikebukuro Academy") and appends "<rotate=90>所</rotate>"
        let next1 = "...Ikebukuro Academy<rotate=90>所</rotate>";
        let recovered = translate_locked(&mut st, inst, next1, base + Duration::from_millis(33));
        assert_eq!(
            recovered,
            TranslateResult::Translated(format!("{prefix}<rotate=90>所</rotate>"))
        );

        // Final frame: appends "<rotate=90>属</rotate>" onto recovered pure JP
        let next2 = format!("{prefix}<rotate=90>所</rotate><rotate=90>属</rotate>");
        let done = translate_locked(&mut st, inst, &next2, base + Duration::from_millis(66));
        assert_eq!(done, TranslateResult::Translated("...From Ikebukuro Academy".to_string()));
    }

    #[test]
    fn unseen_typewriter_debounces_to_single_clean_line() {
        let mut st = make_state(&[]);
        st.online_fallback = true;
        let inst = 0x9999usize;
        let base = Instant::now();
        assert!(matches!(
            translate_locked(&mut st, inst, "<rotate=90>新</rotate>", base),
            TranslateResult::Pending { .. }
        ));
        assert!(matches!(
            translate_locked(
                &mut st,
                inst,
                "<rotate=90>新</rotate><rotate=90>し</rotate><rotate=90>い</rotate>",
                base + Duration::from_millis(33),
            ),
            TranslateResult::Pending { ref folded, .. } if folded == "新しい"
        ));
        assert!(st.missing.is_empty());
        flush_settled_typewriters_locked(&mut st, base + Duration::from_millis(300));
        assert_eq!(st.missing.len(), 1);
        assert!(st.missing.contains("新しい"));
    }
}
