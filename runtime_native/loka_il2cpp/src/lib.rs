mod hooks;
mod http;
mod il2cpp;
mod log;
mod proxy;
mod translation;

use retour::GenericDetour;
use std::ffi::{c_char, c_void};
use std::sync::atomic::{AtomicBool, AtomicU32, AtomicUsize, Ordering};
use std::sync::OnceLock;
use std::time::Duration;
use windows_sys::Win32::Foundation::{BOOL, HMODULE, TRUE};
use windows_sys::Win32::System::LibraryLoader::{
    DisableThreadLibraryCalls, GetModuleFileNameW, GetModuleHandleW, GetProcAddress,
};
use windows_sys::Win32::System::Threading::GetCurrentThreadId;

const DLL_PROCESS_ATTACH: u32 = 1;

type FnIl2CppInit = unsafe extern "C" fn(*const c_char) -> i32;
type FnIl2CppInitUtf16 = unsafe extern "C" fn(*const u16) -> i32;
type FnRuntimeInvoke = unsafe extern "C" fn(
    *const c_void,
    *mut c_void,
    *mut *mut c_void,
    *mut *mut c_void,
) -> *mut c_void;

static SELF_MODULE: AtomicUsize = AtomicUsize::new(0);
static GAME_ASSEMBLY: AtomicUsize = AtomicUsize::new(0);
static MAIN_THREAD_ID: AtomicU32 = AtomicU32::new(0);
static INIT_DEPTH: AtomicU32 = AtomicU32::new(0);
static SETUP_STARTED: AtomicBool = AtomicBool::new(false);
static SETUP_DONE: AtomicBool = AtomicBool::new(false);

static HOOK_INIT: OnceLock<GenericDetour<FnIl2CppInit>> = OnceLock::new();
static HOOK_INIT_U16: OnceLock<GenericDetour<FnIl2CppInitUtf16>> = OnceLock::new();
static HOOK_RUNTIME_INVOKE: OnceLock<GenericDetour<FnRuntimeInvoke>> = OnceLock::new();

#[no_mangle]
pub unsafe extern "system" fn DllMain(
    hinst: HMODULE,
    reason: u32,
    _reserved: *mut c_void,
) -> BOOL {
    if reason == DLL_PROCESS_ATTACH {
        SELF_MODULE.store(hinst as usize, Ordering::SeqCst);
        DisableThreadLibraryCalls(hinst);
        let _ = std::thread::Builder::new()
            .name("loka-il2cpp-bootstrap".to_string())
            .spawn(bootstrap_worker);
    }
    TRUE
}

fn is_non_game_helper_process() -> bool {
    let mut buf = [0u16; 1024];
    let len = unsafe {
        GetModuleFileNameW(std::ptr::null_mut(), buf.as_mut_ptr(), buf.len() as u32)
    } as usize;
    if len == 0 || len >= buf.len() {
        return false;
    }
    let path = String::from_utf16_lossy(&buf[..len]).to_ascii_lowercase();
    path.contains("crashhandler")
}

fn find_game_assembly() -> HMODULE {
    let wide: Vec<u16> = "GameAssembly.dll\0".encode_utf16().collect();
    unsafe { GetModuleHandleW(wide.as_ptr()) }
}

fn run_setup_on_vm_thread(trigger: &str) {
    if SETUP_DONE.load(Ordering::Acquire) {
        return;
    }
    if SETUP_STARTED
        .compare_exchange(false, true, Ordering::AcqRel, Ordering::Acquire)
        .is_err()
    {
        return;
    }

    let ga = GAME_ASSEMBLY.load(Ordering::Acquire) as HMODULE;
    if ga.is_null() {
        SETUP_STARTED.store(false, Ordering::Release);
        return;
    }

    let api = match unsafe { il2cpp::Il2CppApi::load(ga) } {
        Ok(api) => api,
        Err(err) => {
            log::write_line(&format!("failed to resolve il2cpp_* exports: {err}"));
            SETUP_DONE.store(true, Ordering::Release);
            return;
        }
    };

    let mut asm_count: usize = 0;
    let domain = unsafe { (api.domain_get)() };
    let list = if !domain.is_null() {
        unsafe { (api.domain_get_assemblies)(domain, &mut asm_count) }
    } else {
        std::ptr::null()
    };
    if domain.is_null() || list.is_null() || asm_count == 0 {
        SETUP_STARTED.store(false, Ordering::Release);
        return;
    }

    log::write_line(&format!(
        "il2cpp domain ready via {trigger} @ 0x{:x} ({asm_count} assemblies)",
        domain as usize
    ));

    MAIN_THREAD_ID.store(unsafe { GetCurrentThreadId() }, Ordering::Release);
    translation::init();
    let patched = unsafe { hooks::install_all(api, domain) };
    SETUP_DONE.store(true, Ordering::Release);

    log::write_line(&format!("total IL2CPP hooks installed: {patched}"));
    if patched > 0 {
        translation::start_online_worker();
    } else {
        log::write_line("warning: 0 text hooks installed; check Unity text classes");
    }
}

