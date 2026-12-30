use crate::il2cpp::Il2CppApi;
use crate::{log, translation};
use retour::GenericDetour;
use std::cell::Cell;
use std::collections::{HashMap, HashSet};
use std::ffi::{c_void, CStr};
use std::fs::{self, File};
use std::io::Write;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::{Mutex, OnceLock};
use std::time::{Duration, Instant};

type FnStr1 = unsafe extern "C" fn(*mut c_void, *mut c_void, *const c_void);
type FnStrBool = unsafe extern "C" fn(*mut c_void, *mut c_void, u8, *const c_void);
type FnMaxVis = unsafe extern "C" fn(*mut c_void, i32, *const c_void);
type FnAb1 = unsafe extern "C" fn(*mut c_void, *const c_void) -> *mut c_void;
type FnAb2 = unsafe extern "C" fn(*mut c_void, u32, *const c_void) -> *mut c_void;
type FnAb3 = unsafe extern "C" fn(*mut c_void, u32, u32, *const c_void) -> *mut c_void;

const MAX_DUMP_BUNDLE_BYTES: usize = 600 * 1024 * 1024;
const STREAM_CHUNK_BYTES: usize = 1024 * 1024;

struct LiveTarget {
    handle: u32,
    set_text_method: *const c_void,
    get_text_method: *const c_void,
    folded_source: String,
    raw_source: String,
    updated_at: Instant,
}

unsafe impl Send for LiveTarget {}

struct StreamMethods {
    byte_class: *mut c_void,
    get_can_read: *const c_void,
    get_can_seek: *const c_void,
    get_length: *const c_void,
    get_position: *const c_void,
    set_position: *const c_void,
    read: *const c_void,
}

unsafe impl Send for StreamMethods {}
unsafe impl Sync for StreamMethods {}

static API: OnceLock<Il2CppApi> = OnceLock::new();
static STREAM_METHODS: OnceLock<Option<StreamMethods>> = OnceLock::new();
static DUMPED_BUNDLES: OnceLock<Mutex<HashSet<String>>> = OnceLock::new();
static LIVE_TARGETS: OnceLock<Mutex<HashMap<usize, LiveTarget>>> = OnceLock::new();
static LIVE_ENABLED: AtomicBool = AtomicBool::new(false);
static UNITY_OBJ_OP_IMPLICIT: AtomicUsize = AtomicUsize::new(0);
static STR1_IS_UOBJ: [AtomicBool; 10] = [
    AtomicBool::new(false),
    AtomicBool::new(false),
    AtomicBool::new(false),
    AtomicBool::new(false),
    AtomicBool::new(false),
    AtomicBool::new(false),
    AtomicBool::new(false),
    AtomicBool::new(false),
    AtomicBool::new(false),
    AtomicBool::new(false),
];
static STRBOOL_IS_UOBJ: [AtomicBool; 4] = [
    AtomicBool::new(false),
    AtomicBool::new(false),
    AtomicBool::new(false),
    AtomicBool::new(false),
];

thread_local! {
    static IN_HOOK: Cell<bool> = const { Cell::new(false) };
    static IN_BUNDLE_HOOK: Cell<bool> = const { Cell::new(false) };
    static IN_LIVE_APPLY: Cell<bool> = const { Cell::new(false) };
}

/// Guard against retour 0.3's x64 bug relocating `cmp byte ptr [rip+disp32], imm8` (0x80 0x3d)
/// inside the 5-byte detour margin (where retour overwrites bytes[len-4..] and corrupts disp32+imm8).
unsafe fn has_unsafe_rip_imm8_prolog(addr: usize) -> bool {
    let bytes = std::slice::from_raw_parts(addr as *const u8, 6);
    for i in 0..5 {
        if bytes[i] == 0x80 && bytes[i + 1] == 0x3d {
            return true;
        }
    }
    false
}

fn live_targets() -> &'static Mutex<HashMap<usize, LiveTarget>> {
    LIVE_TARGETS.get_or_init(|| Mutex::new(HashMap::new()))
}

fn dumped_set() -> &'static Mutex<HashSet<String>> {
    DUMPED_BUNDLES.get_or_init(|| Mutex::new(HashSet::new()))
}

fn is_unity_bundle_magic(head: &[u8]) -> bool {
    head.starts_with(b"UnityFS\0")
        || head.starts_with(b"UnityWeb\0")
        || head.starts_with(b"UnityRaw\0")
}

fn bundle_filename(head: &[u8], total_len: u64) -> String {
    let mut h: u64 = 0xcbf29ce484222325;
    for b in total_len.to_le_bytes() {
        h ^= b as u64;
        h = h.wrapping_mul(0x100000001b3);
    }
    for &b in &head[..head.len().min(65536)] {
        h ^= b as u64;
        h = h.wrapping_mul(0x100000001b3);
    }
    format!("bundle_{total_len}_{h:016x}.bundle")
}

