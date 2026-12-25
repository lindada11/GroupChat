#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use std::env;
use std::fs::{self, OpenOptions};
use std::io::{Read, Write};
use std::net::{TcpListener, TcpStream};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};

use tauri::{Manager, RunEvent};

#[cfg(target_os = "windows")]
use std::os::windows::process::CommandExt;

#[cfg(target_os = "windows")]
const CREATE_NO_WINDOW: u32 = 0x0800_0000;

fn pick_port() -> u16 {
    if let Ok(listener) = TcpListener::bind(("0.0.0.0", 8770)) {
        if let Ok(addr) = listener.local_addr() {
            return addr.port();
        }
    }
    let listener = TcpListener::bind(("0.0.0.0", 0)).expect("failed to bind local ephemeral port");
    listener.local_addr().expect("local_addr failed").port()
}

fn find_sidecar() -> Option<PathBuf> {
    let exe = env::current_exe().ok()?;
    let dir = exe.parent()?;
    let base_name = if cfg!(target_os = "windows") {
        "groupchat-backend.exe"
    } else {
        "groupchat-backend"
    };
    let direct = dir.join(base_name);
    if direct.is_file() {
        return Some(direct);
    }
    // Development fallback when running via `cargo run` inside src-tauri/target/debug
    if let Ok(entries) = fs::read_dir(dir.join("../../binaries")) {
        for entry in entries.flatten() {
            let p = entry.path();
            if p.is_file()
                && p.file_name()
                    .and_then(|n| n.to_str())
                    .map(|n| n.starts_with("groupchat-backend-"))
                    .unwrap_or(false)
            {
                return Some(p);
            }
        }
    }
    None
}

fn user_home() -> Option<PathBuf> {
    #[cfg(target_os = "windows")]
    {
        env::var_os("USERPROFILE").map(PathBuf::from)
    }
    #[cfg(not(target_os = "windows"))]
    {
        env::var_os("HOME").map(PathBuf::from)
    }
}

fn enriched_path() -> String {
    let existing = env::var("PATH").unwrap_or_default();
    #[cfg(target_os = "windows")]
    {
        return existing;
    }
    #[cfg(not(target_os = "windows"))]
    {
        let mut extra: Vec<String> = vec![
            "/opt/homebrew/bin".into(),
            "/usr/local/bin".into(),
        ];
        if let Some(home) = user_home() {
            for sub in [".local/bin", ".bun/bin", ".cargo/bin"] {
                extra.push(home.join(sub).to_string_lossy().into_owned());
            }
        }
        let parts: Vec<&str> = existing.split(':').filter(|s| !s.is_empty()).collect();
        let mut merged: Vec<String> = Vec::new();
        for dir in extra {
            if !parts.iter().any(|p| *p == dir) {
                merged.push(dir);
            }
        }
        if !existing.is_empty() {
            merged.push(existing);
        }
        merged.join(":")
    }
}

fn backend_log_path() -> PathBuf {
    let base = env::var_os("GROUPCHAT_HOME")
        .map(PathBuf::from)
        .or_else(|| user_home().map(|h| h.join(".groupchat")))
        .unwrap_or_else(env::temp_dir);
    let logs = base.join("logs");
    let _ = fs::create_dir_all(&logs);
    logs.join("desktop-backend.log")
}

fn spawn_backend(port: u16, log_path: &Path) -> Result<Child, String> {
    let sidecar = find_sidecar()
        .ok_or_else(|| "未找到内置后端程序 groupchat-backend，请重新打包或安装应用。".to_string())?;
    let log_file = OpenOptions::new()
        .create(true)
        .write(true)
        .truncate(true)
        .open(log_path)
        .map_err(|e| format!("无法打开后端日志文件：{e}"))?;
    let err_file = log_file
        .try_clone()
        .map_err(|e| format!("无法复制日志句柄：{e}"))?;

    let bind_host = env::var("GROUPCHAT_HOST").unwrap_or_else(|_| "0.0.0.0".to_string());
    let mut cmd = Command::new(&sidecar);
    cmd.args([
        "--host",
        &bind_host,
        "--port",
        &port.to_string(),
        "--watch-stdin",
    ])
    .env("PATH", enriched_path())
    .stdin(Stdio::piped())
    .stdout(Stdio::from(log_file))
    .stderr(Stdio::from(err_file));

    #[cfg(target_os = "windows")]
    cmd.creation_flags(CREATE_NO_WINDOW);

    cmd.spawn()
        .map_err(|e| format!("启动 GroupChat 本地后端失败 ({}): {e}", sidecar.display()))
}

