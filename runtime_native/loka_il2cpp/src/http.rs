use std::ffi::c_void;
use std::ptr;
use windows_sys::Win32::Networking::WinHttp::{
    WinHttpAddRequestHeaders, WinHttpCloseHandle, WinHttpConnect, WinHttpCrackUrl, WinHttpOpen,
    WinHttpOpenRequest, WinHttpQueryDataAvailable, WinHttpReadData, WinHttpReceiveResponse,
    WinHttpSendRequest, WinHttpSetTimeouts, URL_COMPONENTS, WINHTTP_ACCESS_TYPE_DEFAULT_PROXY,
    WINHTTP_ADDREQ_FLAG_ADD, WINHTTP_ADDREQ_FLAG_REPLACE, WINHTTP_FLAG_SECURE,
};

const INTERNET_SCHEME_HTTPS: i32 = 2;

struct Handle(*mut c_void);
impl Drop for Handle {
    fn drop(&mut self) {
        if !self.0.is_null() {
            unsafe {
                WinHttpCloseHandle(self.0);
            }
        }
    }
}

fn to_wide(s: &str) -> Vec<u16> {
    s.encode_utf16().chain(std::iter::once(0)).collect()
}

pub fn url_encode(input: &str) -> String {
    let mut out = String::with_capacity(input.len() * 3);
    for b in input.bytes() {
        match b {
            b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'-' | b'_' | b'.' | b'~' => {
                out.push(b as char);
            }
            _ => {
                use std::fmt::Write as _;
                let _ = write!(out, "%{b:02X}");
            }
        }
    }
    out
}

fn http_request(
    method: &str,
    url: &str,
    headers: Option<&str>,
    body: Option<&[u8]>,
    timeout_ms: i32,
) -> Result<String, String> {
    let wide_url = to_wide(url);
    let mut host_buf = [0u16; 256];
    let mut path_buf = [0u16; 4096];
    let mut extra_buf = [0u16; 4096];

    let mut comps: URL_COMPONENTS = unsafe { std::mem::zeroed() };
    comps.dwStructSize = std::mem::size_of::<URL_COMPONENTS>() as u32;
    comps.lpszHostName = host_buf.as_mut_ptr();
    comps.dwHostNameLength = host_buf.len() as u32;
    comps.lpszUrlPath = path_buf.as_mut_ptr();
    comps.dwUrlPathLength = path_buf.len() as u32;
    comps.lpszExtraInfo = extra_buf.as_mut_ptr();
    comps.dwExtraInfoLength = extra_buf.len() as u32;

    let ok = unsafe { WinHttpCrackUrl(wide_url.as_ptr(), (wide_url.len() - 1) as u32, 0, &mut comps) };
    if ok == 0 {
        return Err("WinHttpCrackUrl failed".to_string());
    }

    let mut target_w: Vec<u16> = path_buf[..comps.dwUrlPathLength as usize].to_vec();
    if comps.dwExtraInfoLength > 0 {
        target_w.extend_from_slice(&extra_buf[..comps.dwExtraInfoLength as usize]);
    }
    if target_w.is_empty() {
        target_w.push(b'/' as u16);
    }
    target_w.push(0);

    let mut host_w = host_buf[..comps.dwHostNameLength as usize].to_vec();
    host_w.push(0);

    let ua = to_wide("Mozilla/5.0");
    let session = Handle(unsafe {
        WinHttpOpen(
            ua.as_ptr(),
            WINHTTP_ACCESS_TYPE_DEFAULT_PROXY,
            ptr::null(),
            ptr::null(),
            0,
        )
    });
    if session.0.is_null() {
        return Err("WinHttpOpen failed".to_string());
    }
    unsafe {
        WinHttpSetTimeouts(session.0, timeout_ms, timeout_ms, timeout_ms, timeout_ms);
    }

    let connect = Handle(unsafe { WinHttpConnect(session.0, host_w.as_ptr(), comps.nPort, 0) });
    if connect.0.is_null() {
        return Err("WinHttpConnect failed".to_string());
    }

    let method_w = to_wide(method);
    let flags = if comps.nScheme == INTERNET_SCHEME_HTTPS {
        WINHTTP_FLAG_SECURE
    } else {
        0
    };
    let req = Handle(unsafe {
        WinHttpOpenRequest(
            connect.0,
            method_w.as_ptr(),
            target_w.as_ptr(),
            ptr::null(),
            ptr::null(),
            ptr::null(),
            flags,
        )
    });
    if req.0.is_null() {
        return Err("WinHttpOpenRequest failed".to_string());
    }

    if let Some(hdrs) = headers {
        let hdrs_w = to_wide(hdrs);
        unsafe {
            WinHttpAddRequestHeaders(
                req.0,
                hdrs_w.as_ptr(),
                (hdrs_w.len() - 1) as u32,
                WINHTTP_ADDREQ_FLAG_ADD | WINHTTP_ADDREQ_FLAG_REPLACE,
            );
        }
    }

    let (body_ptr, body_len) = match body {
        Some(b) if !b.is_empty() => (b.as_ptr() as *const c_void, b.len() as u32),
        _ => (ptr::null(), 0),
    };

    let sent = unsafe {
        WinHttpSendRequest(
            req.0,
            ptr::null(),
            0,
            body_ptr as *mut c_void,
            body_len,
            body_len,
            0,
        )
    };
    if sent == 0 {
        return Err("WinHttpSendRequest failed".to_string());
    }

    if unsafe { WinHttpReceiveResponse(req.0, ptr::null_mut()) } == 0 {
        return Err("WinHttpReceiveResponse failed".to_string());
    }

    let mut out = Vec::new();
    loop {
        let mut avail: u32 = 0;
        if unsafe { WinHttpQueryDataAvailable(req.0, &mut avail) } == 0 {
            break;
        }
        if avail == 0 {
            break;
        }
        let mut chunk = vec![0u8; avail as usize];
        let mut read: u32 = 0;
        if unsafe { WinHttpReadData(req.0, chunk.as_mut_ptr() as *mut c_void, avail, &mut read) } == 0 {
            break;
        }
        if read == 0 {
            break;
        }
        out.extend_from_slice(&chunk[..read as usize]);
        if out.len() > 4 * 1024 * 1024 {
            break;
        }
    }

    Ok(String::from_utf8_lossy(&out).into_owned())
}