fn dump_bundle_memory(binary: *mut c_void) {
    if binary.is_null() {
        return;
    }
    let Some(api) = API.get() else { return };
    let Some(bytes) = (unsafe { api.byte_array_slice(binary, MAX_DUMP_BUNDLE_BYTES) }) else {
        return;
    };
    if bytes.len() < 32 || !is_unity_bundle_magic(bytes) {
        return;
    }
    let name = bundle_filename(bytes, bytes.len() as u64);
    if let Ok(set) = dumped_set().lock() {
        if set.contains(&name) {
            return;
        }
    }
    let out_dir = log::dumped_bundles_dir();
    let final_path = out_dir.join(&name);
    if final_path.is_file() {
        if let Ok(mut set) = dumped_set().lock() {
            set.insert(name);
        }
        return;
    }
    if fs::create_dir_all(&out_dir).is_err() {
        return;
    }
    let tmp_path = out_dir.join(format!("{name}.tmp"));
    if fs::write(&tmp_path, bytes).is_err() {
        let _ = fs::remove_file(&tmp_path);
        return;
    }
    let _ = fs::remove_file(&final_path);
    if fs::rename(&tmp_path, &final_path).is_ok() {
        if let Ok(mut set) = dumped_set().lock() {
            set.insert(name.clone());
        }
        log::write_line(&format!(
            "dumped AssetBundle (memory, {} bytes) -> {}",
            bytes.len(),
            name
        ));
    } else {
        let _ = fs::remove_file(&tmp_path);
    }
}

fn resolve_stream_methods(api: &Il2CppApi) -> Option<StreamMethods> {
    unsafe {
        let get_corlib = api.get_corlib?;
        let get_method = api.class_get_method_from_name?;
        let corlib = get_corlib();
        if corlib.is_null() {
            return None;
        }
        let byte_class = (api.class_from_name)(
            corlib,
            b"System\0".as_ptr().cast(),
            b"Byte\0".as_ptr().cast(),
        );
        let stream_class = (api.class_from_name)(
            corlib,
            b"System.IO\0".as_ptr().cast(),
            b"Stream\0".as_ptr().cast(),
        );
        if byte_class.is_null() || stream_class.is_null() {
            return None;
        }
        let get_can_read = get_method(stream_class, b"get_CanRead\0".as_ptr().cast(), 0);
        let get_can_seek = get_method(stream_class, b"get_CanSeek\0".as_ptr().cast(), 0);
        let get_length = get_method(stream_class, b"get_Length\0".as_ptr().cast(), 0);
        let get_position = get_method(stream_class, b"get_Position\0".as_ptr().cast(), 0);
        let set_position = get_method(stream_class, b"set_Position\0".as_ptr().cast(), 1);
        let read = get_method(stream_class, b"Read\0".as_ptr().cast(), 3);
        if get_can_read.is_null()
            || get_can_seek.is_null()
            || get_length.is_null()
            || get_position.is_null()
            || set_position.is_null()
            || read.is_null()
        {
            return None;
        }
        Some(StreamMethods {
            byte_class,
            get_can_read,
            get_can_seek,
            get_length,
            get_position,
            set_position,
            read,
        })
    }
}

fn dump_bundle_stream(stream: *mut c_void) {
    if stream.is_null() {
        return;
    }
    let Some(api) = API.get() else { return };
    let Some(array_new) = api.array_new else { return };
    let Some(sm) = STREAM_METHODS
        .get_or_init(|| resolve_stream_methods(api))
        .as_ref()
    else {
        return;
    };

    unsafe {
        let can_read = api
            .invoke_virtual(stream, sm.get_can_read, &mut [])
            .and_then(|r| api.unbox_bool(r))
            .unwrap_or(false);
        let can_seek = api
            .invoke_virtual(stream, sm.get_can_seek, &mut [])
            .and_then(|r| api.unbox_bool(r))
            .unwrap_or(false);
        if !can_read || !can_seek {
            return;
        }
        let Some(total_len) = api
            .invoke_virtual(stream, sm.get_length, &mut [])
            .and_then(|r| api.unbox_i64(r))
        else {
            return;
        };
        let Some(orig_pos) = api
            .invoke_virtual(stream, sm.get_position, &mut [])
            .and_then(|r| api.unbox_i64(r))
        else {
            return;
        };
        if total_len < 32
            || orig_pos < 0
            || orig_pos >= total_len
            || (total_len - orig_pos) as usize > MAX_DUMP_BUNDLE_BYTES
        {
            return;
        }
        let remaining = (total_len - orig_pos) as u64;
        if remaining < 32 {
            return;
        }

        let restore_pos = |pos: i64| {
            let mut p = pos;
            let mut args = [&mut p as *mut i64 as *mut c_void];
            let _ = api.invoke_virtual(stream, sm.set_position, &mut args);
        };

        let chunk_cap = (remaining as usize).min(STREAM_CHUNK_BYTES);
        let buf_arr = array_new(sm.byte_class, chunk_cap);
        if buf_arr.is_null() {
            return;
        }

        let read_once = |count: i32| -> Option<usize> {
            let mut off: i32 = 0;
            let mut cnt: i32 = count;
            let mut args = [
                buf_arr,
                &mut off as *mut i32 as *mut c_void,
                &mut cnt as *mut i32 as *mut c_void,
            ];
            let ret = api.invoke_virtual(stream, sm.read, &mut args)?;
            let n = api.unbox_i32(ret)?;
            if n < 0 || (n as usize) > chunk_cap {
                return None;
            }
            Some(n as usize)
        };

        // Read at least 64KB (or until EOF) so header magic and fingerprint hash are stable.
        let mut head_buf: Vec<u8> = Vec::with_capacity(remaining.min(65536) as usize);
        let head_target = (remaining as usize).min(65536);
        while head_buf.len() < head_target {
            let want = (head_target - head_buf.len()).min(chunk_cap) as i32;
            let Some(n) = read_once(want) else {
                restore_pos(orig_pos);
                return;
            };
            if n == 0 {
                break;
            }
            let Some(slice) = api.byte_array_slice(buf_arr, chunk_cap) else {
                restore_pos(orig_pos);
                return;
            };
            head_buf.extend_from_slice(&slice[..n]);
        }

        if head_buf.len() < 16 || !is_unity_bundle_magic(&head_buf) {
            restore_pos(orig_pos);
            return;
        }

        let name = bundle_filename(&head_buf, remaining);
        if let Ok(set) = dumped_set().lock() {
            if set.contains(&name) {
                restore_pos(orig_pos);
                return;
            }
        }
        let out_dir = log::dumped_bundles_dir();
        let final_path = out_dir.join(&name);
        if final_path.is_file() {
            if let Ok(mut set) = dumped_set().lock() {
                set.insert(name);
            }
            restore_pos(orig_pos);
            return;
        }

        if fs::create_dir_all(&out_dir).is_err() {
            restore_pos(orig_pos);
            return;
        }
        let tmp_path = out_dir.join(format!("{name}.tmp"));
        let Ok(mut out_file) = File::create(&tmp_path) else {
            restore_pos(orig_pos);
            return;
        };

        let mut ok = out_file.write_all(&head_buf).is_ok();
        let mut written = head_buf.len() as u64;
        while ok && written < remaining {
            let want = ((remaining - written) as usize).min(chunk_cap) as i32;
            let Some(n) = read_once(want) else {
                ok = false;
                break;
            };
            if n == 0 {
                break;
            }
            let Some(slice) = api.byte_array_slice(buf_arr, chunk_cap) else {
                ok = false;
                break;
            };
            if out_file.write_all(&slice[..n]).is_err() {
                ok = false;
                break;
            }
            written += n as u64;
        }
        let flush_ok = ok && out_file.flush().is_ok();
        drop(out_file);
        restore_pos(orig_pos);

        if flush_ok && written >= 32 {
            let _ = fs::remove_file(&final_path);
            if fs::rename(&tmp_path, &final_path).is_ok() {
                if let Ok(mut set) = dumped_set().lock() {
                    set.insert(name.clone());
                }
                log::write_line(&format!(
                    "dumped AssetBundle (stream, {written} bytes) -> {name}"
                ));
                return;
            }
        }
        let _ = fs::remove_file(&tmp_path);
    }
}

