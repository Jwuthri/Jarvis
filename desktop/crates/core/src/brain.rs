//! The brain as a child process: `python -m jarvis serve --port 0` from the repository's virtual
//! environment, started without a shell. The app reads the port and token from the line the brain
//! prints when it listens, keeps reading both output pipes so they never fill, stops only the child it
//! started, and reports when it dies with the last lines it logged. The token is never logged.

use std::collections::VecDeque;
use std::path::{Path, PathBuf};
use std::process::Stdio;
use std::sync::{Arc, Mutex};
use std::time::Duration;

use tokio::io::{AsyncBufReadExt, AsyncRead, AsyncWriteExt, BufReader};
use tokio::process::{Child, Command};
use tokio::sync::{mpsc, oneshot};

use crate::keys::ChildEnv;

/// Lines of the brain's output kept for the error shown when it dies.
pub const TAIL_LINES: usize = 40;
/// The brain runs a sandbox self-test and imports its providers before it listens.
pub const READY_TIMEOUT: Duration = Duration::from_secs(90);
/// After SIGTERM the brain closes its sessions; past this it is killed.
pub const STOP_GRACE: Duration = Duration::from_secs(5);
/// After the brain exits, its last log lines are read for at most this long.
const DRAIN_WAIT: Duration = Duration::from_secs(1);

/// The brain is listening. Debug output hides the token.
#[derive(Clone, PartialEq, Eq)]
pub struct Ready {
    pub port: u16,
    pub token: String,
}

impl std::fmt::Debug for Ready {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Ready")
            .field("port", &self.port)
            .field("token", &"(hidden)")
            .finish()
    }
}

/// The line the brain prints once it listens: `Open http://localhost:PORT/#t=TOKEN`.
pub fn parse_ready(line: &str) -> Option<Ready> {
    let rest = line.trim().strip_prefix("Open http://localhost:")?;
    let (port, rest) = rest.split_once("/#t=")?;
    let port: u16 = port.parse().ok().filter(|p| *p > 0)?;
    let token = rest.trim();
    let valid = !token.is_empty()
        && token.len() <= 256
        && token
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b == b'-' || b == b'_');
    valid.then(|| Ready {
        port,
        token: token.to_string(),
    })
}

/// The Python of the repository's virtual environment.
pub fn python_path(repo: &Path) -> PathBuf {
    if cfg!(windows) {
        repo.join(".venv").join("Scripts").join("python.exe")
    } else {
        repo.join(".venv").join("bin").join("python")
    }
}

/// The arguments after the Python executable. The app owns `--port` (always 0, a free port); the
/// user's options follow, with `--backend openai` first when they name no backend.
pub fn command_args(user_args: &[String]) -> Result<Vec<String>, String> {
    if let Some(arg) = user_args
        .iter()
        .find(|a| *a == "--port" || a.starts_with("--port="))
    {
        return Err(format!(
            "The brain options may not set {arg}: the app picks a free port itself."
        ));
    }
    let mut args: Vec<String> = ["-m", "jarvis", "serve", "--port", "0"]
        .map(String::from)
        .to_vec();
    if !user_args
        .iter()
        .any(|a| a == "--backend" || a.starts_with("--backend="))
    {
        args.extend(["--backend".to_string(), "openai".to_string()]);
    }
    args.extend(user_args.iter().cloned());
    Ok(args)
}

pub struct BrainSpec {
    /// The repository: its `.venv` and its `brain` folder.
    pub repo: PathBuf,
    /// The user's `jarvis serve` options.
    pub args: Vec<String>,
    pub env: ChildEnv,
    /// The brain's log, rewritten at every start.
    pub log_path: PathBuf,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum BrainEvent {
    /// The brain exited by itself.
    Exited { status: String, tail: Vec<String> },
}

/// The last lines of the brain's output.
#[derive(Clone, Default)]
pub struct Tail(Arc<Mutex<VecDeque<String>>>);

impl Tail {
    fn push(&self, line: String) {
        let mut lines = self.0.lock().expect("tail lock");
        if lines.len() == TAIL_LINES {
            lines.pop_front();
        }
        lines.push_back(line);
    }

