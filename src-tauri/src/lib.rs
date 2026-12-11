use serde::Serialize;
use std::collections::hash_map::RandomState;
use std::fs::{self, OpenOptions};
use std::hash::{BuildHasher, Hasher};
use std::io::{Read, Seek, SeekFrom, Write};
use std::net::{TcpStream, ToSocketAddrs};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::{Mutex, MutexGuard};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};
use tauri::{AppHandle, Manager, RunEvent, WindowEvent};

const SIDECAR_NAME: &str = "forming_grinder_cad_sidecar";
const APP_DIRECTORY_NAME: &str = "FormingGrinderCAD";
const SIDECAR_LOG_MAX_BYTES: u64 = 2 * 1024 * 1024;
const SHUTDOWN_TOKEN_HEADER: &str = "X-CAD-Shutdown-Token";

#[derive(Default)]
struct EngineState {
    child: Option<Child>,
    port: Option<u16>,
    shutdown_token: Option<String>,
    error: Option<String>,
}

struct RunningProcess {
    child: Child,
    port: Option<u16>,
    shutdown_token: Option<String>,
}

#[derive(Clone, Serialize)]
#[serde(rename_all = "camelCase")]
struct EngineStatus {
    running: bool,
    api_base_url: Option<String>,
    error: Option<String>,
}

impl EngineState {
    fn public_status(&mut self) -> EngineStatus {
        let running = self
            .child
            .as_mut()
            .is_some_and(|child| child.try_wait().ok().flatten().is_none());
        if !running && self.child.is_some() && self.error.is_none() {
            self.error = Some("本地 CAD 引擎已异常退出，可在设置页重新启动。".into());
        }
        EngineStatus {
            running,
            api_base_url: self.port.map(|port| format!("http://127.0.0.1:{port}")),
            error: self.error.clone(),
        }
    }

    fn take_running(&mut self) -> Option<RunningProcess> {
        let child = self.child.take();
        let port = self.port.take();
        let shutdown_token = self.shutdown_token.take();
        child.map(|child| RunningProcess {
            child,
            port,
            shutdown_token,
        })
    }
}

fn lock_engine(state: &Mutex<EngineState>) -> MutexGuard<'_, EngineState> {
    state
        .lock()
        .unwrap_or_else(|poisoned| poisoned.into_inner())
}

fn kill_and_wait(child: &mut Child) {
    if child.try_wait().ok().flatten().is_none() {
        let _ = child.kill();
    }
    let _ = child.wait();
}

fn stop_running_process(running: Option<RunningProcess>) {
    let Some(mut running) = running else {
        return;
    };
    if let Some(port) = running.port {
        let mut extra_headers: Vec<(&str, &str)> = Vec::new();
        if let Some(token) = running.shutdown_token.as_deref() {
            extra_headers.push((SHUTDOWN_TOKEN_HEADER, token));
        }
        let _ = http_request_with_headers(port, "POST", "/api/desktop/shutdown", &extra_headers);
        let deadline = Instant::now() + Duration::from_secs(5);
        while Instant::now() < deadline {
            if running.child.try_wait().ok().flatten().is_some() {
                break;
            }
            std::thread::sleep(Duration::from_millis(100));
        }
    }
    kill_and_wait(&mut running.child);
}

#[tauri::command]
fn engine_status(state: tauri::State<'_, Mutex<EngineState>>) -> EngineStatus {
    lock_engine(&state).public_status()
}

#[tauri::command]
fn restart_engine(
    app: AppHandle,
    state: tauri::State<'_, Mutex<EngineState>>,
) -> Result<EngineStatus, String> {
    let previous = {
        let mut engine = lock_engine(&state);
        engine.error = None;
        engine.take_running()
    };
    stop_running_process(previous);

    let started = start_engine(&app);
    match started {
        Ok(new_engine) => {
            let (status, displaced) = {
                let mut engine = lock_engine(&state);
                let displaced = engine.take_running();
                *engine = new_engine;
                (engine.public_status(), displaced)
            };
            stop_running_process(displaced);
            Ok(status)
        }
        Err(error) => {
            let mut engine = lock_engine(&state);
            engine.error = Some(error.clone());
            Err(error)
        }
    }
}

#[tauri::command]
fn prepare_for_update(state: tauri::State<'_, Mutex<EngineState>>) -> Result<(), String> {
    let running = {
        let mut engine = lock_engine(&state);
        engine.take_running()
    };
    stop_running_process(running);
    Ok(())
}

