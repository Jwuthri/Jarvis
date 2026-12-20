//! Jarvis desktop: one window and a tray item around the Rust core, which runs the brain, talks to it,
//! and owns the microphone, the speaker, the shared window and the camera. The web view only draws the
//! view the core sends and hands the user's actions back through a few commands.

#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod config;
mod platform;
mod runtime;

use std::time::Duration;

use jarvis_core::keys::{self, Provider};
use jarvis_core::state::UserAction;
use runtime::{Core, CoreEvent, CoreSender};
use tauri::menu::{Menu, MenuItem, PredefinedMenuItem};
use tauri::tray::TrayIconBuilder;
use tauri::{AppHandle, Emitter, Manager, RunEvent, State, WindowEvent};
use tauri_plugin_global_shortcut::{GlobalShortcutExt, ShortcutState};
use tokio::sync::{mpsc, oneshot};

/// STOP from anywhere. Chosen to avoid the system's own shortcuts (Force Quit is Cmd+Option+Esc on
/// macOS, Ctrl+Shift+Esc opens the Task Manager on Windows, Ctrl+Alt+Esc is xkill on some Linux desktops).
#[cfg(not(target_os = "linux"))]
const STOP_SHORTCUT: &str = "Control+Alt+Escape";
#[cfg(target_os = "linux")]
const STOP_SHORTCUT: &str = "Control+Alt+Shift+Escape";
/// How long quitting waits for the brain to stop before the app exits anyway (the brain is then killed).
const SHUTDOWN_WAIT: Duration = Duration::from_secs(8);

struct App {
    core: CoreSender,
}

impl App {
    fn send(&self, event: CoreEvent) -> Result<(), String> {
        self.core
            .send(event)
            .map_err(|_| "Jarvis is shutting down.".to_string())
    }
}

/// The window's actions: the state model checks each one against the current state.
#[tauri::command]
fn act(app: State<'_, App>, action: UserAction) -> Result<(), String> {
    app.send(CoreEvent::User(action))
}

/// The window loaded and wants the current view.
#[tauri::command]
fn ready(app: State<'_, App>) -> Result<(), String> {
    app.send(CoreEvent::ViewWanted)
}

/// Store a key. It goes from the entry field to the Keychain once; no command ever returns it.
#[tauri::command]
fn save_key(app: State<'_, App>, provider: Provider, key: String) -> Result<(), String> {
    let key = keys::validate(&key).map_err(str::to_string)?;
    platform::keys::save(provider, &key).map_err(|err| err.0)?;
    app.send(CoreEvent::KeyChanged {
        provider,
        stored: true,
    })
}

#[tauri::command]
fn remove_key(app: State<'_, App>, provider: Provider) -> Result<(), String> {
    platform::keys::remove(provider).map_err(|err| err.0)?;
    app.send(CoreEvent::KeyChanged {
        provider,
        stored: false,
    })
}

#[derive(serde::Serialize)]
struct Microphones {
    devices: Vec<platform::InputDevice>,
    /// The saved choice; None is the system default.
    chosen: Option<String>,
}

/// The microphones the user can pick and the saved choice.
#[tauri::command]
fn microphones(handle: AppHandle) -> Result<Microphones, String> {
    let config_dir = handle
        .path()
        .app_config_dir()
        .map_err(|err| err.to_string())?;
    Ok(Microphones {
        devices: platform::audio::input_devices().map_err(|err| err.0)?,
        chosen: config::load_mic(&config_dir),
    })
}

/// Save the picked microphone (None: system default); a running session switches to it.
#[tauri::command]
fn set_microphone(
    handle: AppHandle,
    app: State<'_, App>,
    uid: Option<String>,
) -> Result<(), String> {
    let config_dir = handle
        .path()
        .app_config_dir()
        .map_err(|err| err.to_string())?;
    config::save_mic(&config_dir, uid.as_deref())?;
    app.send(CoreEvent::MicChanged)
}

#[derive(serde::Serialize)]
struct Choices {
    echo: config::EchoChoice,
    control: config::ControlChoice,
}

/// The saved echo and control choices.
#[tauri::command]
fn choices(handle: AppHandle) -> Result<Choices, String> {
    let config_dir = handle
        .path()
        .app_config_dir()
        .map_err(|err| err.to_string())?;
    Ok(Choices {
        echo: config::load_echo(&config_dir)?,
        control: config::load_control(&config_dir)?,
    })
}

