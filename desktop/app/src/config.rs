//! Where the brain is and how it is started: `brain.json` in the app's configuration folder, both
//! fields optional.
//!
//! ```json
//! { "repo": "/path/to/Jarvis", "args": ["--write-root", "/path/to/project"] }
//! ```
//!
//! `repo` defaults to the repository this app was built from; `args` are `jarvis serve` options
//! (the app sets `--port` itself, and `--backend openai` when none is given).
//!
//! The choices made in the window are kept as one word each in small text files next to `brain.json`
//! (the microphone, how Jarvis handles its own echo, whether it may use the mouse and keyboard). The
//! echo and control choices become brain options, unless `brain.json` sets those options itself.

use std::path::{Path, PathBuf};

use serde::{Deserialize, Serialize};

pub const FILE_NAME: &str = "brain.json";
/// The UID of the microphone the user picked, alone in a text file next to `brain.json`. No file means
/// the system default.
pub const MIC_FILE: &str = "microphone.txt";
/// How Jarvis handles its own voice coming back through the speakers: auto, half-duplex or off.
pub const ECHO_FILE: &str = "echo.txt";
/// Whether Jarvis may use the mouse and keyboard: off, background or drive.
pub const CONTROL_FILE: &str = "control.txt";
/// Written by earlier versions: "on" meant drive mode. Read once and replaced by `CONTROL_FILE`.
const LEGACY_DRIVE_FILE: &str = "drive-mode.txt";
/// "on" in this file turns the voice unit's automatic gain control back on; no file means off.
pub const AGC_FILE: &str = "voice-agc.txt";
/// Brain options that decide control access; when `brain.json` has any of them, the window's control
/// choice adds nothing.
const CONTROL_OPTIONS: [&str; 4] = [
    "--allow-control",
    "--no-control",
    "--control-mode",
    "--control-approval",
];

/// How the brain treats microphone sound while Jarvis speaks (`--echo-guard`).
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "kebab-case")]
pub enum EchoChoice {
    /// Speakers: the brain passes the microphone only when it is clearly louder than the echo of what
    /// Jarvis plays, so the user can still talk over Jarvis.
    #[default]
    Auto,
    /// Speakers, no talking over Jarvis: the brain does not listen while Jarvis speaks.
    HalfDuplex,
    /// A headset: nothing comes back, so nothing is filtered.
    Off,
}

impl EchoChoice {
    const ALL: [EchoChoice; 3] = [EchoChoice::Auto, EchoChoice::HalfDuplex, EchoChoice::Off];

    pub fn name(self) -> &'static str {
        match self {
            EchoChoice::Auto => "auto",
            EchoChoice::HalfDuplex => "half-duplex",
            EchoChoice::Off => "off",
        }
    }

    fn args(self) -> Vec<String> {
        vec!["--echo-guard".into(), self.name().into()]
    }
}

/// Whether Jarvis may use the mouse and keyboard, and how.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "kebab-case")]
pub enum ControlChoice {
    /// No mouse-and-keyboard jobs, whatever the brain's own settings say.
    #[default]
    Off,
    /// Jarvis works in one app with its own cursor; the user's mouse stays free. "Allow for this
    /// session" is offered once per app.
    Background,
    /// Jarvis uses the real mouse and keyboard; every job asks.
    Drive,
}

impl ControlChoice {
    const ALL: [ControlChoice; 3] = [
        ControlChoice::Off,
        ControlChoice::Background,
        ControlChoice::Drive,
    ];

    pub fn name(self) -> &'static str {
        match self {
            ControlChoice::Off => "off",
            ControlChoice::Background => "background",
            ControlChoice::Drive => "drive",
        }
    }

    fn args(self) -> Vec<String> {
        let args: &[&str] = match self {
            ControlChoice::Off => &["--no-control"],
            ControlChoice::Background => &[
                "--allow-control",
                "--control-mode",
                "background",
                "--control-approval",
                "session",
            ],
            ControlChoice::Drive => &["--allow-control", "--control-mode", "drive"],
        };
        args.iter().map(|arg| arg.to_string()).collect()
    }
}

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
    let args = brain_args(args, load_echo(config_dir)?, load_control(config_dir)?);
    Ok(BrainConfig {
        repo,
        args,
        log_path: log_dir.join("brain.log"),
    })
}