fn backend_is_ready(port: u16) -> bool {
    let addr = format!("127.0.0.1:{port}");
    let Ok(mut stream) = TcpStream::connect_timeout(
        &addr.parse().unwrap(),
        Duration::from_millis(250),
    ) else {
        return false;
    };
    let _ = stream.set_read_timeout(Some(Duration::from_millis(400)));
    let _ = stream.set_write_timeout(Some(Duration::from_millis(400)));
    let req = format!(
        "GET /api/channels HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n"
    );
    if stream.write_all(req.as_bytes()).is_err() {
        return false;
    }
    let mut buf = [0u8; 64];
    match stream.read(&mut buf) {
        Ok(n) if n > 0 => {
            let head = String::from_utf8_lossy(&buf[..n]);
            head.starts_with("HTTP/1.1 200") || head.starts_with("HTTP/1.0 200")
        }
        _ => false,
    }
}

fn read_log_tail(log_path: &Path) -> String {
    match fs::read_to_string(log_path) {
        Ok(text) => {
            let lines: Vec<&str> = text.lines().collect();
            let start = lines.len().saturating_sub(12);
            lines[start..].join("\n")
        }
        Err(_) => String::new(),
    }
}

fn stop_backend(holder: &Arc<Mutex<Option<Child>>>) {
    if let Ok(mut guard) = holder.lock() {
        if let Some(mut child) = guard.take() {
            // Closing stdin triggers the Python watchdog; follow up with kill.
            drop(child.stdin.take());
            let deadline = Instant::now() + Duration::from_millis(600);
            while Instant::now() < deadline {
                if let Ok(Some(_)) = child.try_wait() {
                    return;
                }
                thread::sleep(Duration::from_millis(40));
            }
            let _ = child.kill();
            let _ = child.wait();
        }
    }
}

fn main() {
    let port = pick_port();
    let log_path = backend_log_path();
    let backend: Arc<Mutex<Option<Child>>> = Arc::new(Mutex::new(None));
    let backend_setup = Arc::clone(&backend);
    let backend_exit = Arc::clone(&backend);
    let log_setup = log_path.clone();

    let app = tauri::Builder::default()
        .setup(move |app| {
            let window = app.get_webview_window("main").expect("main window missing");
            match spawn_backend(port, &log_setup) {
                Ok(child) => {
                    *backend_setup.lock().unwrap() = Some(child);
                    let holder = Arc::clone(&backend_setup);
                    let log_file = log_setup.clone();
                    thread::spawn(move || {
                        let deadline = Instant::now() + Duration::from_secs(35);
                        while Instant::now() < deadline {
                            if backend_is_ready(port) {
                                let url = format!("http://127.0.0.1:{port}/");
                                let js = format!(
                                    "window.location.replace({});",
                                    serde_json::to_string(&url).unwrap()
                                );
                                let _ = window.eval(&js);
                                return;
                            }
                            if let Ok(mut guard) = holder.lock() {
                                if let Some(child) = guard.as_mut() {
                                    if let Ok(Some(status)) = child.try_wait() {
                                        let tail = read_log_tail(&log_file);
                                        let msg = format!(
                                            "本地后端提前退出（状态码：{status}）。\n\n{tail}"
                                        );
                                        let js = format!(
                                            "window.__groupchatBootError && window.__groupchatBootError({});",
                                            serde_json::to_string(&msg).unwrap()
                                        );
                                        let _ = window.eval(&js);
                                        return;
                                    }
                                }
                            }
                            thread::sleep(Duration::from_millis(150));
                        }
                        let tail = read_log_tail(&log_file);
                        let msg = format!("等待本地后端启动超时（35s）。\n\n{tail}");
                        let js = format!(
                            "window.__groupchatBootError && window.__groupchatBootError({});",
                            serde_json::to_string(&msg).unwrap()
                        );
                        let _ = window.eval(&js);
                    });
                }
                Err(err) => {
                    let js = format!(
                        "window.__groupchatBootError && window.__groupchatBootError({});",
                        serde_json::to_string(&err).unwrap()
                    );
                    let _ = window.eval(&js);
                }
            }
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("error while building GroupChat desktop application");

    app.run(move |_app_handle, event| {
        if let RunEvent::Exit = event {
            stop_backend(&backend_exit);
        }
    });
}
