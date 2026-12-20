//! Where the brain is and how it is started: `brain.json` in the app's configuration folder, both
//! fields optional.
//!
//! ```json
//! { "repo": "/path/to/Jarvis", "args": ["--write-root", "/path/to/project"] }
//! ```
//!
//! `repo` defaults to the repository this app was built from; `args` are `jarvis serve` options
//! (the app sets `--port` itself, and `--backend openai` when none is given).

use std::path::{Path, PathBuf};

use serde::Deserialize;

pub const FILE_NAME: &str = "brain.json";
/// The UID of the microphone the user picked, alone in a text file next to `brain.json`. No file means
/// the system default.
pub const MIC_FILE: &str = "microphone.txt";
/// Drive mode, "Let Jarvis use the mouse and keyboard": "on" in this file; no file means off.
pub const DRIVE_FILE: &str = "drive-mode.txt";
/// What drive mode adds to the brain's options. The per-job Allow click and the control guards stay.
const DRIVE_ARGS: [&str; 3] = ["--allow-control", "--control-mode", "drive"];

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct BrainConfig {
    pub repo: PathBuf,
    pub args: Vec<String>,
    pub log_path: PathBuf,
}

#[derive(Debug, Default, Deserialize)]
#[serde(deny_unknown_fields)]
struct File {
    repo: Option<PathBuf>,
    #[serde(default)]
    args: Vec<String>,
}

/// The repository this binary was built from: desktop/app/../..
pub fn built_from() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("..").join("..")
}

/// Parse the file's text (None when there is no file) into the repository and the options.
pub fn parse(text: Option<&str>, default_repo: &Path) -> Result<(PathBuf, Vec<String>), String> {
    let file: File = match text {
        None => File::default(),
        Some(text) => {
            serde_json::from_str(text).map_err(|err| format!("{FILE_NAME} is not valid: {err}"))?
        }
    };
    let repo = file.repo.unwrap_or_else(|| default_repo.to_path_buf());
    let repo = repo.canonicalize().map_err(|err| {
        format!(
            "The Jarvis repository was not found at {} ({err}). Set \"repo\" in {FILE_NAME}.",
            repo.display()
        )
    })?;
    if !repo.join("brain").join("jarvis").is_dir() {
        return Err(format!(
            "{} is not the Jarvis repository (it has no brain/jarvis folder). Set \"repo\" in {FILE_NAME}.",
            repo.display()
        ));
    }
    Ok((repo, file.args))
}

/// Read `brain.json` from `config_dir`; the brain's log goes to `log_dir`.
pub fn load(config_dir: &Path, log_dir: &Path) -> Result<BrainConfig, String> {
    let path = config_dir.join(FILE_NAME);
    let text = match std::fs::read_to_string(&path) {
        Ok(text) => Some(text),
        Err(err) if err.kind() == std::io::ErrorKind::NotFound => None,
        Err(err) => return Err(format!("{} could not be read: {err}", path.display())),
    };
    let (repo, args) = parse(text.as_deref(), &built_from())
        .map_err(|err| format!("{err} ({})", path.display()))?;
    let args = with_drive(args, load_drive(config_dir));
    Ok(BrainConfig {
        repo,
        args,
        log_path: log_dir.join("brain.log"),
    })
}

/// The brain's options with drive mode's added when it is on and `brain.json` sets no control options.
pub fn with_drive(mut args: Vec<String>, drive: bool) -> Vec<String> {
    let set_by_hand = args.iter().any(|arg| {
        arg == "--allow-control" || arg == "--control-mode" || arg.starts_with("--control-mode=")
    });
    if drive && !set_by_hand {
        args.extend(DRIVE_ARGS.map(String::from));
    }
    args
}

pub fn load_drive(config_dir: &Path) -> bool {
    std::fs::read_to_string(config_dir.join(DRIVE_FILE)).is_ok_and(|text| text.trim() == "on")
}

pub fn save_drive(config_dir: &Path, on: bool) -> Result<(), String> {
    let path = config_dir.join(DRIVE_FILE);
    let result = if on {
        std::fs::create_dir_all(config_dir).and_then(|()| std::fs::write(&path, "on"))
    } else {
        match std::fs::remove_file(&path) {
            Err(err) if err.kind() == std::io::ErrorKind::NotFound => Ok(()),
            other => other,
        }
    };
    result.map_err(|err| format!("{} could not be saved: {err}", path.display()))
}

