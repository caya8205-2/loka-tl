use std::fs::{self, OpenOptions};
use std::io::Write;
use std::path::{Path, PathBuf};
use std::sync::{Mutex, OnceLock};
use std::time::{SystemTime, UNIX_EPOCH};
use windows_sys::Win32::Foundation::HMODULE;
use windows_sys::Win32::System::LibraryLoader::GetModuleFileNameW;

static TRANSLATOR_DIR: OnceLock<PathBuf> = OnceLock::new();
static LOG_LOCK: Mutex<()> = Mutex::new(());

pub fn init_dirs(hmodule: HMODULE) {
    let dir = resolve_translator_dir(hmodule);
    let _ = fs::create_dir_all(&dir);
    let _ = TRANSLATOR_DIR.set(dir);
    let log_path = log_file_path();
    let _ = fs::write(log_path, "");
}

fn resolve_translator_dir(hmodule: HMODULE) -> PathBuf {
    let mut buf = [0u16; 1024];
    let len = unsafe { GetModuleFileNameW(hmodule, buf.as_mut_ptr(), buf.len() as u32) } as usize;
    if len > 0 && len < buf.len() {
        let dll_path = PathBuf::from(String::from_utf16_lossy(&buf[..len]));
        if let Some(parent) = dll_path.parent() {
            return parent.join("Translator");
        }
    }
    PathBuf::from("Translator")
}

pub fn translator_dir() -> &'static Path {
    TRANSLATOR_DIR
        .get()
        .map(PathBuf::as_path)
        .unwrap_or_else(|| Path::new("Translator"))
}

pub fn config_path() -> PathBuf {
    translator_dir().join("config.json")
}

pub fn missing_path() -> PathBuf {
    translator_dir().join("missing.log")
}

pub fn log_file_path() -> PathBuf {
    translator_dir().join("translator.log")
}

pub fn dumped_bundles_dir() -> PathBuf {
    translator_dir().join("dumped_bundles")
}

pub fn write_line(msg: &str) {
    let Ok(_guard) = LOG_LOCK.lock() else { return };
    let ms = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_millis())
        .unwrap_or(0);
    let secs = (ms / 1000) % 86_400;
    let h = secs / 3600;
    let m = (secs % 3600) / 60;
    let s = secs % 60;
    let frac = ms % 1000;
    if let Ok(mut f) = OpenOptions::new().create(true).append(true).open(log_file_path()) {
        let _ = writeln!(f, "[{h:02}:{m:02}:{s:02}.{frac:03}] {msg}");
    }
}