    pub fn lines(&self) -> Vec<String> {
        self.0.lock().expect("tail lock").iter().cloned().collect()
    }
}

/// A running brain. Dropping it without `stop` kills the child.
pub struct BrainProcess {
    stop: Option<oneshot::Sender<()>>,
    done: Option<tokio::task::JoinHandle<()>>,
    pub tail: Tail,
}

impl BrainProcess {
    /// Start the brain and wait until it listens. `events` gets `Exited` if it later dies by itself.
    pub async fn start(
        spec: BrainSpec,
        events: mpsc::UnboundedSender<BrainEvent>,
    ) -> Result<(BrainProcess, Ready), String> {
        let python = python_path(&spec.repo);
        if !python.is_file() {
            return Err(format!(
                "No Python environment at {}. Create it once in the repository with Python 3.12 or newer: python3.12 -m venv .venv, then .venv/bin/pip install -r requirements.txt.",
                python.display()
            ));
        }
        let args = command_args(&spec.args)?;
        let mut command = Command::new(&python);
        command
            .args(&args)
            .current_dir(&spec.repo)
            .env("PYTHONPATH", spec.repo.join("brain"))
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .kill_on_drop(true);
        for (name, value) in &spec.env.set {
            command.env(name, value);
        }
        for name in &spec.env.remove {
            command.env_remove(name);
        }
        let mut child = command
            .spawn()
            .map_err(|err| format!("The brain could not start ({}): {err}", python.display()))?;
        let tail = Tail::default();
        let log = open_log(&spec.log_path).await;
        let stderr = child.stderr.take().expect("stderr is piped");
        let mut stderr_done = tokio::spawn(drain(stderr, tail.clone(), log, None));
        let stdout = child.stdout.take().expect("stdout is piped");
        let (ready_tx, ready_rx) = oneshot::channel();
        tokio::spawn(drain(stdout, tail.clone(), None, Some(ready_tx)));

        let ready = tokio::select! {
            ready = ready_rx => ready.ok(),
            () = tokio::time::sleep(READY_TIMEOUT) => None,
        };
        let Some(ready) = ready else {
            // The brain closed its output (it is exiting) or took too long.
            return Err(
                match tokio::time::timeout(Duration::from_secs(2), child.wait()).await {
                    Ok(status) => {
                        let status = status
                            .map(|s| s.to_string())
                            .unwrap_or_else(|err| err.to_string());
                        // The lines that explain the exit may still be in the pipe.
                        let _ = tokio::time::timeout(DRAIN_WAIT, &mut stderr_done).await;
                        failure(
                            &format!("The brain stopped before it was ready ({status})."),
                            &tail,
                        )
                    }
                    Err(_) => {
                        terminate(&mut child).await;
                        failure(
                            &format!(
                                "The brain did not say where it listens within {} s.",
                                READY_TIMEOUT.as_secs()
                            ),
                            &tail,
                        )
                    }
                },
            );
        };
        let (stop_tx, stop_rx) = oneshot::channel();
        let watch_tail = tail.clone();
        let done = tokio::spawn(async move {
            tokio::select! {
                status = child.wait() => {
                    let status = status.map(|s| s.to_string()).unwrap_or_else(|err| err.to_string());
                    // The lines that explain the exit may still be in the pipe.
                    let _ = tokio::time::timeout(DRAIN_WAIT, &mut stderr_done).await;
                    // The receiver is gone only when the app is shutting down.
                    let _ = events.send(BrainEvent::Exited { status, tail: watch_tail.lines() });
                }
                _ = stop_rx => terminate(&mut child).await,
            }
        });
        Ok((
            BrainProcess {
                stop: Some(stop_tx),
                done: Some(done),
                tail,
            },
            ready,
        ))
    }

