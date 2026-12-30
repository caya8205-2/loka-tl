use std::ffi::{c_char, c_void, CStr, CString};
use windows_sys::Win32::Foundation::HMODULE;
use windows_sys::Win32::System::LibraryLoader::GetProcAddress;

pub struct Il2CppApi {
    pub domain_get: unsafe extern "C" fn() -> *mut c_void,
    pub domain_get_assemblies: unsafe extern "C" fn(*mut c_void, *mut usize) -> *const *mut c_void,
    pub assembly_get_image: unsafe extern "C" fn(*mut c_void) -> *const c_void,
    pub class_from_name: unsafe extern "C" fn(*const c_void, *const c_char, *const c_char) -> *mut c_void,
    pub class_get_methods: unsafe extern "C" fn(*mut c_void, *mut *mut c_void) -> *const c_void,
    pub class_get_method_from_name:
        Option<unsafe extern "C" fn(*mut c_void, *const c_char, i32) -> *const c_void>,
    pub method_get_name: unsafe extern "C" fn(*const c_void) -> *const c_char,
    pub method_get_param_count: unsafe extern "C" fn(*const c_void) -> u32,
    pub method_get_param: unsafe extern "C" fn(*const c_void, u32) -> *const c_void,
    pub method_get_flags: Option<unsafe extern "C" fn(*const c_void, *mut u32) -> u32>,
    pub type_get_name: unsafe extern "C" fn(*const c_void) -> *mut c_char,
    pub string_chars: unsafe extern "C" fn(*const c_void) -> *const u16,
    pub string_length: unsafe extern "C" fn(*const c_void) -> i32,
    pub string_new_utf16: Option<unsafe extern "C" fn(*const u16, i32) -> *mut c_void>,
    pub string_new_len: Option<unsafe extern "C" fn(*const c_char, u32) -> *mut c_void>,
    pub free_fn: Option<unsafe extern "C" fn(*mut c_void)>,
    pub get_corlib: Option<unsafe extern "C" fn() -> *const c_void>,
    pub array_length: Option<unsafe extern "C" fn(*const c_void) -> u32>,
    pub array_new: Option<unsafe extern "C" fn(*mut c_void, usize) -> *mut c_void>,
    pub object_get_class: Option<unsafe extern "C" fn(*mut c_void) -> *mut c_void>,
    pub object_get_virtual_method:
        Option<unsafe extern "C" fn(*mut c_void, *const c_void) -> *const c_void>,
    pub runtime_invoke: Option<
        unsafe extern "C" fn(
            *const c_void,
            *mut c_void,
            *mut *mut c_void,
            *mut *mut c_void,
        ) -> *mut c_void,
    >,
    pub object_unbox: Option<unsafe extern "C" fn(*mut c_void) -> *mut c_void>,
    pub gchandle_new_weakref: Option<unsafe extern "C" fn(*mut c_void, u8) -> u32>,
    pub gchandle_get_target: Option<unsafe extern "C" fn(u32) -> *mut c_void>,
    pub gchandle_free: Option<unsafe extern "C" fn(u32)>,
}

unsafe impl Sync for Il2CppApi {}
unsafe impl Send for Il2CppApi {}

unsafe fn proc_opt<T>(module: HMODULE, name: &[u8]) -> Option<T> {
    let ptr = GetProcAddress(module, name.as_ptr())?;
    Some(std::mem::transmute_copy(&ptr))
}

unsafe fn proc_req<T>(module: HMODULE, name: &[u8]) -> Result<T, String> {
    proc_opt(module, name).ok_or_else(|| {
        let s = String::from_utf8_lossy(&name[..name.len().saturating_sub(1)]);
        format!("missing export {s}")
    })
}