fn register_live_target(this_ptr: *mut c_void, folded: String, raw: String) {
    if this_ptr.is_null() || !LIVE_ENABLED.load(Ordering::Relaxed) {
        return;
    }
    let Some(api) = API.get() else { return };
    let (Some(new_weak), Some(get_target), Some(free_handle), Some(get_class), Some(get_method)) = (
        api.gchandle_new_weakref,
        api.gchandle_get_target,
        api.gchandle_free,
        api.object_get_class,
        api.class_get_method_from_name,
    ) else {
        return;
    };

    let key = this_ptr as usize;
    let now = Instant::now();
    let Ok(mut map) = live_targets().lock() else { return };

    if let Some(existing) = map.get_mut(&key) {
        let cur_obj = unsafe { get_target(existing.handle) };
        if cur_obj == this_ptr {
            existing.folded_source = folded;
            existing.raw_source = raw;
            existing.updated_at = now;
            return;
        }
        let stale = existing.handle;
        map.remove(&key);
        unsafe { free_handle(stale) };
    }

    if map.len() >= 64 {
        if let Some((&oldest_key, _)) = map.iter().min_by_key(|(_, v)| v.updated_at) {
            if let Some(evicted) = map.remove(&oldest_key) {
                unsafe { free_handle(evicted.handle) };
            }
        }
    }

    let klass = unsafe { get_class(this_ptr) };
    if klass.is_null() {
        return;
    }
    let set_text_method = unsafe { get_method(klass, b"set_text\0".as_ptr().cast(), 1) };
    if set_text_method.is_null() {
        return;
    }
    let get_text_method = unsafe { get_method(klass, b"get_text\0".as_ptr().cast(), 0) };
    let handle = unsafe { new_weak(this_ptr, 0) };
    if handle == 0 {
        return;
    }
    map.insert(
        key,
        LiveTarget {
            handle,
            set_text_method,
            get_text_method,
            folded_source: folded,
            raw_source: raw,
            updated_at: now,
        },
    );
}

fn unregister_live_target(this_ptr: *mut c_void) {
    if this_ptr.is_null() || !LIVE_ENABLED.load(Ordering::Relaxed) {
        return;
    }
    let Some(api) = API.get() else { return };
    let Some(free_handle) = api.gchandle_free else { return };
    if let Ok(mut map) = live_targets().lock() {
        if let Some(old) = map.remove(&(this_ptr as usize)) {
            unsafe { free_handle(old.handle) };
        }
    }
}

