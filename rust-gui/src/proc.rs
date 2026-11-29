//! Render/export subprocesses: the program starts itself in command-line mode,
//! in its own process group so Cancel stops everything it spawned.

use std::io::Read;
use std::os::unix::process::CommandExt;
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::sync::mpsc::{channel, Receiver};

/// First argument that makes the app behave as the command line.
pub const CLI_FLAG: &str = "--cli";

unsafe extern "C" {
    fn kill(pid: i32, sig: i32) -> i32;
}

/// How to start the command line: (program, leading arguments).
#[derive(Clone)]
pub struct Cli(pub PathBuf, pub Vec<String>);

impl Cli {
    pub fn this_program() -> Self {
        Cli(std::env::current_exe().unwrap_or_else(|_| "cloud2section".into()), vec![CLI_FLAG.into()])
    }
}

pub struct Proc {
    child: Child,
    rx: Receiver<Vec<u8>>,
    rest: Vec<u8>,
}

impl Proc {
    pub fn spawn(cli: &Cli, args: &[String], wake: impl Fn() + Send + Clone + 'static) -> std::io::Result<Self> {
        let mut child = Command::new(&cli.0)
            .args(&cli.1)
            .args(args)
            // renders print a "finished NAME" line per element (run.rs)
            .env("C2S_PROGRESS", "1")
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .process_group(0)
            .spawn()?;
        let (tx, rx) = channel();
        let pipes: [Box<dyn Read + Send>; 2] =
            [Box::new(child.stdout.take().expect("piped")), Box::new(child.stderr.take().expect("piped"))];
        for mut p in pipes {
            let (tx, wake) = (tx.clone(), wake.clone());
            std::thread::spawn(move || {
                let mut buf = [0u8; 8192];
                loop {
                    match p.read(&mut buf) {
                        Ok(0) | Err(_) => break,
                        Ok(n) => {
                            if tx.send(buf[..n].to_vec()).is_err() {
                                break;
                            }
                            wake();
                        }
                    }
                }
                wake();
            });
        }
        Ok(Proc { child, rx, rest: Vec::new() })
    }

    /// New output, cut at complete UTF-8 characters.
    pub fn output(&mut self) -> String {
        while let Ok(b) = self.rx.try_recv() {
            self.rest.extend(b);
        }
        let end = match std::str::from_utf8(&self.rest) {
            Ok(_) => self.rest.len(),
            // an incomplete last character waits; a broken one is passed on
            Err(e) if e.error_len().is_none() => e.valid_up_to(),
            Err(_) => self.rest.len(),
        };
        let bytes: Vec<u8> = self.rest.drain(..end).collect();
        String::from_utf8_lossy(&bytes).into_owned()
    }

    /// The exit code once it has ended (-1: killed).
    pub fn finished(&mut self) -> Option<i32> {
        match self.child.try_wait() {
            Ok(Some(s)) => Some(s.code().unwrap_or(-1)),
            Ok(None) => None,
            Err(_) => Some(-1),
        }
    }

    /// Pause (freeze) or resume the whole process group. A paused process
    /// keeps its memory and goes on exactly where it was.
    pub fn pause(&self, on: bool) {
        if let Ok(pid) = i32::try_from(self.child.id()) {
            if pid > 1 {
                unsafe { kill(-pid, if on { 19 } else { 18 }) }; // SIGSTOP / SIGCONT
            }
        }
    }

    pub fn kill(&mut self) {
        if let Ok(pid) = i32::try_from(self.child.id()) {
            if pid > 1 && matches!(self.child.try_wait(), Ok(None)) {
                unsafe { kill(-pid, 9) };
            }
        }
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

impl Drop for Proc {
    fn drop(&mut self) {
        self.kill();
    }
}

/// The last "NAME: streaming NN%" in some output.
pub fn last_percent(text: &str) -> Option<u32> {
    text.match_indices(": streaming ").filter_map(|(i, m)| {
        let t = &text[i + m.len()..];
        let n: String = t.chars().take_while(char::is_ascii_digit).collect();
        t[n.len()..].starts_with('%').then(|| n.parse().ok()).flatten()
    }).last()
}

/// Names from "finished NAME" / "failed NAME" lines (`C2S_PROGRESS`): (name, ok).
pub fn finished_names(text: &str) -> Vec<(&str, bool)> {
    text.lines().filter_map(|l| {
        let l = l.strip_prefix("  ")?;
        l.strip_prefix("finished ").map(|n| (n, true)).or_else(|| l.strip_prefix("failed ").map(|n| (n, false)))
    }).collect()
}

/// Names from "rendering NAME ..." lines.
pub fn rendering_names(text: &str) -> Vec<&str> {
    text.split("  rendering ").skip(1).filter_map(|t| t.split_once(" ...").map(|s| s.0)).filter(|s| !s.contains('\n')).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn progress_lines() {
        assert_eq!(last_percent("  N: streaming 10%\n  N: streaming 55%\n"), Some(55));
        assert_eq!(last_percent("nothing: streaming x%"), None);
        assert_eq!(rendering_names("  rendering A - A ...\n  rendering EG ..."), ["A - A", "EG"]);
        assert_eq!(finished_names("  finished A - A\n    A - A: 10 x 10 px\n  failed EG\n"), [("A - A", true), ("EG", false)]);
    }

    #[test]
    fn output_exit_code_and_group_kill() {
        let sh = Cli("/bin/sh".into(), vec!["-c".into()]);
        let mut p = Proc::spawn(&sh, &["printf 'é▸'; printf err >&2; exit 3".into()], || {}).unwrap();
        let mut text = String::new();
        let code = loop {
            text += &p.output();
            if let Some(c) = p.finished() {
                std::thread::sleep(std::time::Duration::from_millis(100));
                text += &p.output();
                break c;
            }
            std::thread::sleep(std::time::Duration::from_millis(10));
        };
        assert_eq!(code, 3);
        assert!(text.contains("é▸") && text.contains("err"));

        // a grandchild must die with the group
        let mut p = Proc::spawn(&sh, &["sleep 60 & echo $!; wait".into()], || {}).unwrap();
        let mut pid = String::new();
        while !pid.contains('\n') {
            pid += &p.output();
            std::thread::sleep(std::time::Duration::from_millis(10));
        }
        p.kill();
        std::thread::sleep(std::time::Duration::from_millis(100));
        let stat = std::fs::read_to_string(format!("/proc/{}/stat", pid.trim())).unwrap_or_default();
        assert!(stat.is_empty() || stat.contains(") Z"), "{stat}");
    }
}