unsafe extern "C" fn hook_il2cpp_init(domain_name: *const c_char) -> i32 {
    let Some(detour) = HOOK_INIT.get() else {
        return 0;
    };
    INIT_DEPTH.fetch_add(1, Ordering::SeqCst);
    let res = detour.call(domain_name);
    if INIT_DEPTH.fetch_sub(1, Ordering::SeqCst) == 1 {
        run_setup_on_vm_thread("il2cpp_init");
    }
    res
}

unsafe extern "C" fn hook_il2cpp_init_utf16(domain_name: *const u16) -> i32 {
    let Some(detour) = HOOK_INIT_U16.get() else {
        return 0;
    };
    INIT_DEPTH.fetch_add(1, Ordering::SeqCst);
    let res = detour.call(domain_name);
    if INIT_DEPTH.fetch_sub(1, Ordering::SeqCst) == 1 {
        run_setup_on_vm_thread("il2cpp_init_utf16");
    }
    res
}

unsafe extern "C" fn hook_runtime_invoke(
    method: *const c_void,
    obj: *mut c_void,
    params: *mut *mut c_void,
    exc: *mut *mut c_void,
) -> *mut c_void {
    let Some(detour) = HOOK_RUNTIME_INVOKE.get() else {
        return std::ptr::null_mut();
    };
    if !SETUP_DONE.load(Ordering::Relaxed) {
        if INIT_DEPTH.load(Ordering::Acquire) == 0 {
            run_setup_on_vm_thread("il2cpp_runtime_invoke");
        }
    } else if translation::has_resolved_updates()
        && GetCurrentThreadId() == MAIN_THREAD_ID.load(Ordering::Relaxed)
    {
        hooks::apply_resolved_live_updates();
    }
    detour.call(method, obj, params, exc)
}

unsafe fn arm_init_hooks(ga: HMODULE) -> usize {
    let mut armed = 0usize;

    if let Some(p) = GetProcAddress(ga, b"il2cpp_init\0".as_ptr()) {
        let target: FnIl2CppInit = std::mem::transmute(p);
        if let Ok(detour) = GenericDetour::new(target, hook_il2cpp_init) {
            if detour.enable().is_ok() {
                let _ = HOOK_INIT.set(detour);
                armed += 1;
            }
        }
    }

    if let Some(p) = GetProcAddress(ga, b"il2cpp_init_utf16\0".as_ptr()) {
        let target: FnIl2CppInitUtf16 = std::mem::transmute(p);
        if let Ok(detour) = GenericDetour::new(target, hook_il2cpp_init_utf16) {
            if detour.enable().is_ok() {
                let _ = HOOK_INIT_U16.set(detour);
                armed += 1;
            }
        }
    }

    if let Some(p) = GetProcAddress(ga, b"il2cpp_runtime_invoke\0".as_ptr()) {
        let target: FnRuntimeInvoke = std::mem::transmute(p);
        if let Ok(detour) = GenericDetour::new(target, hook_runtime_invoke) {
            if detour.enable().is_ok() {
                let _ = HOOK_RUNTIME_INVOKE.set(detour);
                armed += 1;
            }
        }
    }

    armed
}

fn bootstrap_worker() {
    if is_non_game_helper_process() {
        return;
    }
    let hmod = SELF_MODULE.load(Ordering::SeqCst) as HMODULE;
    log::init_dirs(hmod);
    log::write_line("loka IL2CPP native proxy bootstrap started");

    // Wait for GameAssembly.dll to be mapped by UnityPlayer.dll without calling any il2cpp_* API
    // from this non-GC background thread (calling il2cpp_domain_get off-thread crashes BoehmGC).
    let mut ga: HMODULE = std::ptr::null_mut();
    for _ in 0..12_000 {
        ga = find_game_assembly();
        if !ga.is_null() {
            break;
        }
        std::thread::sleep(Duration::from_millis(5));
    }
    if ga.is_null() {
        log::write_line("GameAssembly.dll not loaded after 60s; aborting");
        return;
    }
    GAME_ASSEMBLY.store(ga as usize, Ordering::Release);
    log::write_line(&format!("found GameAssembly.dll @ 0x{:x}", ga as usize));

    let armed = unsafe { arm_init_hooks(ga) };
    log::write_line(&format!(
        "armed {armed} IL2CPP main-thread init hooks; waiting for Unity VM thread"
    ));
}