fn sidecar_path(app: &AppHandle) -> Result<PathBuf, String> {
    let executable = if cfg!(target_os = "windows") {
        format!("{SIDECAR_NAME}.exe")
    } else {
        SIDECAR_NAME.to_string()
    };
    let resource = app
        .path()
        .resource_dir()
        .map_err(|error| format!("无法定位应用资源目录：{error}"))?
        .join("sidecar")
        .join(&executable);
    if resource.is_file() {
        return Ok(resource);
    }
    let development = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../dist/forming_grinder_cad_sidecar")
        .join(executable);
    if development.is_file() {
        return Ok(development);
    }
    Err("未找到 Python CAD sidecar，请先运行 PyInstaller 构建。".into())
}

fn sidecar_log_path(app: &AppHandle) -> PathBuf {
    if let Ok(root) = std::env::var("CAD_APP_DATA_ROOT") {
        if !root.trim().is_empty() {
            return PathBuf::from(root).join("logs").join("sidecar.log");
        }
    }
    #[cfg(target_os = "windows")]
    if let Ok(local_app_data) = std::env::var("LOCALAPPDATA") {
        if !local_app_data.trim().is_empty() {
            return PathBuf::from(local_app_data)
                .join(APP_DIRECTORY_NAME)
                .join("logs")
                .join("sidecar.log");
        }
    }
    #[cfg(target_os = "macos")]
    if let Ok(home) = std::env::var("HOME") {
        if !home.trim().is_empty() {
            return PathBuf::from(home)
                .join("Library")
                .join("Application Support")
                .join(APP_DIRECTORY_NAME)
                .join("logs")
                .join("sidecar.log");
        }
    }
    #[cfg(all(not(target_os = "windows"), not(target_os = "macos")))]
    {
        if let Ok(xdg) = std::env::var("XDG_DATA_HOME") {
            if !xdg.trim().is_empty() {
                return PathBuf::from(xdg)
                    .join(APP_DIRECTORY_NAME)
                    .join("logs")
                    .join("sidecar.log");
            }
        }
        if let Ok(home) = std::env::var("HOME") {
            if !home.trim().is_empty() {
                return PathBuf::from(home)
                    .join(".local")
                    .join("share")
                    .join(APP_DIRECTORY_NAME)
                    .join("logs")
                    .join("sidecar.log");
            }
        }
    }
    if let Ok(log_dir) = app.path().app_log_dir() {
        return log_dir.join("sidecar.log");
    }
    std::env::temp_dir()
        .join(APP_DIRECTORY_NAME)
        .join("logs")
        .join("sidecar.log")
}

fn open_rotating_log_file(log_path: &Path) -> Option<(fs::File, u64)> {
    if let Some(parent) = log_path.parent() {
        fs::create_dir_all(parent).ok()?;
    }
    if let Ok(metadata) = fs::metadata(log_path) {
        if metadata.len() >= SIDECAR_LOG_MAX_BYTES {
            let rotated = log_path.with_extension("log.1");
            let _ = fs::remove_file(&rotated);
            let _ = fs::rename(log_path, &rotated);
        }
    }
    let file = OpenOptions::new()
        .create(true)
        .append(true)
        .open(log_path)
        .ok()?;
    let offset = file.metadata().map(|meta| meta.len()).unwrap_or(0);
    Some((file, offset))
}

fn read_log_tail(log_path: &Path, start_offset: u64) -> Option<String> {
    let mut file = fs::File::open(log_path).ok()?;
    let length = file.metadata().ok()?.len();
    let seek_pos = if length >= start_offset {
        start_offset
    } else {
        0
    };
    let read_start = seek_pos.max(length.saturating_sub(8192));
    file.seek(SeekFrom::Start(read_start)).ok()?;
    let mut buffer = Vec::new();
    file.read_to_end(&mut buffer).ok()?;
    let text = String::from_utf8_lossy(&buffer);
    let lines: Vec<&str> = text
        .lines()
        .map(str::trim)
        .filter(|line| !line.is_empty())
        .collect();
    if lines.is_empty() {
        return None;
    }
    let tail_lines = &lines[lines.len().saturating_sub(6)..];
    let joined = tail_lines.join(" | ");
    let max_chars = 500;
    let char_count = joined.chars().count();
    let summary = if char_count > max_chars {
        joined
            .chars()
            .skip(char_count - max_chars)
            .collect::<String>()
    } else {
        joined
    };
    if summary.is_empty() {
        None
    } else {
        Some(summary)
    }
}

fn format_startup_error(base: &str, log_path: &Path, log_offset: u64) -> String {
    match read_log_tail(log_path, log_offset) {
        Some(tail) => format!("{base}（日志摘要：{tail}）"),
        None => base.to_string(),
    }
}

fn generate_shutdown_token() -> String {
    let pid = std::process::id();
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_nanos();
    let mut token = String::with_capacity(64);
    for round in 0u64..4 {
        let state = RandomState::new();
        let mut hasher = state.build_hasher();
        hasher.write_u32(pid);
        hasher.write_u128(nanos);
        hasher.write_u64(round);
        token.push_str(&format!("{:016x}", hasher.finish()));
    }
    token
}