    /// Ask the brain to stop (SIGTERM), wait up to STOP_GRACE, then kill it. Only this child is signalled.
    pub async fn stop(mut self) {
        if let Some(stop) = self.stop.take() {
            // An error means the brain already exited and the watcher reported it.
            let _ = stop.send(());
        }
        if let Some(done) = self.done.take() {
            let _ = done.await;
        }
    }
}

impl Drop for BrainProcess {
    fn drop(&mut self) {
        if let Some(done) = self.done.take() {
            // The watcher owns the child; aborting it drops the child, which kills it (kill_on_drop).
            done.abort();
        }
    }
}

fn failure(what: &str, tail: &Tail) -> String {
    let lines = tail.lines();
    if lines.is_empty() {
        what.to_string()
    } else {
        format!("{what} Its last lines:\n{}", lines.join("\n"))
    }
}

/// The log of this start; the previous start's log is kept next to it with the extension `.1`.
async fn open_log(path: &Path) -> Option<tokio::fs::File> {
    if let Some(parent) = path.parent() {
        tokio::fs::create_dir_all(parent).await.ok()?;
    }
    let mut previous = path.as_os_str().to_owned();
    previous.push(".1");
    // A missing log (the first start) is not an error.
    let _ = tokio::fs::rename(path, &previous).await;
    let mut options = tokio::fs::OpenOptions::new();
    options.create(true).write(true).truncate(true);
    #[cfg(unix)]
    options.mode(0o600);
    options.open(path).await.ok()
}

/// Read lines until the pipe closes: each goes to the tail and the log, except the ready line, which is
/// handed over once and never stored.
async fn drain(
    pipe: impl AsyncRead + Unpin,
    tail: Tail,
    mut log: Option<tokio::fs::File>,
    mut ready: Option<oneshot::Sender<Ready>>,
) {
    let mut reader = BufReader::new(pipe);
    let mut raw = Vec::new();
    loop {
        raw.clear();
        match reader.read_until(b'\n', &mut raw).await {
            Ok(0) | Err(_) => return,
            Ok(_) => {}
        }
        // Bytes that are not UTF-8 are replaced, never a reason to stop reading: a full pipe would block the brain.
        let line = String::from_utf8_lossy(&raw)
            .trim_end_matches(['\r', '\n'])
            .to_string();
        if let Some(found) = ready.as_ref().and_then(|_| parse_ready(&line)) {
            if let Some(sender) = ready.take() {
                let _ = sender.send(found);
            }
            continue;
        }
        if let Some(file) = log.as_mut()
            && (file.write_all(line.as_bytes()).await.is_err()
                || file.write_all(b"\n").await.is_err())
        {
            log = None;
        }
        tail.push(line);
    }
}

async fn terminate(child: &mut Child) {
    #[cfg(unix)]
    if let Some(pid) = child.id() {
        // SAFETY: kill(2) with the pid of our own child, which has not been reaped yet (child.id() is
        // Some only until wait() returns), so the pid cannot belong to another process.
        unsafe {
            libc::kill(pid as libc::pid_t, libc::SIGTERM);
        }
        if tokio::time::timeout(STOP_GRACE, child.wait()).await.is_ok() {
            return;
        }
    }
    let _ = child.kill().await;
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_ready_line_gives_port_and_token() {
        let ready = parse_ready("Open http://localhost:54321/#t=abc-DEF_123\n").unwrap();
        assert_eq!(
            ready,
            Ready {
                port: 54321,
                token: "abc-DEF_123".into()
            }
        );
        assert!(
            !format!("{ready:?}").contains("abc"),
            "Debug hides the token"
        );
        assert_eq!(parse_ready("Open http://localhost:0/#t=abc"), None);
        assert_eq!(parse_ready("Open http://localhost:80/#t="), None);
        assert_eq!(parse_ready("Open http://localhost:80/#t=a b"), None);
        assert_eq!(parse_ready("INFO listening on 127.0.0.1:80"), None);
    }

    #[test]
    fn the_app_owns_the_port_and_defaults_the_backend() {
        assert_eq!(
            command_args(&[]).unwrap(),
            [
                "-m",
                "jarvis",
                "serve",
                "--port",
                "0",
                "--backend",
                "openai"
            ]
        );
        let args =
            command_args(&["--backend".into(), "fake".into(), "--no-memory".into()]).unwrap();
        assert_eq!(
            args,
            [
                "-m",
                "jarvis",
                "serve",
                "--port",
                "0",
                "--backend",
                "fake",
                "--no-memory"
            ]
        );
        assert!(command_args(&["--port".into(), "8791".into()]).is_err());
        assert!(command_args(&["--port=8791".into()]).is_err());
    }

    #[test]
    fn the_tail_keeps_the_newest_lines() {
        let tail = Tail::default();
        for i in 0..TAIL_LINES + 5 {
            tail.push(i.to_string());
        }
        let lines = tail.lines();
        assert_eq!(lines.len(), TAIL_LINES);
        assert_eq!(lines[0], "5");
    }
}
