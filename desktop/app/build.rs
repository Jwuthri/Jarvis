fn main() {
    // Only these commands exist, and each needs its permission in capabilities/: the web view can call
    // nothing else of the core.
    let manifest = tauri_build::AppManifest::new().commands(&[
        "act",
        "ready",
        "save_key",
        "remove_key",
        "microphones",
        "set_microphone",
        "choices",
        "set_echo_guard",
        "set_control_mode",
    ]);
    tauri_build::try_build(tauri_build::Attributes::new().app_manifest(manifest))
        .expect("tauri build step");
}