pub unsafe fn apply_resolved_live_updates() {
    if !LIVE_ENABLED.load(Ordering::Relaxed) {
        return;
    }
    if IN_LIVE_APPLY.with(|flag| flag.replace(true)) {
        return;
    }
    let Some(api) = API.get() else {
        IN_LIVE_APPLY.with(|flag| flag.set(false));
        return;
    };
    let (Some(get_target), Some(free_handle)) = (api.gchandle_get_target, api.gchandle_free) else {
        IN_LIVE_APPLY.with(|flag| flag.set(false));
        return;
    };
    let op_implicit = UNITY_OBJ_OP_IMPLICIT.load(Ordering::Acquire) as *const c_void;
    if op_implicit.is_null() {
        IN_LIVE_APPLY.with(|flag| flag.set(false));
        return;
    }

    let updates = translation::take_resolved_updates();
    if updates.is_empty() {
        IN_LIVE_APPLY.with(|flag| flag.set(false));
        return;
    }
    let mut resolved_map: HashMap<String, String> = HashMap::with_capacity(updates.len());
    for (k, v) in updates {
        resolved_map.insert(k, v);
    }

    let now = Instant::now();
    let mut to_apply: Vec<(LiveTarget, String)> = Vec::new();
    let mut to_free: Vec<u32> = Vec::new();
    if let Ok(mut map) = live_targets().lock() {
        let mut matched_keys: Vec<(usize, String)> = Vec::new();
        let mut expired_keys: Vec<usize> = Vec::new();
        for (&key, target) in map.iter() {
            if let Some(dst) = resolved_map.get(&target.folded_source) {
                matched_keys.push((key, dst.clone()));
            } else if now.duration_since(target.updated_at) > Duration::from_secs(30) {
                expired_keys.push(key);
            }
        }
        for (key, dst) in matched_keys {
            if let Some(target) = map.remove(&key) {
                to_apply.push((target, dst));
            }
        }
        for key in expired_keys {
            if let Some(target) = map.remove(&key) {
                to_free.push(target.handle);
            }
        }
    }

    for h in to_free {
        free_handle(h);
    }
    if to_apply.is_empty() {
        IN_LIVE_APPLY.with(|flag| flag.set(false));
        return;
    }

    let already_in = IN_HOOK.with(|flag| flag.replace(true));
    if already_in {
        for (t, _) in to_apply {
            free_handle(t.handle);
        }
        IN_LIVE_APPLY.with(|flag| flag.set(false));
        return;
    }

    for (target, dst) in to_apply {
        let obj = get_target(target.handle);
        free_handle(target.handle);
        if obj.is_null() {
            continue;
        }
        let alive = api
            .invoke_static(op_implicit, &mut [obj])
            .and_then(|r| api.unbox_bool(r))
            .unwrap_or(false);
        if !alive {
            continue;
        }
        if !target.get_text_method.is_null() {
            let cur_folded = api
                .invoke_virtual(obj, target.get_text_method, &mut [])
                .and_then(|s| api.read_string(s))
                .map(|s| translation::fold_for_lookup(&s));
            if cur_folded.as_deref() != Some(target.folded_source.as_str()) {
                continue;
            }
        }
        let new_str = api.make_string(&dst);
        if new_str.is_null() {
            continue;
        }
        if api
            .invoke_virtual(obj, target.set_text_method, &mut [new_str])
            .is_some()
        {
            translation::record_live_applied(obj as usize, &target.raw_source, &dst);
        }
    }

    IN_HOOK.with(|flag| flag.set(false));
    IN_LIVE_APPLY.with(|flag| flag.set(false));
}

fn translate_il2cpp_str(
    this_ptr: *mut c_void,
    value: *mut c_void,
    allow_live_refresh: bool,
) -> *mut c_void {
    if value.is_null() {
        return value;
    }
    let Some(api) = API.get() else { return value };
    translation::maybe_hot_reload();
    let Some(src) = (unsafe { api.read_string(value) }) else {
        return value;
    };
    match translation::translate_for_instance(this_ptr as usize, &src) {
        translation::TranslateResult::Translated(dst) => {
            if allow_live_refresh {
                unregister_live_target(this_ptr);
            }
            if dst == src {
                return value;
            }
            translation::record_ratio(this_ptr as usize, src.chars().count(), dst.chars().count());
            let new_ptr = unsafe { api.make_string(&dst) };
            if new_ptr.is_null() { value } else { new_ptr }
        }
        translation::TranslateResult::Pending {
            replace_with,
            folded,
            raw,
        } => {
            if allow_live_refresh {
                register_live_target(this_ptr, folded, raw);
            }
            if let Some(rep) = replace_with {
                if rep != src {
                    let new_ptr = unsafe { api.make_string(&rep) };
                    if !new_ptr.is_null() {
                        return new_ptr;
                    }
                }
            }
            value
        }
        translation::TranslateResult::Passthrough => value,
    }
}

macro_rules! define_str1_slot {
    ($slot:ident, $hook:ident, $idx:expr) => {
        static $slot: OnceLock<GenericDetour<FnStr1>> = OnceLock::new();
        unsafe extern "C" fn $hook(this_ptr: *mut c_void, value: *mut c_void, method: *const c_void) {
            let Some(detour) = $slot.get() else { return };
            let already_in = IN_HOOK.with(|flag| flag.replace(true));
            if already_in {
                detour.call(this_ptr, value, method);
                return;
            }
            let allow_live = STR1_IS_UOBJ[$idx].load(Ordering::Relaxed);
            let next_val =
                std::panic::catch_unwind(|| translate_il2cpp_str(this_ptr, value, allow_live))
                    .unwrap_or(value);
            detour.call(this_ptr, next_val, method);
            IN_HOOK.with(|flag| flag.set(false));
        }
    };
}

macro_rules! define_str_bool_slot {
    ($slot:ident, $hook:ident, $idx:expr) => {
        static $slot: OnceLock<GenericDetour<FnStrBool>> = OnceLock::new();
        unsafe extern "C" fn $hook(
            this_ptr: *mut c_void,
            value: *mut c_void,
            flag_arg: u8,
            method: *const c_void,
        ) {
            let Some(detour) = $slot.get() else { return };
            let already_in = IN_HOOK.with(|flag| flag.replace(true));
            if already_in {
                detour.call(this_ptr, value, flag_arg, method);
                return;
            }
            let allow_live = STRBOOL_IS_UOBJ[$idx].load(Ordering::Relaxed);
            let next_val =
                std::panic::catch_unwind(|| translate_il2cpp_str(this_ptr, value, allow_live))
                    .unwrap_or(value);
            detour.call(this_ptr, next_val, flag_arg, method);
            IN_HOOK.with(|flag| flag.set(false));
        }
    };
}