impl Il2CppApi {
    pub unsafe fn load(module: HMODULE) -> Result<Self, String> {
        let string_new_utf16 = proc_opt(module, b"il2cpp_string_new_utf16\0");
        let string_new_len = proc_opt(module, b"il2cpp_string_new_len\0");
        if string_new_utf16.is_none() && string_new_len.is_none() {
            return Err("missing both il2cpp_string_new_utf16 and il2cpp_string_new_len".to_string());
        }
        Ok(Self {
            domain_get: proc_req(module, b"il2cpp_domain_get\0")?,
            domain_get_assemblies: proc_req(module, b"il2cpp_domain_get_assemblies\0")?,
            assembly_get_image: proc_req(module, b"il2cpp_assembly_get_image\0")?,
            class_from_name: proc_req(module, b"il2cpp_class_from_name\0")?,
            class_get_methods: proc_req(module, b"il2cpp_class_get_methods\0")?,
            class_get_method_from_name: proc_opt(module, b"il2cpp_class_get_method_from_name\0"),
            method_get_name: proc_req(module, b"il2cpp_method_get_name\0")?,
            method_get_param_count: proc_req(module, b"il2cpp_method_get_param_count\0")?,
            method_get_param: proc_req(module, b"il2cpp_method_get_param\0")?,
            method_get_flags: proc_opt(module, b"il2cpp_method_get_flags\0"),
            type_get_name: proc_req(module, b"il2cpp_type_get_name\0")?,
            string_chars: proc_req(module, b"il2cpp_string_chars\0")?,
            string_length: proc_req(module, b"il2cpp_string_length\0")?,
            string_new_utf16,
            string_new_len,
            free_fn: proc_opt(module, b"il2cpp_free\0"),
            get_corlib: proc_opt(module, b"il2cpp_get_corlib\0"),
            array_length: proc_opt(module, b"il2cpp_array_length\0"),
            array_new: proc_opt(module, b"il2cpp_array_new\0"),
            object_get_class: proc_opt(module, b"il2cpp_object_get_class\0"),
            object_get_virtual_method: proc_opt(module, b"il2cpp_object_get_virtual_method\0"),
            runtime_invoke: proc_opt(module, b"il2cpp_runtime_invoke\0"),
            object_unbox: proc_opt(module, b"il2cpp_object_unbox\0"),
            gchandle_new_weakref: proc_opt(module, b"il2cpp_gchandle_new_weakref\0"),
            gchandle_get_target: proc_opt(module, b"il2cpp_gchandle_get_target\0"),
            gchandle_free: proc_opt(module, b"il2cpp_gchandle_free\0"),
        })
    }

    pub unsafe fn find_class(&self, domain: *mut c_void, ns: &str, name: &str) -> *mut c_void {
        let Ok(c_ns) = CString::new(ns) else { return std::ptr::null_mut() };
        let Ok(c_name) = CString::new(name) else { return std::ptr::null_mut() };
        let mut count: usize = 0;
        let assemblies = (self.domain_get_assemblies)(domain, &mut count);
        if assemblies.is_null() || count == 0 {
            return std::ptr::null_mut();
        }
        let slice = std::slice::from_raw_parts(assemblies, count);
        for &asm in slice {
            if asm.is_null() {
                continue;
            }
            let image = (self.assembly_get_image)(asm);
            if image.is_null() {
                continue;
            }
            let klass = (self.class_from_name)(image, c_ns.as_ptr(), c_name.as_ptr());
            if !klass.is_null() {
                return klass;
            }
        }
        std::ptr::null_mut()
    }

    pub unsafe fn param_type_name(&self, method: *const c_void, index: u32) -> Option<String> {
        let ty = (self.method_get_param)(method, index);
        if ty.is_null() {
            return None;
        }
        let raw = (self.type_get_name)(ty);
        if raw.is_null() {
            return None;
        }
        let s = CStr::from_ptr(raw).to_string_lossy().into_owned();
        if let Some(free) = self.free_fn {
            free(raw as *mut c_void);
        }
        Some(s)
    }

    pub unsafe fn read_string(&self, ptr: *const c_void) -> Option<String> {
        if ptr.is_null() {
            return None;
        }
        let len = (self.string_length)(ptr);
        if len <= 0 || len > 1_000_000 {
            return None;
        }
        let chars = (self.string_chars)(ptr);
        if chars.is_null() {
            return None;
        }
        let slice = std::slice::from_raw_parts(chars, len as usize);
        Some(String::from_utf16_lossy(slice))
    }

