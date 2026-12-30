use serde::{Deserialize, Serialize};
use std::io::{BufRead, BufReader};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::Mutex;
use tauri::{Manager, RunEvent, State};

#[cfg(windows)]
use std::os::windows::process::CommandExt;

#[cfg(windows)]
const CREATE_NO_WINDOW: u32 = 0x0800_0000;

#[derive(Debug, Clone, Serialize)]
pub struct BackendInfo {
    pub url: String,
    pub token: String,
    pub initial_project: String,
}

#[derive(Debug, Deserialize)]
struct ReadyPayload {
    url: String,
    token: String,
}

struct BackendState {
    info: BackendInfo,
    child: Mutex<Option<Child>>,
}

fn find_repo_root() -> Option<PathBuf> {
    if let Ok(raw) = std::env::var("LOKA_REPO_DIR") {
        let p = PathBuf::from(raw);
        if p.join("loka").join("__init__.py").is_file() {
            return Some(p);
        }
    }
    let starts = [std::env::current_dir().ok(), std::env::current_exe().ok()];
    for opt in starts.into_iter().flatten() {
        let mut cur: Option<&Path> = Some(opt.as_path());
        for _ in 0..8 {
            let Some(dir) = cur else { break };
            if dir.join("loka").join("__init__.py").is_file() {
                return Some(dir.to_path_buf());
            }
            cur = dir.parent();
        }
    }
    None
}

fn find_sidecar_exe() -> Option<PathBuf> {
    let exe = std::env::current_exe().ok()?;
    let dir = exe.parent()?;
    #[cfg(windows)]
    let name = "loka-backend.exe";
    #[cfg(not(windows))]
    let name = "loka-backend";
    let candidate = dir.join(name);
    if candidate.is_file() {
        Some(candidate)
    } else {
        None
    }
}

fn default_app_data_dir() -> PathBuf {
    #[cfg(windows)]
    {
        if let Some(local) = std::env::var_os("LOCALAPPDATA") {
            let dir = PathBuf::from(local).join("loka-tl");
            let _ = std::fs::create_dir_all(&dir);
            return dir;
        }
    }
    #[cfg(not(windows))]
    {
        if let Some(xdg) = std::env::var_os("XDG_DATA_HOME") {
            let dir = PathBuf::from(xdg).join("loka-tl");
            let _ = std::fs::create_dir_all(&dir);
            return dir;
        }
        if let Some(home) = std::env::var_os("HOME") {
            let dir = PathBuf::from(home).join(".local").join("share").join("loka-tl");
            let _ = std::fs::create_dir_all(&dir);
            return dir;
        }
    }
    std::env::temp_dir().join("loka-tl")
}

fn spawn_python_backend() -> Result<(BackendInfo, Child), String> {
    let initial_project = std::env::var("LOKA_INITIAL_PROJECT").unwrap_or_default();
    let (mut cmd, backend_label) = if let Some(sidecar) = find_sidecar_exe() {
        let work_dir = default_app_data_dir();
        let mut c = Command::new(&sidecar);
        c.current_dir(&work_dir)
            .args(["serve", "--host", "127.0.0.1", "--port", "0", "--ready-json"]);
        (c, sidecar.display().to_string())
    } else {
        let repo_root = find_repo_root()
            .ok_or_else(|| "Could not locate bundled loka-backend or loka-tl Python package root (loka/__init__.py).".to_string())?;
        let python_exe = std::env::var("LOKA_PYTHON").unwrap_or_else(|_| "python".to_string());
        let mut c = Command::new(&python_exe);
        c.current_dir(&repo_root)
            .args(["-m", "loka", "serve", "--host", "127.0.0.1", "--port", "0", "--ready-json"]);
        (c, python_exe)
    };

    cmd.stdout(Stdio::piped()).stderr(Stdio::null());

    if !initial_project.is_empty() {
        cmd.arg(&initial_project);
    }

    #[cfg(windows)]
    {
        cmd.creation_flags(CREATE_NO_WINDOW);
    }

    let mut child = cmd
        .spawn()
        .map_err(|e| format!("Failed to start Python backend ({backend_label}): {e}"))?;

    let stdout = child
        .stdout
        .take()
        .ok_or_else(|| "Python backend stdout pipe unavailable.".to_string())?;

    let mut reader = BufReader::new(stdout);
    let mut line = String::new();
    let bytes = reader
        .read_line(&mut line)
        .map_err(|e| format!("Failed reading Python backend startup JSON: {e}"))?;
    if bytes == 0 {
        let _ = child.kill();
        return Err("Python backend exited before reporting ready.".to_string());
    }

    let payload: ReadyPayload = serde_json::from_str(line.trim())
        .map_err(|e| format!("Invalid backend ready JSON '{line}': {e}"))?;

    Ok((
        BackendInfo {
            url: payload.url,
            token: payload.token,
            initial_project,
        },
        child,
    ))
}

fn terminate_backend(proc: &mut Child) {
    #[cfg(windows)]
    {
        let pid = proc.id().to_string();
        let mut killer = Command::new("taskkill");
        killer
            .args(["/PID", &pid, "/T", "/F"])
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .creation_flags(CREATE_NO_WINDOW);
        let _ = killer.status();
    }
    let _ = proc.kill();
    let _ = proc.wait();
}

#[tauri::command]
fn get_backend_info(state: State<'_, BackendState>) -> BackendInfo {
    state.info.clone()
}

#[tauri::command]
fn kill_backend(state: State<'_, BackendState>) {
    if let Ok(mut guard) = state.child.lock() {
        if let Some(mut proc) = guard.take() {
            terminate_backend(&mut proc);
        }
    }
}

pub fn run() {
    let (info, child) = match spawn_python_backend() {
        Ok(pair) => pair,
        Err(err) => {
            eprintln!("loka-desktop startup error: {err}");
            std::process::exit(1);
        }
    };

    let app = tauri::Builder::default()
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_updater::Builder::new().build())
        .manage(BackendState {
            info,
            child: Mutex::new(Some(child)),
        })
        .invoke_handler(tauri::generate_handler![get_backend_info, kill_backend])
        .build(tauri::generate_context!())
        .expect("error while building tauri application");

    app.run(|handle, event| {
        if let RunEvent::Exit = event {
            let state: State<'_, BackendState> = handle.state();
            if let Ok(mut guard) = state.child.lock() {
                if let Some(mut proc) = guard.take() {
                    terminate_backend(&mut proc);
                }
            };
        }
    });
}
