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

fn spawn_python_backend() -> Result<(BackendInfo, Child), String> {
    let repo_root = find_repo_root()
        .ok_or_else(|| "Could not locate loka-tl Python package root (loka/__init__.py).".to_string())?;
    let initial_project = std::env::var("LOKA_INITIAL_PROJECT").unwrap_or_default();
    let python_exe = std::env::var("LOKA_PYTHON").unwrap_or_else(|_| "python".to_string());

    let mut cmd = Command::new(&python_exe);
    cmd.current_dir(&repo_root)
        .args(["-m", "loka", "serve", "--host", "127.0.0.1", "--port", "0", "--ready-json"])
        .stdout(Stdio::piped())
        .stderr(Stdio::null());

    if !initial_project.is_empty() {
        cmd.arg(&initial_project);
    }

    #[cfg(windows)]
    {
        cmd.creation_flags(CREATE_NO_WINDOW);
    }

    let mut child = cmd
        .spawn()
        .map_err(|e| format!("Failed to start Python backend ({python_exe}): {e}"))?;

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

#[tauri::command]
fn get_backend_info(state: State<'_, BackendState>) -> BackendInfo {
    state.info.clone()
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
        .manage(BackendState {
            info,
            child: Mutex::new(Some(child)),
        })
        .invoke_handler(tauri::generate_handler![get_backend_info])
        .build(tauri::generate_context!())
        .expect("error while building tauri application");

    app.run(|handle, event| {
        if let RunEvent::Exit = event {
            let state: State<'_, BackendState> = handle.state();
            if let Ok(mut guard) = state.child.lock() {
                if let Some(mut proc) = guard.take() {
                    let _ = proc.kill();
                    let _ = proc.wait();
                }
            };
        }
    });
}