    pub unsafe fn make_string(&self, s: &str) -> *mut c_void {
        if let Some(new_u16) = self.string_new_utf16 {
            let units: Vec<u16> = s.encode_utf16().collect();
            return new_u16(units.as_ptr(), units.len() as i32);
        }
        if let Some(new_len) = self.string_new_len {
            let bytes = s.as_bytes();
            return new_len(bytes.as_ptr() as *const c_char, bytes.len() as u32);
        }
        std::ptr::null_mut()
    }

    pub unsafe fn method_pointer(method: *const c_void) -> usize {
        if method.is_null() {
            return 0;
        }
        *(method as *const usize)
    }

    pub unsafe fn is_static_method(&self, method: *const c_void) -> bool {
        if method.is_null() {
            return false;
        }
        let Some(get_flags) = self.method_get_flags else {
            return false;
        };
        const METHOD_ATTRIBUTE_STATIC: u32 = 0x0010;
        (get_flags(method, std::ptr::null_mut()) & METHOD_ATTRIBUTE_STATIC) != 0
    }

    pub unsafe fn byte_array_slice<'a>(&self, arr: *const c_void, max_len: usize) -> Option<&'a [u8]> {
        if arr.is_null() {
            return None;
        }
        let array_length = self.array_length?;
        let len = (array_length)(arr) as usize;
        if len == 0 || len > max_len {
            return None;
        }
        // Standard x64 Il2CppArraySize layout: max_length @ +0x18, vector[0] @ +0x20
        let raw = arr as *const u8;
        let header_len = *(raw.add(0x18) as *const usize);
        if header_len != len {
            return None;
        }
        Some(std::slice::from_raw_parts(raw.add(0x20), len))
    }

    pub unsafe fn invoke_virtual(
        &self,
        obj: *mut c_void,
        base_method: *const c_void,
        params: &mut [*mut c_void],
    ) -> Option<*mut c_void> {
        if obj.is_null() || base_method.is_null() {
            return None;
        }
        let get_vmethod = self.object_get_virtual_method?;
        let invoke = self.runtime_invoke?;
        let vmethod = get_vmethod(obj, base_method);
        if vmethod.is_null() {
            return None;
        }
        let mut exc: *mut c_void = std::ptr::null_mut();
        let params_ptr = if params.is_empty() {
            std::ptr::null_mut()
        } else {
            params.as_mut_ptr()
        };
        let res = invoke(vmethod, obj, params_ptr, &mut exc);
        if !exc.is_null() {
            return None;
        }
        Some(res)
    }

    pub unsafe fn invoke_static(
        &self,
        method: *const c_void,
        params: &mut [*mut c_void],
    ) -> Option<*mut c_void> {
        if method.is_null() {
            return None;
        }
        let invoke = self.runtime_invoke?;
        let mut exc: *mut c_void = std::ptr::null_mut();
        let params_ptr = if params.is_empty() {
            std::ptr::null_mut()
        } else {
            params.as_mut_ptr()
        };
        let res = invoke(method, std::ptr::null_mut(), params_ptr, &mut exc);
        if !exc.is_null() {
            return None;
        }
        Some(res)
    }

    pub unsafe fn unbox_bool(&self, obj: *mut c_void) -> Option<bool> {
        if obj.is_null() {
            return None;
        }
        let unbox = self.object_unbox?;
        let ptr = unbox(obj) as *const u8;
        if ptr.is_null() {
            return None;
        }
        Some(*ptr != 0)
    }

    pub unsafe fn unbox_i32(&self, obj: *mut c_void) -> Option<i32> {
        if obj.is_null() {
            return None;
        }
        let unbox = self.object_unbox?;
        let ptr = unbox(obj) as *const i32;
        if ptr.is_null() {
            return None;
        }
        Some(*ptr)
    }

    pub unsafe fn unbox_i64(&self, obj: *mut c_void) -> Option<i64> {
        if obj.is_null() {
            return None;
        }
        let unbox = self.object_unbox?;
        let ptr = unbox(obj) as *const i64;
        if ptr.is_null() {
            return None;
        }
        Some(*ptr)
    }
}