macro_rules! define_max_vis_slot {
    ($slot:ident, $hook:ident) => {
        static $slot: OnceLock<GenericDetour<FnMaxVis>> = OnceLock::new();
        unsafe extern "C" fn $hook(this_ptr: *mut c_void, value: i32, method: *const c_void) {
            let Some(detour) = $slot.get() else { return };
            let scaled = std::panic::catch_unwind(|| {
                translation::scale_visible(this_ptr as usize, value)
            })
            .unwrap_or(value);
            detour.call(this_ptr, scaled, method);
        }
    };
}

define_str1_slot!(STR1_0, hook_str1_0, 0);
define_str1_slot!(STR1_1, hook_str1_1, 1);
define_str1_slot!(STR1_2, hook_str1_2, 2);
define_str1_slot!(STR1_3, hook_str1_3, 3);
define_str1_slot!(STR1_4, hook_str1_4, 4);
define_str1_slot!(STR1_5, hook_str1_5, 5);
define_str1_slot!(STR1_6, hook_str1_6, 6);
define_str1_slot!(STR1_7, hook_str1_7, 7);
define_str1_slot!(STR1_8, hook_str1_8, 8);
define_str1_slot!(STR1_9, hook_str1_9, 9);

define_str_bool_slot!(STRBOOL_0, hook_strbool_0, 0);
define_str_bool_slot!(STRBOOL_1, hook_strbool_1, 1);
define_str_bool_slot!(STRBOOL_2, hook_strbool_2, 2);
define_str_bool_slot!(STRBOOL_3, hook_strbool_3, 3);

define_max_vis_slot!(MAXVIS_0, hook_maxvis_0);
define_max_vis_slot!(MAXVIS_1, hook_maxvis_1);

macro_rules! define_ab_mem1_slot {
    ($slot:ident, $hook:ident) => {
        static $slot: OnceLock<GenericDetour<FnAb1>> = OnceLock::new();
        unsafe extern "C" fn $hook(binary: *mut c_void, method: *const c_void) -> *mut c_void {
            let Some(detour) = $slot.get() else { return std::ptr::null_mut() };
            let already_in = IN_BUNDLE_HOOK.with(|flag| flag.replace(true));
            if already_in {
                return detour.call(binary, method);
            }
            dump_bundle_memory(binary);
            let res = detour.call(binary, method);
            IN_BUNDLE_HOOK.with(|flag| flag.set(false));
            res
        }
    };
}

macro_rules! define_ab_mem2_slot {
    ($slot:ident, $hook:ident) => {
        static $slot: OnceLock<GenericDetour<FnAb2>> = OnceLock::new();
        unsafe extern "C" fn $hook(
            binary: *mut c_void,
            crc: u32,
            method: *const c_void,
        ) -> *mut c_void {
            let Some(detour) = $slot.get() else { return std::ptr::null_mut() };
            let already_in = IN_BUNDLE_HOOK.with(|flag| flag.replace(true));
            if already_in {
                return detour.call(binary, crc, method);
            }
            dump_bundle_memory(binary);
            let res = detour.call(binary, crc, method);
            IN_BUNDLE_HOOK.with(|flag| flag.set(false));
            res
        }
    };
}

macro_rules! define_ab_str1_slot {
    ($slot:ident, $hook:ident) => {
        static $slot: OnceLock<GenericDetour<FnAb1>> = OnceLock::new();
        unsafe extern "C" fn $hook(stream: *mut c_void, method: *const c_void) -> *mut c_void {
            let Some(detour) = $slot.get() else { return std::ptr::null_mut() };
            let already_in = IN_BUNDLE_HOOK.with(|flag| flag.replace(true));
            if already_in {
                return detour.call(stream, method);
            }
            dump_bundle_stream(stream);
            let res = detour.call(stream, method);
            IN_BUNDLE_HOOK.with(|flag| flag.set(false));
            res
        }
    };
}

macro_rules! define_ab_str2_slot {
    ($slot:ident, $hook:ident) => {
        static $slot: OnceLock<GenericDetour<FnAb2>> = OnceLock::new();
        unsafe extern "C" fn $hook(
            stream: *mut c_void,
            crc: u32,
            method: *const c_void,
        ) -> *mut c_void {
            let Some(detour) = $slot.get() else { return std::ptr::null_mut() };
            let already_in = IN_BUNDLE_HOOK.with(|flag| flag.replace(true));
            if already_in {
                return detour.call(stream, crc, method);
            }
            dump_bundle_stream(stream);
            let res = detour.call(stream, crc, method);
            IN_BUNDLE_HOOK.with(|flag| flag.set(false));
            res
        }
    };
}

macro_rules! define_ab_str3_slot {
    ($slot:ident, $hook:ident) => {
        static $slot: OnceLock<GenericDetour<FnAb3>> = OnceLock::new();
        unsafe extern "C" fn $hook(
            stream: *mut c_void,
            crc: u32,
            buf_size: u32,
            method: *const c_void,
        ) -> *mut c_void {
            let Some(detour) = $slot.get() else { return std::ptr::null_mut() };
            let already_in = IN_BUNDLE_HOOK.with(|flag| flag.replace(true));
            if already_in {
                return detour.call(stream, crc, buf_size, method);
            }
            dump_bundle_stream(stream);
            let res = detour.call(stream, crc, buf_size, method);
            IN_BUNDLE_HOOK.with(|flag| flag.set(false));
            res
        }
    };
}

