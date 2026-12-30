use std::ffi::c_void;
use std::sync::OnceLock;
use windows_sys::Win32::Foundation::HMODULE;
use windows_sys::Win32::System::LibraryLoader::{GetProcAddress, LoadLibraryW};
use windows_sys::Win32::System::SystemInformation::GetSystemDirectoryW;

struct RealVersion {
    get_file_version_info_a: Option<unsafe extern "system" fn(*const u8, u32, u32, *mut c_void) -> i32>,
    get_file_version_info_by_handle: Option<unsafe extern "system" fn(u32, *mut c_void, *mut *mut c_void, *mut u32) -> i32>,
    get_file_version_info_ex_a: Option<unsafe extern "system" fn(u32, *const u8, u32, u32, *mut c_void) -> i32>,
    get_file_version_info_ex_w: Option<unsafe extern "system" fn(u32, *const u16, u32, u32, *mut c_void) -> i32>,
    get_file_version_info_size_a: Option<unsafe extern "system" fn(*const u8, *mut u32) -> u32>,
    get_file_version_info_size_ex_a: Option<unsafe extern "system" fn(u32, *const u8, *mut u32) -> u32>,
    get_file_version_info_size_ex_w: Option<unsafe extern "system" fn(u32, *const u16, *mut u32) -> u32>,
    get_file_version_info_size_w: Option<unsafe extern "system" fn(*const u16, *mut u32) -> u32>,
    get_file_version_info_w: Option<unsafe extern "system" fn(*const u16, u32, u32, *mut c_void) -> i32>,
    ver_find_file_a: Option<unsafe extern "system" fn(u32, *const u8, *const u8, *const u8, *mut u8, *mut u32, *mut u8, *mut u32) -> u32>,
    ver_find_file_w: Option<unsafe extern "system" fn(u32, *const u16, *const u16, *const u16, *mut u16, *mut u32, *mut u16, *mut u32) -> u32>,
    ver_install_file_a: Option<unsafe extern "system" fn(u32, *const u8, *const u8, *const u8, *const u8, *const u8, *mut u8, *mut u32) -> u32>,
    ver_install_file_w: Option<unsafe extern "system" fn(u32, *const u16, *const u16, *const u16, *const u16, *const u16, *mut u16, *mut u32) -> u32>,
    ver_language_name_a: Option<unsafe extern "system" fn(u32, *mut u8, u32) -> u32>,
    ver_language_name_w: Option<unsafe extern "system" fn(u32, *mut u16, u32) -> u32>,
    ver_query_value_a: Option<unsafe extern "system" fn(*const c_void, *const u8, *mut *mut c_void, *mut u32) -> i32>,
    ver_query_value_w: Option<unsafe extern "system" fn(*const c_void, *const u16, *mut *mut c_void, *mut u32) -> i32>,
}

unsafe impl Sync for RealVersion {}
unsafe impl Send for RealVersion {}

static REAL: OnceLock<RealVersion> = OnceLock::new();

unsafe fn resolve<T>(module: HMODULE, name: &[u8]) -> Option<T> {
    if module.is_null() {
        return None;
    }
    let ptr = GetProcAddress(module, name.as_ptr())?;
    Some(std::mem::transmute_copy(&ptr))
}