fn start_engine(app: &AppHandle) -> Result<EngineState, String> {
    let executable = sidecar_path(app)?;
    let log_path = sidecar_log_path(app);
    let (stdout_stdio, stderr_stdio, log_offset) = match open_rotating_log_file(&log_path) {
        Some((stdout_file, offset)) => match stdout_file.try_clone() {
            Ok(stderr_file) => (Stdio::from(stdout_file), Stdio::from(stderr_file), offset),
            Err(_) => (Stdio::from(stdout_file), Stdio::null(), offset),
        },
        None => (Stdio::null(), Stdio::null(), 0),
    };

    let nonce = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_nanos();
    let status_file = std::env::temp_dir().join(format!(
        "forming-grinder-cad-{}-{nonce}.json",
        std::process::id()
    ));
    let _ = fs::remove_file(&status_file);
    let shutdown_token = generate_shutdown_token();

    let mut command = Command::new(&executable);
    command
        .arg("--port")
        .arg("0")
        .arg("--status-file")
        .arg(&status_file)
        .env("CAD_DESKTOP_MODE", "1")
        .env("CAD_DESKTOP_SHUTDOWN_TOKEN", &shutdown_token)
        .stdin(Stdio::null())
        .stdout(stdout_stdio)
        .stderr(stderr_stdio);
    #[cfg(target_os = "windows")]
    {
        use std::os::windows::process::CommandExt;
        command.creation_flags(0x08000000);
    }
    let mut child = command
        .spawn()
        .map_err(|_| "Python CAD sidecar 无法启动。".to_string())?;

    let deadline = Instant::now() + Duration::from_secs(60);
    while !status_file.is_file() && Instant::now() < deadline {
        if let Ok(Some(exit_status)) = child.try_wait() {
            let _ = fs::remove_file(&status_file);
            return Err(format_startup_error(
                &format!("Python CAD sidecar 在启动前异常退出（{exit_status}）。"),
                &log_path,
                log_offset,
            ));
        }
        std::thread::sleep(Duration::from_millis(100));
    }

    let status = match fs::read_to_string(&status_file) {
        Ok(content) => {
            let _ = fs::remove_file(&status_file);
            content
        }
        Err(_) => {
            let _ = fs::remove_file(&status_file);
            kill_and_wait(&mut child);
            return Err(format_startup_error(
                "sidecar 未返回端口状态文件。",
                &log_path,
                log_offset,
            ));
        }
    };

    let payload: serde_json::Value = match serde_json::from_str(&status) {
        Ok(parsed) => parsed,
        Err(_) => {
            kill_and_wait(&mut child);
            return Err(format_startup_error(
                "sidecar 未返回有效的启动协议。",
                &log_path,
                log_offset,
            ));
        }
    };

    let port = match payload
        .get("port")
        .and_then(|value| value.as_u64())
        .and_then(|value| u16::try_from(value).ok())
    {
        Some(port) => port,
        None => {
            kill_and_wait(&mut child);
            return Err(format_startup_error(
                "sidecar 未返回有效端口。",
                &log_path,
                log_offset,
            ));
        }
    };

    if let Err(error) = wait_for_health(&mut child, port, Duration::from_secs(60)) {
        kill_and_wait(&mut child);
        return Err(format_startup_error(&error, &log_path, log_offset));
    }
    Ok(EngineState {
        child: Some(child),
        port: Some(port),
        shutdown_token: Some(shutdown_token),
        error: None,
    })
}

fn wait_for_health(child: &mut Child, port: u16, timeout: Duration) -> Result<(), String> {
    let deadline = Instant::now() + timeout;
    while Instant::now() < deadline {
        if let Ok(Some(exit_status)) = child.try_wait() {
            return Err(format!(
                "Python CAD sidecar 在健康检查前异常退出（{exit_status}）。"
            ));
        }
        if health_check(port) {
            return Ok(());
        }
        std::thread::sleep(Duration::from_millis(100));
    }
    Err("Python CAD sidecar 启动超时，/api/health 未就绪。".into())
}

fn health_check(port: u16) -> bool {
    http_request_with_headers(port, "GET", "/api/health", &[]).is_some_and(|response| {
        response.starts_with("HTTP/1.1 200")
            && (response.contains("\"status\":\"ok\"") || response.contains("\"status\": \"ok\""))
    })
}

