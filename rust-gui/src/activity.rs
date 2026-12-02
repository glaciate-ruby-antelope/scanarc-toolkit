//! Background work told one way: what runs now, what waits, what just
//! finished. The status bar shows one indicator (`App::activity_indicator`);
//! clicking it opens the Activity panel (`activity_ui.rs`). Every kind of work
//! (preview, panoramas, renders, exports) reports here with the same words,
//! whatever started it (a new project, an edit, an export, Process).
//!
//! Order (`may_start`): the preview first, then the panoramas, then renders.
//! Only one heavy task at a time: a preview, a panorama import and a render
//! of a big cloud together ran out of memory.

/// The heavy kinds of work, in priority order.
#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Debug)]
pub enum Heavy {
    Preview,
    Panoramas,
    Render,
}

/// Where one kind of work stands.
#[derive(Clone, Copy, PartialEq, Eq, Debug, Default)]
pub enum Work {
    #[default]
    Idle,
    Waiting,
    Running,
}

/// May `task` start now? Not while any heavy task runs, and not while a
/// higher-priority one waits. (The preview is the exception the caller makes:
/// it may stop a background render to go first.)
pub fn may_start(task: Heavy, preview: Work, panoramas: Work, render: Work) -> bool {
    let all = [(Heavy::Preview, preview), (Heavy::Panoramas, panoramas), (Heavy::Render, render)];
    if all.iter().any(|(t, w)| *t != task && *w == Work::Running) {
        return false;
    }
    !all.iter().any(|(t, w)| *t < task && *w == Work::Waiting)
}

/// One finished piece of work: the status bar's last result and the
/// Activity panel's summary once everything is done.
pub struct Done {
    pub text: String,
    pub ok: bool,
    /// the file or folder written, relative to the project's .toml
    pub place: Option<String>,
}

/// What a render run is doing, element by element.
#[derive(Default, Clone)]
pub struct RenderRun {
    /// every element of this run, in order
    pub names: Vec<String>,
    pub started: Vec<String>,
    pub finished: Vec<String>,
    pub failed: Vec<String>,
}

impl RenderRun {
    pub fn new(names: Vec<String>) -> Self {
        RenderRun { names, ..Default::default() }
    }

    /// Elements started but not finished (a streaming group runs several).
    pub fn running(&self) -> Vec<&String> {
        self.started.iter().filter(|n| !self.finished.contains(n) && !self.failed.contains(n)).collect()
    }

    /// Elements not started yet, in order.
    pub fn queued(&self) -> Vec<&String> {
        self.names.iter().filter(|n| !self.started.contains(n) && !self.finished.contains(n) && !self.failed.contains(n)).collect()
    }

    pub fn state(&self, name: &str) -> &'static str {
        let n = &name.to_string();
        if self.failed.contains(n) {
            "failed"
        } else if self.finished.contains(n) {
            "done"
        } else if self.started.contains(n) {
            "now"
        } else {
            "waiting"
        }
    }

    pub fn n_done(&self) -> usize {
        self.finished.len() + self.failed.len()
    }

    /// The whole run, 0..1: finished elements plus the running ones' share
    /// of the current pass (`pass` = the streaming percentage, if known).
    pub fn fraction(&self, pass: Option<f32>) -> f32 {
        let total = self.names.len().max(1) as f32;
        let running = self.running().len() as f32;
        ((self.n_done() as f32 + running * pass.unwrap_or(0.0)) / total).clamp(0.0, 1.0)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use Heavy::*;
    use Work::*;

    #[test]
    fn preview_then_panoramas_then_renders() {
        // everything waits for a loading preview
        assert!(!may_start(Panoramas, Running, Waiting, Waiting));
        assert!(!may_start(Render, Running, Idle, Waiting));
        // panoramas before renders
        assert!(may_start(Panoramas, Idle, Waiting, Waiting));
        assert!(!may_start(Render, Idle, Waiting, Waiting));
        assert!(may_start(Render, Idle, Idle, Waiting));
        // one heavy task at a time
        assert!(!may_start(Panoramas, Idle, Waiting, Running));
        assert!(!may_start(Render, Idle, Running, Waiting));
        assert!(may_start(Preview, Idle, Waiting, Waiting));
    }

    #[test]
    fn render_run_counts_finished_not_started() {
        let mut r = RenderRun::new(vec!["A".into(), "B".into(), "C".into(), "D".into()]);
        // a streaming group announces all of its members first
        r.started = vec!["A".into(), "B".into(), "C".into()];
        assert_eq!(r.n_done(), 0);
        assert!((r.fraction(Some(0.5)) - 0.375).abs() < 1e-6);
        r.finished.push("A".into());
        r.failed.push("B".into());
        assert_eq!((r.n_done(), r.state("A"), r.state("B"), r.state("C"), r.state("D")), (2, "done", "failed", "now", "waiting"));
    }
}