/// The options from `brain.json` with the window's echo and control choices added, each only when
/// `brain.json` does not set that option itself.
pub fn brain_args(mut args: Vec<String>, echo: EchoChoice, control: ControlChoice) -> Vec<String> {
    if !has_option(&args, &["--echo-guard"]) {
        args.extend(echo.args());
    }
    if !has_option(&args, &CONTROL_OPTIONS) {
        args.extend(control.args());
    }
    args
}

/// Whether `args` hold one of `names`, as `--name value` or `--name=value`.
fn has_option(args: &[String], names: &[&str]) -> bool {
    args.iter().any(|arg| {
        names.iter().any(|name| {
            arg == name
                || arg
                    .strip_prefix(name)
                    .is_some_and(|rest| rest.starts_with('='))
        })
    })
}

pub fn load_echo(config_dir: &Path) -> Result<EchoChoice, String> {
    match read_setting(config_dir, ECHO_FILE)? {
        None => Ok(EchoChoice::default()),
        Some(word) => EchoChoice::ALL
            .into_iter()
            .find(|choice| choice.name() == word)
            .ok_or_else(|| bad_word(config_dir, ECHO_FILE, &word, "auto, half-duplex or off")),
    }
}

pub fn save_echo(config_dir: &Path, choice: EchoChoice) -> Result<(), String> {
    write_setting(config_dir, ECHO_FILE, Some(choice.name()))
}

/// The control choice. A drive-mode file of an earlier version is replaced by the control file here.
pub fn load_control(config_dir: &Path) -> Result<ControlChoice, String> {
    if let Some(word) = read_setting(config_dir, CONTROL_FILE)? {
        return ControlChoice::ALL
            .into_iter()
            .find(|choice| choice.name() == word)
            .ok_or_else(|| bad_word(config_dir, CONTROL_FILE, &word, "off, background or drive"));
    }
    let choice = match read_setting(config_dir, LEGACY_DRIVE_FILE)? {
        None => return Ok(ControlChoice::default()),
        Some(word) if word == "on" => ControlChoice::Drive,
        Some(_) => ControlChoice::Off,
    };
    save_control(config_dir, choice)?;
    write_setting(config_dir, LEGACY_DRIVE_FILE, None)?;
    Ok(choice)
}

pub fn save_control(config_dir: &Path, choice: ControlChoice) -> Result<(), String> {
    write_setting(config_dir, CONTROL_FILE, Some(choice.name()))
}

/// Whether the voice unit's automatic gain control is on (off unless `AGC_FILE` says "on").
pub fn load_agc(config_dir: &Path) -> Result<bool, String> {
    Ok(read_setting(config_dir, AGC_FILE)?.is_some_and(|word| word == "on"))
}

/// A setting file's trimmed text; None when there is no file or it is empty.
fn read_setting(config_dir: &Path, file: &str) -> Result<Option<String>, String> {
    let path = config_dir.join(file);
    match std::fs::read_to_string(&path) {
        Ok(text) => Ok(Some(text.trim().to_string()).filter(|word| !word.is_empty())),
        Err(err) if err.kind() == std::io::ErrorKind::NotFound => Ok(None),
        Err(err) => Err(format!("{} could not be read: {err}", path.display())),
    }
}

/// Write a setting file, or remove it for None.
fn write_setting(config_dir: &Path, file: &str, text: Option<&str>) -> Result<(), String> {
    let path = config_dir.join(file);
    let result = match text {
        Some(text) => {
            std::fs::create_dir_all(config_dir).and_then(|()| std::fs::write(&path, text))
        }
        None => match std::fs::remove_file(&path) {
            Err(err) if err.kind() == std::io::ErrorKind::NotFound => Ok(()),
            other => other,
        },
    };
    result.map_err(|err| format!("{} could not be saved: {err}", path.display()))
}

fn bad_word(config_dir: &Path, file: &str, word: &str, expected: &str) -> String {
    format!(
        "{} holds \"{word}\"; it must be {expected}. Pick again in the window or delete the file.",
        config_dir.join(file).display()
    )
}

/// The saved microphone UID, if any.
pub fn load_mic(config_dir: &Path) -> Option<String> {
    let text = std::fs::read_to_string(config_dir.join(MIC_FILE)).ok()?;
    Some(text.trim().to_string()).filter(|uid| !uid.is_empty())
}