define_ab_mem1_slot!(AB_MEM1_0, hook_ab_mem1_0);
define_ab_mem1_slot!(AB_MEM1_1, hook_ab_mem1_1);
define_ab_mem2_slot!(AB_MEM2_0, hook_ab_mem2_0);
define_ab_mem2_slot!(AB_MEM2_1, hook_ab_mem2_1);
define_ab_mem2_slot!(AB_MEM2_2, hook_ab_mem2_2);
define_ab_mem2_slot!(AB_MEM2_3, hook_ab_mem2_3);

define_ab_str1_slot!(AB_STR1_0, hook_ab_str1_0);
define_ab_str1_slot!(AB_STR1_1, hook_ab_str1_1);
define_ab_str2_slot!(AB_STR2_0, hook_ab_str2_0);
define_ab_str2_slot!(AB_STR2_1, hook_ab_str2_1);
define_ab_str3_slot!(AB_STR3_0, hook_ab_str3_0);
define_ab_str3_slot!(AB_STR3_1, hook_ab_str3_1);
define_ab_str3_slot!(AB_STR3_2, hook_ab_str3_2);
define_ab_str3_slot!(AB_STR3_3, hook_ab_str3_3);

fn install_str1(addr: usize, label: &str, is_uobj: bool) -> bool {
    if unsafe { has_unsafe_rip_imm8_prolog(addr) } {
        log::write_line(&format!("skipped {label} @ 0x{addr:x} (unsafe RIP+imm8 prolog)"));
        return false;
    }
    let slots: &[(&OnceLock<GenericDetour<FnStr1>>, FnStr1)] = &[
        (&STR1_0, hook_str1_0),
        (&STR1_1, hook_str1_1),
        (&STR1_2, hook_str1_2),
        (&STR1_3, hook_str1_3),
        (&STR1_4, hook_str1_4),
        (&STR1_5, hook_str1_5),
        (&STR1_6, hook_str1_6),
        (&STR1_7, hook_str1_7),
        (&STR1_8, hook_str1_8),
        (&STR1_9, hook_str1_9),
    ];
    for (idx, (slot, hook)) in slots.iter().enumerate() {
        if slot.get().is_some() {
            continue;
        }
        unsafe {
            let target: FnStr1 = std::mem::transmute(addr);
            match GenericDetour::new(target, *hook) {
                Ok(detour) => {
                    STR1_IS_UOBJ[idx].store(is_uobj, Ordering::Relaxed);
                    if let Err(e) = detour.enable() {
                        log::write_line(&format!("enable failed {label} @ 0x{addr:x}: {e}"));
                        return false;
                    }
                    let _ = slot.set(detour);
                    log::write_line(&format!("hooked {label} @ 0x{addr:x}"));
                    return true;
                }
                Err(e) => {
                    log::write_line(&format!("detour failed {label} @ 0x{addr:x}: {e}"));
                    return false;
                }
            }
        }
    }
    log::write_line(&format!("no Str1 slot remaining for {label}"));
    false
}

fn install_str_bool(addr: usize, label: &str, is_uobj: bool) -> bool {
    let slots: &[(&OnceLock<GenericDetour<FnStrBool>>, FnStrBool)] = &[
        (&STRBOOL_0, hook_strbool_0),
        (&STRBOOL_1, hook_strbool_1),
        (&STRBOOL_2, hook_strbool_2),
        (&STRBOOL_3, hook_strbool_3),
    ];
    for (idx, (slot, hook)) in slots.iter().enumerate() {
        if slot.get().is_some() {
            continue;
        }
        unsafe {
            let target: FnStrBool = std::mem::transmute(addr);
            match GenericDetour::new(target, *hook) {
                Ok(detour) => {
                    STRBOOL_IS_UOBJ[idx].store(is_uobj, Ordering::Relaxed);
                    if let Err(e) = detour.enable() {
                        log::write_line(&format!("enable failed {label} @ 0x{addr:x}: {e}"));
                        return false;
                    }
                    let _ = slot.set(detour);
                    log::write_line(&format!("hooked {label} @ 0x{addr:x}"));
                    return true;
                }
                Err(e) => {
                    log::write_line(&format!("detour failed {label} @ 0x{addr:x}: {e}"));
                    return false;
                }
            }
        }
    }
    log::write_line(&format!("no StrBool slot remaining for {label}"));
    false
}

fn install_max_vis(addr: usize, label: &str) -> bool {
    let slots: &[(&OnceLock<GenericDetour<FnMaxVis>>, FnMaxVis)] =
        &[(&MAXVIS_0, hook_maxvis_0), (&MAXVIS_1, hook_maxvis_1)];
    for (slot, hook) in slots {
        if slot.get().is_some() {
            continue;
        }
        unsafe {
            let target: FnMaxVis = std::mem::transmute(addr);
            match GenericDetour::new(target, *hook) {
                Ok(detour) => {
                    if let Err(e) = detour.enable() {
                        log::write_line(&format!("enable failed {label} @ 0x{addr:x}: {e}"));
                        return false;
                    }
                    let _ = slot.set(detour);
                    log::write_line(&format!("hooked {label} @ 0x{addr:x}"));
                    return true;
                }
                Err(e) => {
                    log::write_line(&format!("detour failed {label} @ 0x{addr:x}: {e}"));
                    return false;
                }
            }
        }
    }
    false
}