/// Save how Jarvis handles its own echo and restart the brain with it.
#[tauri::command]
async fn set_echo_guard(app: State<'_, App>, choice: config::EchoChoice) -> Result<(), String> {
    let (done, answer) = oneshot::channel();
    app.send(CoreEvent::SetEcho { choice, done })?;
    answer
        .await
        .map_err(|_| "Jarvis is shutting down.".to_string())?
}

/// Save whether Jarvis may use the mouse and keyboard and restart the brain with it; refused while a
/// control job waits or runs.
#[tauri::command]
async fn set_control_mode(
    app: State<'_, App>,
    choice: config::ControlChoice,
) -> Result<(), String> {
    let (done, answer) = oneshot::channel();
    app.send(CoreEvent::SetControl { choice, done })?;
    answer
        .await
        .map_err(|_| "Jarvis is shutting down.".to_string())?
}

struct TauriWindow(AppHandle);

impl runtime::Window for TauriWindow {
    fn view(&self, json: String) {
        if let Err(err) = self.0.emit_to("main", "view", json) {
            eprintln!("the view could not reach the window: {err}");
        }
    }

    fn camera_preview(&self, jpeg: Option<Vec<u8>>) {
        let url = jpeg.map(|jpeg| format!("data:image/jpeg;base64,{}", base64(&jpeg)));
        if let Err(err) = self.0.emit_to("main", "camera", url) {
            eprintln!("the camera preview could not reach the window: {err}");
        }
    }
}

/// Standard base64 with padding, for the camera preview's data URL.
fn base64(bytes: &[u8]) -> String {
    const ALPHABET: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let mut out = String::with_capacity(bytes.len().div_ceil(3) * 4);
    for chunk in bytes.chunks(3) {
        let n = (u32::from(chunk[0]) << 16)
            | (u32::from(*chunk.get(1).unwrap_or(&0)) << 8)
            | u32::from(*chunk.get(2).unwrap_or(&0));
        for i in 0..4 {
            if i <= chunk.len() {
                out.push(ALPHABET[(n >> (18 - 6 * i)) as usize & 63] as char);
            } else {
                out.push('=');
            }
        }
    }
    out
}

fn show_main(app: &AppHandle) {
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.show();
        let _ = window.unminimize();
        let _ = window.set_focus();
    }
}

fn setup(
    app: &mut tauri::App,
    tx: CoreSender,
    rx: mpsc::UnboundedReceiver<CoreEvent>,
) -> Result<(), Box<dyn std::error::Error>> {
    let handle = app.handle().clone();
    let dirs = match (handle.path().app_config_dir(), handle.path().app_log_dir()) {
        (Ok(config_dir), Ok(log_dir)) => Ok((config_dir, log_dir)),
        (Err(err), _) | (_, Err(err)) => {
            Err(format!("The app's folders could not be found: {err}"))
        }
    };
    let core = Core::new(TauriWindow(handle.clone()), tx.clone(), dirs);
    tauri::async_runtime::spawn(core.run(rx));

    // The tray item: the way back to the window, and STOP without it.
    let show = MenuItem::with_id(app, "show", "Show Jarvis", true, None::<&str>)?;
    let stop = MenuItem::with_id(app, "stop", "STOP everything", true, None::<&str>)?;
    let quit = MenuItem::with_id(app, "quit", "Quit Jarvis", true, None::<&str>)?;
    let separator = PredefinedMenuItem::separator(app)?;
    let menu = Menu::with_items(app, &[&show, &stop, &separator, &quit])?;
    let mut tray = TrayIconBuilder::with_id("jarvis")
        .menu(&menu)
        .show_menu_on_left_click(true)
        .tooltip("Jarvis");
    if let Some(icon) = app.default_window_icon() {
        tray = tray.icon(icon.clone());
    }
    let tray_tx = tx.clone();
    tray.on_menu_event(move |app, event| match event.id().as_ref() {
        "show" => show_main(app),
        "stop" => {
            let _ = tray_tx.send(CoreEvent::User(UserAction::Halt {
                reason: "tray".into(),
            }));
        }
        "quit" => app.exit(0),
        _ => {}
    })
    .build(app)?;

    // STOP from anywhere. If the shortcut is taken, the app runs without it and says so.
    let shortcut_tx = tx.clone();
    if let Err(err) =
        app.global_shortcut()
            .on_shortcut(STOP_SHORTCUT, move |_app, _shortcut, event| {
                if event.state == ShortcutState::Pressed {
                    let _ = shortcut_tx.send(CoreEvent::User(UserAction::Halt {
                        reason: "hotkey".into(),
                    }));
                }
            })
    {
        let _ = tx.send(CoreEvent::Notice(format!("The STOP shortcut {STOP_SHORTCUT} could not be registered ({err}). Use the STOP button or the tray menu.")));
    }
    Ok(())
}