/// Save the microphone UID; None goes back to the system default.
pub fn save_mic(config_dir: &Path, uid: Option<&str>) -> Result<(), String> {
    write_setting(config_dir, MIC_FILE, uid)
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

    fn temp_dir(name: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!("jarvis-{name}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        dir
    }

    fn args(list: &[&str]) -> Vec<String> {
        list.iter().map(|s| s.to_string()).collect()
    }

    #[test]
    fn the_echo_choice_defaults_to_auto_and_round_trips() {
        let dir = temp_dir("echo");
        assert_eq!(load_echo(&dir), Ok(EchoChoice::Auto));
        for choice in EchoChoice::ALL {
            save_echo(&dir, choice).unwrap();
            assert_eq!(load_echo(&dir), Ok(choice));
        }
        std::fs::write(dir.join(ECHO_FILE), "loud").unwrap();
        assert!(
            load_echo(&dir)
                .unwrap_err()
                .contains("auto, half-duplex or off")
        );
        std::fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn the_control_choice_defaults_to_off_round_trips_and_takes_over_drive_mode() {
        let dir = temp_dir("control");
        assert_eq!(load_control(&dir), Ok(ControlChoice::Off));
        for choice in ControlChoice::ALL {
            save_control(&dir, choice).unwrap();
            assert_eq!(load_control(&dir), Ok(choice));
        }
        std::fs::remove_file(dir.join(CONTROL_FILE)).unwrap();
        std::fs::write(dir.join(LEGACY_DRIVE_FILE), "on").unwrap();
        assert_eq!(load_control(&dir), Ok(ControlChoice::Drive), "on was drive");
        assert!(
            !dir.join(LEGACY_DRIVE_FILE).exists(),
            "the old file is gone"
        );
        assert_eq!(
            std::fs::read_to_string(dir.join(CONTROL_FILE)).unwrap(),
            "drive"
        );
        std::fs::write(dir.join(CONTROL_FILE), "always").unwrap();
        assert!(
            load_control(&dir)
                .unwrap_err()
                .contains("off, background or drive")
        );
        std::fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn agc_is_off_unless_its_file_says_on() {
        let dir = temp_dir("agc");
        assert_eq!(load_agc(&dir), Ok(false));
        std::fs::create_dir_all(&dir).unwrap();
        std::fs::write(dir.join(AGC_FILE), "on\n").unwrap();
        assert_eq!(load_agc(&dir), Ok(true));
        std::fs::write(dir.join(AGC_FILE), "off").unwrap();
        assert_eq!(load_agc(&dir), Ok(false));
        std::fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn the_choices_become_brain_options() {
        let base = args(&["--no-memory"]);
        assert_eq!(
            brain_args(base.clone(), EchoChoice::Auto, ControlChoice::Off),
            args(&["--no-memory", "--echo-guard", "auto", "--no-control"])
        );
        assert_eq!(
            brain_args(
                base.clone(),
                EchoChoice::HalfDuplex,
                ControlChoice::Background
            ),
            args(&[
                "--no-memory",
                "--echo-guard",
                "half-duplex",
                "--allow-control",
                "--control-mode",
                "background",
                "--control-approval",
                "session"
            ])
        );
        assert_eq!(
            brain_args(base, EchoChoice::Off, ControlChoice::Drive),
            args(&[
                "--no-memory",
                "--echo-guard",
                "off",
                "--allow-control",
                "--control-mode",
                "drive"
            ])
        );
    }

    #[test]
    fn options_in_brain_json_win_over_the_choices() {
        let own = args(&[
            "--echo-guard=off",
            "--control-mode=dry-run",
            "--allow-control",
        ]);
        assert_eq!(
            brain_args(own.clone(), EchoChoice::Auto, ControlChoice::Drive),
            own
        );
        let own = args(&["--control-approval", "each"]);
        assert_eq!(
            brain_args(own.clone(), EchoChoice::Auto, ControlChoice::Background),
            args(&["--control-approval", "each", "--echo-guard", "auto"])
        );
        // An option that only starts with the same letters is not the same option.
        assert_eq!(
            brain_args(
                args(&["--echo-guard-extra"]),
                EchoChoice::Off,
                ControlChoice::Off
            ),
            args(&["--echo-guard-extra", "--echo-guard", "off", "--no-control"])
        );
        // --control-model picks the control role's model: it is not a control option.
        assert_eq!(
            brain_args(
                args(&["--control-model", "gpt-6.1-terra"]),
                EchoChoice::Off,
                ControlChoice::Drive
            ),
            args(&[
                "--control-model",
                "gpt-6.1-terra",
                "--echo-guard",
                "off",
                "--allow-control",
                "--control-mode",
                "drive"
            ])
        );
    }
}