fn install_ab1(
    slots: &[(&OnceLock<GenericDetour<FnAb1>>, FnAb1)],
    addr: usize,
    label: &str,
) -> bool {
    for (slot, hook) in slots {
        if slot.get().is_some() {
            continue;
        }
        unsafe {
            let target: FnAb1 = std::mem::transmute(addr);
            match GenericDetour::new(target, *hook) {
                Ok(detour) => {
                    if let Err(e) = detour.enable() {
                        log::write_line(&format!("enable failed {label} @ 0x{addr:x}: {e}"));
                        return false;
                    }
                    let _ = slot.set(detour);
                    log::write_line(&format!("hooked {label} @ 0x{addr:x}"));
                    return true;
                }
                Err(e) => {
                    log::write_line(&format!("detour failed {label} @ 0x{addr:x}: {e}"));
                    return false;
                }
            }
        }
    }
    false
}

fn install_ab2(
    slots: &[(&OnceLock<GenericDetour<FnAb2>>, FnAb2)],
    addr: usize,
    label: &str,
) -> bool {
    for (slot, hook) in slots {
        if slot.get().is_some() {
            continue;
        }
        unsafe {
            let target: FnAb2 = std::mem::transmute(addr);
            match GenericDetour::new(target, *hook) {
                Ok(detour) => {
                    if let Err(e) = detour.enable() {
                        log::write_line(&format!("enable failed {label} @ 0x{addr:x}: {e}"));
                        return false;
                    }
                    let _ = slot.set(detour);
                    log::write_line(&format!("hooked {label} @ 0x{addr:x}"));
                    return true;
                }
                Err(e) => {
                    log::write_line(&format!("detour failed {label} @ 0x{addr:x}: {e}"));
                    return false;
                }
            }
        }
    }
    false
}

fn install_ab3(
    slots: &[(&OnceLock<GenericDetour<FnAb3>>, FnAb3)],
    addr: usize,
    label: &str,
) -> bool {
    for (slot, hook) in slots {
        if slot.get().is_some() {
            continue;
        }
        unsafe {
            let target: FnAb3 = std::mem::transmute(addr);
            match GenericDetour::new(target, *hook) {
                Ok(detour) => {
                    if let Err(e) = detour.enable() {
                        log::write_line(&format!("enable failed {label} @ 0x{addr:x}: {e}"));
                        return false;
                    }
                    let _ = slot.set(detour);
                    log::write_line(&format!("hooked {label} @ 0x{addr:x}"));
                    return true;
                }
                Err(e) => {
                    log::write_line(&format!("detour failed {label} @ 0x{addr:x}: {e}"));
                    return false;
                }
            }
        }
    }
    false
}

unsafe fn install_assetbundle_hooks(
    api: &Il2CppApi,
    domain: *mut c_void,
    hooked_addrs: &mut HashSet<usize>,
) -> usize {
    let klass = api.find_class(domain, "UnityEngine", "AssetBundle");
    if klass.is_null() {
        log::write_line("UnityEngine.AssetBundle class not found; bundle dumper skipped");
        return 0;
    }
    log::write_line("found class UnityEngine.AssetBundle (bundle dumper enabled)");
    let mem1_slots: &[(&OnceLock<GenericDetour<FnAb1>>, FnAb1)] =
        &[(&AB_MEM1_0, hook_ab_mem1_0), (&AB_MEM1_1, hook_ab_mem1_1)];
    let mem2_slots: &[(&OnceLock<GenericDetour<FnAb2>>, FnAb2)] = &[
        (&AB_MEM2_0, hook_ab_mem2_0),
        (&AB_MEM2_1, hook_ab_mem2_1),
        (&AB_MEM2_2, hook_ab_mem2_2),
        (&AB_MEM2_3, hook_ab_mem2_3),
    ];
    let str1_slots: &[(&OnceLock<GenericDetour<FnAb1>>, FnAb1)] =
        &[(&AB_STR1_0, hook_ab_str1_0), (&AB_STR1_1, hook_ab_str1_1)];
    let str2_slots: &[(&OnceLock<GenericDetour<FnAb2>>, FnAb2)] =
        &[(&AB_STR2_0, hook_ab_str2_0), (&AB_STR2_1, hook_ab_str2_1)];
    let str3_slots: &[(&OnceLock<GenericDetour<FnAb3>>, FnAb3)] = &[
        (&AB_STR3_0, hook_ab_str3_0),
        (&AB_STR3_1, hook_ab_str3_1),
        (&AB_STR3_2, hook_ab_str3_2),
        (&AB_STR3_3, hook_ab_str3_3),
    ];

    let mut count = 0usize;
    let mut iter: *mut c_void = std::ptr::null_mut();
    loop {
        let method = (api.class_get_methods)(klass, &mut iter);
        if method.is_null() {
            break;
        }
        let name_ptr = (api.method_get_name)(method);
        if name_ptr.is_null() {
            continue;
        }
        let mname = CStr::from_ptr(name_ptr).to_string_lossy();
        if !mname.starts_with("LoadFromMemory") && !mname.starts_with("LoadFromStream") {
            continue;
        }
        let pcount = (api.method_get_param_count)(method);
        let p0 = if pcount >= 1 {
            api.param_type_name(method, 0).unwrap_or_default()
        } else {
            String::new()
        };
        let p1 = if pcount >= 2 {
            api.param_type_name(method, 1).unwrap_or_default()
        } else {
            String::new()
        };
        let p2 = if pcount >= 3 {
            api.param_type_name(method, 2).unwrap_or_default()
        } else {
            String::new()
        };
        let is_static = api.is_static_method(method);
        let ptr = Il2CppApi::method_pointer(method);
        if !is_static || ptr == 0 || hooked_addrs.contains(&ptr) {
            continue;
        }

        if mname.starts_with("LoadFromMemory") && p0 == "System.Byte[]" {
            let label = format!("UnityEngine.AssetBundle.{mname}({p0}, pcount={pcount})");
            let ok = if pcount == 1 {
                install_ab1(mem1_slots, ptr, &label)
            } else if pcount == 2 && p1 == "System.UInt32" {
                install_ab2(mem2_slots, ptr, &label)
            } else {
                false
            };
            if ok {
                hooked_addrs.insert(ptr);
                count += 1;
            }
        } else if mname.starts_with("LoadFromStream") && p0 == "System.IO.Stream" {
            let label = format!("UnityEngine.AssetBundle.{mname}({p0}, pcount={pcount})");
            let ok = if pcount == 1 {
                install_ab1(str1_slots, ptr, &label)
            } else if pcount == 2 && p1 == "System.UInt32" {
                install_ab2(str2_slots, ptr, &label)
            } else if pcount == 3 && p1 == "System.UInt32" && p2 == "System.UInt32" {
                install_ab3(str3_slots, ptr, &label)
            } else {
                false
            };
            if ok {
                hooked_addrs.insert(ptr);
                count += 1;
            }
        }
    }
    count
}