fn http_request_with_headers(
    port: u16,
    method: &str,
    path: &str,
    extra_headers: &[(&str, &str)],
) -> Option<String> {
    let address = ("127.0.0.1", port)
        .to_socket_addrs()
        .ok()
        .and_then(|mut addresses| addresses.next());
    let address = address?;
    let Ok(mut stream) = TcpStream::connect_timeout(&address, Duration::from_millis(300)) else {
        return None;
    };
    let _ = stream.set_read_timeout(Some(Duration::from_millis(500)));
    let _ = stream.set_write_timeout(Some(Duration::from_millis(500)));
    let mut request = format!(
        "{method} {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nContent-Length: 0\r\nConnection: close\r\n"
    );
    for (name, value) in extra_headers {
        request.push_str(&format!("{name}: {value}\r\n"));
    }
    request.push_str("\r\n");
    stream.write_all(request.as_bytes()).ok()?;
    let mut response = String::new();
    stream.read_to_string(&mut response).ok()?;
    Some(response)
}

pub fn run() {
    let builder = tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, _, _| {
            if let Some(window) = app.get_webview_window("main") {
                let _ = window.show();
                let _ = window.set_focus();
            }
        }))
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_fs::init())
        .plugin(tauri_plugin_process::init())
        .plugin(tauri_plugin_updater::Builder::new().build())
        .manage(Mutex::new(EngineState::default()))
        .invoke_handler(tauri::generate_handler![
            engine_status,
            restart_engine,
            prepare_for_update
        ])
        .setup(|app| {
            let engine = start_engine(app.handle());
            let state = app.state::<Mutex<EngineState>>();
            let mut current = lock_engine(&state);
            match engine {
                Ok(started) => *current = started,
                Err(error) => current.error = Some(error),
            }
            Ok(())
        });

    let app = builder
        .build(tauri::generate_context!())
        .expect("failed to build desktop application");
    app.run(|handle, event| match event {
        RunEvent::Exit | RunEvent::ExitRequested { .. } => {
            let running = {
                let state = handle.state::<Mutex<EngineState>>();
                let mut engine = lock_engine(&state);
                engine.take_running()
            };
            stop_running_process(running);
        }
        RunEvent::WindowEvent {
            event: WindowEvent::Destroyed,
            ..
        } => {
            if handle.webview_windows().is_empty() {
                let running = {
                    let state = handle.state::<Mutex<EngineState>>();
                    let mut engine = lock_engine(&state);
                    engine.take_running()
                };
                stop_running_process(running);
            }
        }
        _ => {}
    });
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::Arc;

    #[test]
    fn shutdown_token_is_64_hex_chars_and_unique() {
        let first = generate_shutdown_token();
        let second = generate_shutdown_token();
        assert_eq!(first.len(), 64);
        assert!(first.chars().all(|ch| ch.is_ascii_hexdigit()));
        assert_ne!(first, second);
    }

    #[test]
    fn lock_engine_recovers_from_poisoned_mutex() {
        let state = Arc::new(Mutex::new(EngineState {
            child: None,
            port: Some(12345),
            shutdown_token: None,
            error: Some("previous error".into()),
        }));
        let cloned = Arc::clone(&state);
        let _ = std::thread::spawn(move || {
            let _guard = cloned.lock().unwrap();
            panic!("intentional poison");
        })
        .join();
        assert!(state.is_poisoned());
        let mut guard = lock_engine(&state);
        let status = guard.public_status();
        assert!(!status.running);
        assert_eq!(status.api_base_url.as_deref(), Some("http://127.0.0.1:12345"));
    }

    #[test]
    fn rotating_log_file_rotates_and_reads_tail_from_offset() {
        let base = std::env::temp_dir().join(format!(
            "cad-sidecar-log-test-{}-{}",
            std::process::id(),
            generate_shutdown_token()
        ));
        let log_path = base.join("logs").join("sidecar.log");
        let (mut first_file, offset_0) = open_rotating_log_file(&log_path).expect("open log");
        assert_eq!(offset_0, 0);
        writeln!(first_file, "old launch line").unwrap();
        drop(first_file);

        let (mut second_file, offset_1) = open_rotating_log_file(&log_path).expect("reopen log");
        assert!(offset_1 > 0);
        writeln!(second_file, "ImportError: missing dependency").unwrap();
        drop(second_file);

        let tail = read_log_tail(&log_path, offset_1).expect("tail present");
        assert!(tail.contains("ImportError: missing dependency"));
        assert!(!tail.contains("old launch line"));

        // Force rotation by exceeding SIDECAR_LOG_MAX_BYTES.
        fs::write(&log_path, vec![b'x'; (SIDECAR_LOG_MAX_BYTES + 16) as usize]).unwrap();
        let (_rotated_file, rotated_offset) =
            open_rotating_log_file(&log_path).expect("rotate log");
        assert_eq!(rotated_offset, 0);
        assert!(log_path.with_extension("log.1").is_file());

        let _ = fs::remove_dir_all(&base);
    }
}