fn real() -> &'static RealVersion {
    REAL.get_or_init(|| unsafe {
        let mut buf = [0u16; 512];
        let len = GetSystemDirectoryW(buf.as_mut_ptr(), 480) as usize;
        let mut path: Vec<u16> = if len > 0 && len < 480 {
            buf[..len].to_vec()
        } else {
            "C:\\Windows\\System32".encode_utf16().collect()
        };
        path.extend("\\version.dll\0".encode_utf16());
        let module = LoadLibraryW(path.as_ptr());
        RealVersion {
            get_file_version_info_a: resolve(module, b"GetFileVersionInfoA\0"),
            get_file_version_info_by_handle: resolve(module, b"GetFileVersionInfoByHandle\0"),
            get_file_version_info_ex_a: resolve(module, b"GetFileVersionInfoExA\0"),
            get_file_version_info_ex_w: resolve(module, b"GetFileVersionInfoExW\0"),
            get_file_version_info_size_a: resolve(module, b"GetFileVersionInfoSizeA\0"),
            get_file_version_info_size_ex_a: resolve(module, b"GetFileVersionInfoSizeExA\0"),
            get_file_version_info_size_ex_w: resolve(module, b"GetFileVersionInfoSizeExW\0"),
            get_file_version_info_size_w: resolve(module, b"GetFileVersionInfoSizeW\0"),
            get_file_version_info_w: resolve(module, b"GetFileVersionInfoW\0"),
            ver_find_file_a: resolve(module, b"VerFindFileA\0"),
            ver_find_file_w: resolve(module, b"VerFindFileW\0"),
            ver_install_file_a: resolve(module, b"VerInstallFileA\0"),
            ver_install_file_w: resolve(module, b"VerInstallFileW\0"),
            ver_language_name_a: resolve(module, b"VerLanguageNameA\0"),
            ver_language_name_w: resolve(module, b"VerLanguageNameW\0"),
            ver_query_value_a: resolve(module, b"VerQueryValueA\0"),
            ver_query_value_w: resolve(module, b"VerQueryValueW\0"),
        }
    })
}

#[no_mangle]
pub unsafe extern "system" fn GetFileVersionInfoA(
    filename: *const u8,
    handle: u32,
    len: u32,
    data: *mut c_void,
) -> i32 {
    match real().get_file_version_info_a {
        Some(f) => f(filename, handle, len, data),
        None => 0,
    }
}

#[no_mangle]
pub unsafe extern "system" fn GetFileVersionInfoByHandle(
    flags: u32,
    file: *mut c_void,
    data: *mut *mut c_void,
    len: *mut u32,
) -> i32 {
    match real().get_file_version_info_by_handle {
        Some(f) => f(flags, file, data, len),
        None => 0,
    }
}

#[no_mangle]
pub unsafe extern "system" fn GetFileVersionInfoExA(
    flags: u32,
    filename: *const u8,
    handle: u32,
    len: u32,
    data: *mut c_void,
) -> i32 {
    match real().get_file_version_info_ex_a {
        Some(f) => f(flags, filename, handle, len, data),
        None => 0,
    }
}

#[no_mangle]
pub unsafe extern "system" fn GetFileVersionInfoExW(
    flags: u32,
    filename: *const u16,
    handle: u32,
    len: u32,
    data: *mut c_void,
) -> i32 {
    match real().get_file_version_info_ex_w {
        Some(f) => f(flags, filename, handle, len, data),
        None => 0,
    }
}

#[no_mangle]
pub unsafe extern "system" fn GetFileVersionInfoSizeA(
    filename: *const u8,
    handle: *mut u32,
) -> u32 {
    match real().get_file_version_info_size_a {
        Some(f) => f(filename, handle),
        None => 0,
    }
}

#[no_mangle]
pub unsafe extern "system" fn GetFileVersionInfoSizeExA(
    flags: u32,
    filename: *const u8,
    handle: *mut u32,
) -> u32 {
    match real().get_file_version_info_size_ex_a {
        Some(f) => f(flags, filename, handle),
        None => 0,
    }
}

#[no_mangle]
pub unsafe extern "system" fn GetFileVersionInfoSizeExW(
    flags: u32,
    filename: *const u16,
    handle: *mut u32,
) -> u32 {
    match real().get_file_version_info_size_ex_w {
        Some(f) => f(flags, filename, handle),
        None => 0,
    }
}

#[no_mangle]
pub unsafe extern "system" fn GetFileVersionInfoSizeW(
    filename: *const u16,
    handle: *mut u32,
) -> u32 {
    match real().get_file_version_info_size_w {
        Some(f) => f(filename, handle),
        None => 0,
    }
}