/// `jarvis --echo-probe [part of a microphone name]`: measure the echo on this computer, print a table
/// and exit. Plays a test sound; nobody should talk while it runs.
const ECHO_PROBE_FLAG: &str = "--echo-probe";

/// The probe's microphone, when the command line asks for the probe.
fn echo_probe_request(args: &[String]) -> Option<Option<String>> {
    match args {
        [_, flag, rest @ ..] if flag == ECHO_PROBE_FLAG => {
            Some((!rest.is_empty()).then(|| rest.join(" ")))
        }
        _ => None,
    }
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    if let Some(mic) = echo_probe_request(&args) {
        println!(
            "Measuring the echo: a noise plays four times, about 25 s in all. Please stay quiet."
        );
        match platform::audio::echo_probe(mic.as_deref()) {
            Ok(table) => print!("{table}"),
            Err(err) => {
                eprintln!("The echo probe failed: {err}");
                std::process::exit(1);
            }
        }
        return;
    }
    let (tx, rx) = mpsc::unbounded_channel();
    let setup_tx = tx.clone();
    let app = tauri::Builder::default()
        .plugin(tauri_plugin_global_shortcut::Builder::new().build())
        .manage(App { core: tx.clone() })
        .invoke_handler(tauri::generate_handler![
            act,
            ready,
            save_key,
            remove_key,
            microphones,
            set_microphone,
            choices,
            set_echo_guard,
            set_control_mode
        ])
        .setup(move |app| setup(app, setup_tx, rx))
        .on_window_event(|window, event| {
            // Closing the window keeps Jarvis in the tray; Quit in the tray menu (or Cmd+Q) quits.
            if let WindowEvent::CloseRequested { api, .. } = event {
                api.prevent_close();
                let _ = window.hide();
            }
        })
        .build(tauri::generate_context!())
        .expect("the Tauri application could not be built");
    app.run(move |handle, event| match event {
        #[cfg(target_os = "macos")]
        RunEvent::Reopen { .. } => show_main(handle),
        RunEvent::Exit => {
            // Stop the brain (only the child this app started) before the process ends.
            let (done_tx, done_rx) = oneshot::channel();
            if tx.send(CoreEvent::Shutdown(done_tx)).is_ok() {
                let _ = tauri::async_runtime::block_on(async {
                    tokio::time::timeout(SHUTDOWN_WAIT, done_rx).await
                });
            }
        }
        _ => {
            let _ = handle;
        }
    });
}

#[cfg(test)]
mod tests {
    use super::{base64, echo_probe_request};

    #[test]
    fn the_echo_probe_is_asked_for_by_its_flag_with_an_optional_microphone() {
        let args = |list: &[&str]| list.iter().map(|s| s.to_string()).collect::<Vec<_>>();
        assert_eq!(echo_probe_request(&args(&["jarvis"])), None);
        assert_eq!(
            echo_probe_request(&args(&["jarvis", "--echo-probe"])),
            Some(None)
        );
        assert_eq!(
            echo_probe_request(&args(&["jarvis", "--echo-probe", "EMEET", "SmartCam"])),
            Some(Some("EMEET SmartCam".into()))
        );
        assert_eq!(
            echo_probe_request(&args(&["jarvis", "-psn_0_1234"])),
            None,
            "what Finder may pass"
        );
    }

    #[test]
    fn base64_matches_the_standard_alphabet_and_padding() {
        assert_eq!(base64(b""), "");
        assert_eq!(base64(b"f"), "Zg==");
        assert_eq!(base64(b"fo"), "Zm8=");
        assert_eq!(base64(b"foo"), "Zm9v");
        assert_eq!(base64(&[0xff, 0xd8, 0xff]), "/9j/");
    }
}