/// The saved microphone UID, if any.
pub fn load_mic(config_dir: &Path) -> Option<String> {
    let text = std::fs::read_to_string(config_dir.join(MIC_FILE)).ok()?;
    Some(text.trim().to_string()).filter(|uid| !uid.is_empty())
}

/// Save the microphone UID; None goes back to the system default.
pub fn save_mic(config_dir: &Path, uid: Option<&str>) -> Result<(), String> {
    let path = config_dir.join(MIC_FILE);
    let result = match uid {
        Some(uid) => std::fs::create_dir_all(config_dir).and_then(|()| std::fs::write(&path, uid)),
        None => match std::fs::remove_file(&path) {
            Err(err) if err.kind() == std::io::ErrorKind::NotFound => Ok(()),
            other => other,
        },
    };
    result.map_err(|err| format!("{} could not be saved: {err}", path.display()))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn repo_root() -> PathBuf {
        built_from().canonicalize().unwrap()
    }

    #[test]
    fn no_file_means_the_built_from_repository_and_no_options() {
        let (repo, args) = parse(None, &built_from()).unwrap();
        assert_eq!(repo, repo_root());
        assert!(args.is_empty());
    }

    #[test]
    fn the_file_sets_repo_and_args() {
        let text = format!(
            r#"{{"repo": {:?}, "args": ["--no-memory"]}}"#,
            repo_root().display().to_string()
        );
        let (repo, args) = parse(Some(&text), Path::new("/nonexistent")).unwrap();
        assert_eq!(repo, repo_root());
        assert_eq!(args, vec!["--no-memory"]);
    }

    #[test]
    fn mistakes_are_explained() {
        assert!(
            parse(Some("{"), &built_from())
                .unwrap_err()
                .contains("not valid")
        );
        assert!(
            parse(Some(r#"{"argz": []}"#), &built_from())
                .unwrap_err()
                .contains("not valid"),
            "unknown fields are refused"
        );
        assert!(
            parse(Some(r#"{"repo": "/nonexistent/jarvis"}"#), &built_from())
                .unwrap_err()
                .contains("not found")
        );
        let not_jarvis = std::env::temp_dir();
        let text = format!(r#"{{"repo": {:?}}}"#, not_jarvis.display().to_string());
        assert!(
            parse(Some(&text), &built_from())
                .unwrap_err()
                .contains("no brain/jarvis folder")
        );
    }

    #[test]
    fn the_microphone_choice_round_trips() {
        let dir = std::env::temp_dir().join(format!("jarvis-mic-test-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        assert_eq!(load_mic(&dir), None, "no file: system default");
        save_mic(&dir, Some("AppleUSBAudioEngine:EMEET:1")).unwrap();
        assert_eq!(
            load_mic(&dir).as_deref(),
            Some("AppleUSBAudioEngine:EMEET:1")
        );
        save_mic(&dir, None).unwrap();
        assert_eq!(load_mic(&dir), None);
        save_mic(&dir, None).unwrap();
        std::fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn drive_mode_is_off_by_default_and_round_trips() {
        let dir = std::env::temp_dir().join(format!("jarvis-drive-test-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        assert!(!load_drive(&dir), "off by default");
        save_drive(&dir, true).unwrap();
        assert!(load_drive(&dir));
        save_drive(&dir, false).unwrap();
        assert!(!load_drive(&dir));
        save_drive(&dir, false).unwrap();
        std::fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn drive_mode_adds_the_control_options_unless_brain_json_has_its_own() {
        let args = |list: &[&str]| list.iter().map(|s| s.to_string()).collect::<Vec<_>>();
        assert_eq!(
            with_drive(args(&["--no-memory"]), false),
            args(&["--no-memory"])
        );
        assert_eq!(
            with_drive(args(&["--no-memory"]), true),
            args(&["--no-memory", "--allow-control", "--control-mode", "drive"])
        );
        let own = args(&["--allow-control", "--control-mode=dry-run"]);
        assert_eq!(with_drive(own.clone(), true), own, "brain.json wins");
        let model = args(&["--control-model", "gpt-6.1-terra"]);
        assert_eq!(
            with_drive(model, true),
            args(&[
                "--control-model",
                "gpt-6.1-terra",
                "--allow-control",
                "--control-mode",
                "drive"
            ]),
            "--control-model is not a control option"
        );
    }
}