#[no_mangle]
pub unsafe extern "system" fn GetFileVersionInfoW(
    filename: *const u16,
    handle: u32,
    len: u32,
    data: *mut c_void,
) -> i32 {
    match real().get_file_version_info_w {
        Some(f) => f(filename, handle, len, data),
        None => 0,
    }
}

#[no_mangle]
pub unsafe extern "system" fn VerFindFileA(
    flags: u32,
    file_name: *const u8,
    win_dir: *const u8,
    app_dir: *const u8,
    cur_dir: *mut u8,
    cur_dir_len: *mut u32,
    dest_dir: *mut u8,
    dest_dir_len: *mut u32,
) -> u32 {
    match real().ver_find_file_a {
        Some(f) => f(flags, file_name, win_dir, app_dir, cur_dir, cur_dir_len, dest_dir, dest_dir_len),
        None => 0,
    }
}

#[no_mangle]
pub unsafe extern "system" fn VerFindFileW(
    flags: u32,
    file_name: *const u16,
    win_dir: *const u16,
    app_dir: *const u16,
    cur_dir: *mut u16,
    cur_dir_len: *mut u32,
    dest_dir: *mut u16,
    dest_dir_len: *mut u32,
) -> u32 {
    match real().ver_find_file_w {
        Some(f) => f(flags, file_name, win_dir, app_dir, cur_dir, cur_dir_len, dest_dir, dest_dir_len),
        None => 0,
    }
}

#[no_mangle]
pub unsafe extern "system" fn VerInstallFileA(
    flags: u32,
    src_file: *const u8,
    dest_file: *const u8,
    src_dir: *const u8,
    dest_dir: *const u8,
    cur_dir: *const u8,
    tmp_file: *mut u8,
    tmp_file_len: *mut u32,
) -> u32 {
    match real().ver_install_file_a {
        Some(f) => f(flags, src_file, dest_file, src_dir, dest_dir, cur_dir, tmp_file, tmp_file_len),
        None => 0,
    }
}

#[no_mangle]
pub unsafe extern "system" fn VerInstallFileW(
    flags: u32,
    src_file: *const u16,
    dest_file: *const u16,
    src_dir: *const u16,
    dest_dir: *const u16,
    cur_dir: *const u16,
    tmp_file: *mut u16,
    tmp_file_len: *mut u32,
) -> u32 {
    match real().ver_install_file_w {
        Some(f) => f(flags, src_file, dest_file, src_dir, dest_dir, cur_dir, tmp_file, tmp_file_len),
        None => 0,
    }
}

#[no_mangle]
pub unsafe extern "system" fn VerLanguageNameA(lang: u32, buf: *mut u8, size: u32) -> u32 {
    match real().ver_language_name_a {
        Some(f) => f(lang, buf, size),
        None => 0,
    }
}

#[no_mangle]
pub unsafe extern "system" fn VerLanguageNameW(lang: u32, buf: *mut u16, size: u32) -> u32 {
    match real().ver_language_name_w {
        Some(f) => f(lang, buf, size),
        None => 0,
    }
}

#[no_mangle]
pub unsafe extern "system" fn VerQueryValueA(
    block: *const c_void,
    sub_block: *const u8,
    buffer: *mut *mut c_void,
    len: *mut u32,
) -> i32 {
    match real().ver_query_value_a {
        Some(f) => f(block, sub_block, buffer, len),
        None => 0,
    }
}

#[no_mangle]
pub unsafe extern "system" fn VerQueryValueW(
    block: *const c_void,
    sub_block: *const u16,
    buffer: *mut *mut c_void,
    len: *mut u32,
) -> i32 {
    match real().ver_query_value_w {
        Some(f) => f(block, sub_block, buffer, len),
        None => 0,
    }
}