pub fn try_bridge_translate(
    bridge_url: &str,
    text: &str,
    source_lang: &str,
    target_lang: &str,
    online_fallback: bool,
) -> Option<String> {
    let url = format!("{}/api/runtime/translate", bridge_url.trim_end_matches('/'));
    let payload = serde_json::json!({
        "text": text,
        "source_lang": source_lang,
        "target_lang": target_lang,
        "online_fallback": online_fallback,
    });
    let body = serde_json::to_vec(&payload).ok()?;
    let resp = http_request(
        "POST",
        &url,
        Some("Content-Type: application/json; charset=utf-8\r\n"),
        Some(&body),
        6000,
    )
    .ok()?;
    let parsed: serde_json::Value = serde_json::from_str(&resp).ok()?;
    let translated = parsed.get("translated")?.as_str()?;
    if translated.is_empty() {
        None
    } else {
        Some(translated.to_string())
    }
}

pub fn google_translate(text: &str, source_lang: &str, target_lang: &str) -> Option<String> {
    let url = format!(
        "https://clients5.google.com/translate_a/t?client=dict-chrome-ex&sl={}&tl={}&q={}",
        url_encode(source_lang),
        url_encode(target_lang),
        url_encode(text),
    );
    let resp = http_request("GET", &url, None, None, 15000).ok()?;
    let parsed: serde_json::Value = serde_json::from_str(&resp).ok()?;
    let arr = parsed.as_array()?;
    let first = arr.first()?;
    if let Some(nested) = first.as_array() {
        let s = nested.first()?.as_str()?;
        return if s.is_empty() { None } else { Some(s.to_string()) };
    }
    let s = first.as_str()?;
    if s.is_empty() { None } else { Some(s.to_string()) }
}