unsafe fn init_live_refresh(api: &Il2CppApi, domain: *mut c_void) {
    if api.gchandle_new_weakref.is_none()
        || api.gchandle_get_target.is_none()
        || api.gchandle_free.is_none()
        || api.object_get_class.is_none()
        || api.class_get_method_from_name.is_none()
        || api.runtime_invoke.is_none()
    {
        return;
    }

    let obj_klass = api.find_class(domain, "UnityEngine", "Object");
    if obj_klass.is_null() {
        return;
    }
    let mut op_implicit_method: *const c_void = std::ptr::null();
    let mut iter: *mut c_void = std::ptr::null_mut();
    loop {
        let m = (api.class_get_methods)(obj_klass, &mut iter);
        if m.is_null() {
            break;
        }
        let nptr = (api.method_get_name)(m);
        if nptr.is_null() {
            continue;
        }
        let mname = CStr::from_ptr(nptr).to_string_lossy();
        if mname == "op_Implicit"
            && api.is_static_method(m)
            && (api.method_get_param_count)(m) == 1
            && api.param_type_name(m, 0).as_deref() == Some("UnityEngine.Object")
        {
            op_implicit_method = m;
            break;
        }
    }
    if op_implicit_method.is_null() {
        return;
    }

    UNITY_OBJ_OP_IMPLICIT.store(op_implicit_method as usize, Ordering::Release);
    LIVE_ENABLED.store(true, Ordering::Release);
    log::write_line("live UI refresh enabled via main-thread runtime invoke");
}

pub unsafe fn install_all(api: Il2CppApi, domain: *mut c_void) -> usize {
    let _ = API.set(api);
    let Some(api) = API.get() else { return 0 };

    let targets: &[(&str, &str, bool)] = &[
        ("TMPro", "TMP_Text", true),
        ("TMPro", "TextMeshProUGUI", true),
        ("TMPro", "TextMeshPro", true),
        ("UnityEngine.UI", "Text", true),
        ("UnityEngine", "TextMesh", true),
        ("UnityEngine.UIElements", "TextElement", false),
    ];

    let mut hooked_addrs: HashSet<usize> = HashSet::new();
    let mut count = 0usize;

    for &(ns, cls_name, is_uobj) in targets {
        let klass = api.find_class(domain, ns, cls_name);
        if klass.is_null() {
            continue;
        }
        log::write_line(&format!("found class {ns}.{cls_name}"));
        let mut iter: *mut c_void = std::ptr::null_mut();
        loop {
            let method = (api.class_get_methods)(klass, &mut iter);
            if method.is_null() {
                break;
            }
            let name_ptr = (api.method_get_name)(method);
            if name_ptr.is_null() {
                continue;
            }
            let mname = CStr::from_ptr(name_ptr).to_string_lossy();
            let pcount = (api.method_get_param_count)(method);
            let ptr = Il2CppApi::method_pointer(method);
            if ptr == 0 || hooked_addrs.contains(&ptr) {
                continue;
            }

            if (mname == "set_text" || mname == "SetText") && pcount == 1 {
                if api.param_type_name(method, 0).as_deref() == Some("System.String") {
                    let label = format!("{ns}.{cls_name}.{mname}(string)");
                    if install_str1(ptr, &label, is_uobj) {
                        hooked_addrs.insert(ptr);
                        count += 1;
                    }
                }
            } else if mname == "SetText" && pcount == 2 {
                if api.param_type_name(method, 0).as_deref() == Some("System.String")
                    && api.param_type_name(method, 1).as_deref() == Some("System.Boolean")
                {
                    let label = format!("{ns}.{cls_name}.SetText(string, bool)");
                    if install_str_bool(ptr, &label, is_uobj) {
                        hooked_addrs.insert(ptr);
                        count += 1;
                    }
                }
            } else if mname == "set_maxVisibleCharacters" && pcount == 1 {
                if api.param_type_name(method, 0).as_deref() == Some("System.Int32") {
                    let label = format!("{ns}.{cls_name}.set_maxVisibleCharacters(int)");
                    if install_max_vis(ptr, &label) {
                        hooked_addrs.insert(ptr);
                        count += 1;
                    }
                }
            }
        }
    }

    if translation::online_live_refresh_enabled() {
        init_live_refresh(api, domain);
    }

    if translation::dump_asset_bundles_enabled() {
        count += install_assetbundle_hooks(api, domain, &mut hooked_addrs);
    }

    count
}
