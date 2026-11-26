//! Background threads: the preview and the point counts. Cancelling is
//! cooperative; a dropped loader's late results simply go nowhere.

use c2s::preview::{self, Outcome, Preview};
use c2s::project::Transform;
use std::collections::HashMap;
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{channel, Receiver};
use std::sync::Arc;

pub enum Msg {
    Progress(f32),
    Ready(Box<Preview>),
    Error(String),
}

pub struct Loader {
    pub rx: Receiver<Msg>,
    pub label: String,
    pub progress: f32,
    cancel: Arc<AtomicBool>,
}

impl Loader {
    pub fn start(paths: Vec<PathBuf>, t: Transform, label: String, wake: impl Fn() + Send + 'static) -> Self {
        let (tx, rx) = channel();
        let cancel = Arc::new(AtomicBool::new(false));
        let stop = cancel.clone();
        std::thread::spawn(move || {
            let mut progress = |done: usize, total: usize| {
                let _ = tx.send(Msg::Progress(done as f32 / total.max(1) as f32));
                wake();
            };
            let run = std::panic::AssertUnwindSafe(|| preview::render(&paths, &t, &mut progress, &|| stop.load(Ordering::Relaxed)));
            let msg = match std::panic::catch_unwind(run) {
                Ok(Ok(Outcome::Ready(p))) => Msg::Ready(Box::new(p)),
                Ok(Ok(Outcome::Cancelled)) => return,
                Ok(Err(e)) => Msg::Error(e),
                Err(_) => Msg::Error("The point cloud could not be read (internal error).".into()),
            };
            let _ = tx.send(msg);
            wake();
        });
        Loader { rx, label, progress: 0.0, cancel }
    }
}

impl Drop for Loader {
    fn drop(&mut self) {
        self.cancel.store(true, Ordering::Relaxed);
    }
}

/// Point counts from file headers, read off the UI thread. Every asked path
/// gets an entry, even a failed one, so it isn't asked again.
#[derive(Default)]
pub struct Counts {
    known: HashMap<PathBuf, Option<u64>>,
    pending: Vec<PathBuf>,
    rx: Option<Receiver<HashMap<PathBuf, Option<u64>>>>,
}

impl Counts {
    /// "2.5 Mio.", "…" while unknown, "" if the header can't be read.
    pub fn label(&mut self, p: &PathBuf) -> String {
        match self.known.get(p) {
            Some(Some(n)) => {
                let t = format!("{:.1}", *n as f64 / 1e6);
                format!("{} Mio.", t.strip_suffix(".0").unwrap_or(&t))
            }
            Some(None) => String::new(),
            None => {
                if !self.pending.contains(p) {
                    self.pending.push(p.clone());
                }
                "...".into()
            }
        }
    }

    pub fn forget(&mut self, p: &PathBuf) {
        self.known.remove(p);
    }

    pub fn clear(&mut self) {
        *self = Counts::default();
    }

    pub fn poll(&mut self, wake: impl Fn() + Send + 'static) {
        if let Some(rx) = &self.rx {
            match rx.try_recv() {
                Ok(m) => {
                    self.pending.retain(|p| !m.contains_key(p));
                    self.known.extend(m);
                    self.rx = None;
                }
                Err(std::sync::mpsc::TryRecvError::Disconnected) => {
                    for p in self.pending.drain(..) {
                        self.known.insert(p, None);
                    }
                    self.rx = None;
                }
                Err(_) => {}
            }
        }
        if self.rx.is_none() && !self.pending.is_empty() {
            let paths = self.pending.clone();
            let (tx, rx) = channel();
            self.rx = Some(rx);
            std::thread::spawn(move || {
                let _ = tx.send(paths.into_iter().map(|p| (p.clone(), c2s::run::cloud_point_count(&p))).collect());
                wake();
            });
        }
    }
}
