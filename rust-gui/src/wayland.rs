//! Two things the window library (winit 0.30) doesn't deliver on Wayland:
//! trackpad pinch and files dropped onto the window. A thread with its own
//! event queue on the same connection listens for both. If anything is
//! missing it just stops: the app works without.

use eframe::egui;
use raw_window_handle::{HasDisplayHandle, RawDisplayHandle};
use std::io::Read;
use std::os::fd::{AsFd, AsRawFd};
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, AtomicU8, Ordering};
use std::sync::mpsc::{channel, Receiver, Sender};
use std::sync::Arc;
use std::thread::JoinHandle;
use wayland_client::backend::{Backend, ObjectId};
use wayland_client::globals::{registry_queue_init, GlobalListContents};
use wayland_client::protocol::{wl_data_device, wl_data_device_manager as ddm, wl_data_offer, wl_pointer, wl_registry, wl_seat};
use wayland_client::{event_created_child, Connection, Dispatch, Proxy, QueueHandle};
use wayland_protocols::wp::pointer_gestures::zv1::client::{zwp_pointer_gesture_pinch_v1 as pinch, zwp_pointer_gestures_v1 as gestures};

const MIME: &str = "text/uri-list";

pub enum Ev {
    /// Zoom factor since the last event.
    Pinch(f32),
    Dropped(Vec<PathBuf>),
}

pub struct Extras {
    pub rx: Receiver<Ev>,
    source: Arc<AtomicU8>,
    stop: Arc<AtomicBool>,
    thread: Option<JoinHandle<()>>,
}

impl Extras {
    /// None when not on Wayland.
    pub fn start(cc: &eframe::CreationContext<'_>) -> Option<Self> {
        let RawDisplayHandle::Wayland(h) = cc.display_handle().ok()?.as_raw() else { return None };
        let display = h.display.as_ptr() as usize;
        let (tx, rx) = channel();
        let stop = Arc::new(AtomicBool::new(false));
        let source = Arc::new(AtomicU8::new(0));
        let (flag, ctx, src) = (stop.clone(), cc.egui_ctx.clone(), source.clone());
        let thread = std::thread::spawn(move || {
            if let Err(e) = listen(display, tx, ctx, src, &flag) {
                eprintln!("ScanArc toolkit: no pinch zoom / file drop on this desktop ({e})");
            }
        });
        Some(Extras { rx, source, stop, thread: Some(thread) })
    }

    /// What last scrolled, as the compositor reports it: fingers on a
    /// trackpad (true) or a wheel (false). None: not known.
    pub fn trackpad(&self) -> Option<bool> {
        match self.source.load(Ordering::Relaxed) {
            1 => Some(false),
            2 => Some(true),
            _ => None,
        }
    }

    /// Must run before the window (and with it the connection) is closed.
    pub fn stop(&mut self) {
        self.stop.store(true, Ordering::Relaxed);
        if let Some(t) = self.thread.take() {
            let _ = t.join();
        }
    }
}

impl Drop for Extras {
    fn drop(&mut self) {
        self.stop();
    }
}

struct St {
    tx: Sender<Ev>,
    ctx: egui::Context,
    source: Arc<AtomicU8>,
    scale: f64,
    offer: Option<wl_data_offer::WlDataOffer>,
    /// offers that carry files
    files: Vec<ObjectId>,
    conn: Connection,
}

impl St {
    fn send(&self, e: Ev) {
        let _ = self.tx.send(e);
        self.ctx.request_repaint();
    }
}

#[repr(C)]
struct PollFd {
    fd: i32,
    events: i16,
    revents: i16,
}

unsafe extern "C" {
    fn poll(fds: *mut PollFd, n: std::ffi::c_ulong, timeout_ms: i32) -> i32;
}

fn listen(display: usize, tx: Sender<Ev>, ctx: egui::Context, source: Arc<AtomicU8>, stop: &AtomicBool) -> Result<(), String> {
    let err = |e: &dyn std::fmt::Display| e.to_string();
    // SAFETY: the display lives as long as the window; `Extras::stop` joins
    // this thread before the window closes.
    let backend = unsafe { Backend::from_foreign_display(display as *mut _) };
    let conn = Connection::from_backend(backend);
    let (globals, mut queue) = registry_queue_init::<St>(&conn).map_err(|e| err(&e))?;
    let qh = queue.handle();
    let seat: wl_seat::WlSeat = globals.bind(&qh, 1..=7, ()).map_err(|e| err(&e))?;
    let pointer = seat.get_pointer(&qh, ());
    let pinch = globals.bind::<gestures::ZwpPointerGesturesV1, _, _>(&qh, 1..=3, ()).ok().map(|g| g.get_pinch_gesture(&pointer, &qh, ()));
    let device = globals.bind::<ddm::WlDataDeviceManager, _, _>(&qh, 3..=3, ()).ok().map(|m| m.get_data_device(&seat, &qh, ()));
    let mut st = St { tx, ctx, source, scale: 1.0, offer: None, files: vec![], conn: conn.clone() };
    while !stop.load(Ordering::Relaxed) {
        queue.dispatch_pending(&mut st).map_err(|e| err(&e))?;
        conn.flush().map_err(|e| err(&e))?;
        if let Some(guard) = queue.prepare_read() {
            let mut p = PollFd { fd: guard.connection_fd().as_raw_fd(), events: 1, revents: 0 };
            let n = unsafe { poll(&mut p, 1, 200) };
            if n > 0 && p.revents != 0 {
                // another thread may have read first; that is fine
                let _ = guard.read();
            }
        }
    }
    if let Some(p) = pinch {
        p.destroy();
    }
    if let Some(d) = device {
        d.release();
    }
    let _ = conn.flush();
    Ok(())
}

/// Local paths from a text/uri-list.
pub fn parse_uris(text: &str) -> Vec<PathBuf> {
    text.lines().filter_map(|l| {
        let rest = l.trim().strip_prefix("file://")?;
        let path = &rest[rest.find('/')?..]; // skip an optional host name
        let (b, mut out, mut i) = (path.as_bytes(), Vec::new(), 0);
        while i < b.len() {
            let hex = |c: u8| (c as char).to_digit(16);
            match (b[i], b.get(i + 1).copied().and_then(hex), b.get(i + 2).copied().and_then(hex)) {
                (b'%', Some(h), Some(l)) => {
                    out.push((h * 16 + l) as u8);
                    i += 3;
                }
                (c, ..) => {
                    out.push(c);
                    i += 1;
                }
            }
        }
        Some(PathBuf::from(String::from_utf8_lossy(&out).into_owned()))
    }).collect()
}

impl Dispatch<pinch::ZwpPointerGesturePinchV1, ()> for St {
    fn event(st: &mut Self, _: &pinch::ZwpPointerGesturePinchV1, e: pinch::Event, _: &(), _: &Connection, _: &QueueHandle<Self>) {
        match e {
            pinch::Event::Begin { .. } => st.scale = 1.0,
            pinch::Event::Update { scale, .. } if scale > 0.0 => {
                st.send(Ev::Pinch((scale / st.scale) as f32));
                st.scale = scale;
            }
            _ => {}
        }
    }
}

impl Dispatch<wl_pointer::WlPointer, ()> for St {
    fn event(st: &mut Self, _: &wl_pointer::WlPointer, e: wl_pointer::Event, _: &(), _: &Connection, _: &QueueHandle<Self>) {
        use wl_pointer::AxisSource as A;
        if let wl_pointer::Event::AxisSource { axis_source } = e {
            let v = match axis_source.into_result() {
                Ok(A::Wheel | A::WheelTilt) => 1,
                Ok(A::Finger | A::Continuous) => 2,
                _ => 0,
            };
            st.source.store(v, Ordering::Relaxed);
        }
    }
}

impl Dispatch<wl_data_device::WlDataDevice, ()> for St {
    fn event(st: &mut Self, _: &wl_data_device::WlDataDevice, e: wl_data_device::Event, _: &(), _: &Connection, _: &QueueHandle<Self>) {
        use wl_data_device::Event as E;
        match e {
            E::Enter { serial, id, .. } => {
                if let Some(o) = id {
                    if st.files.contains(&o.id()) {
                        o.accept(serial, Some(MIME.into()));
                        o.set_actions(ddm::DndAction::Copy, ddm::DndAction::Copy);
                    } else {
                        o.accept(serial, None);
                    }
                    st.offer = Some(o);
                }
            }
            E::Leave => {
                if let Some(o) = st.offer.take() {
                    st.files.retain(|f| *f != o.id());
                    o.destroy();
                }
            }
            E::Drop => {
                let Some(o) = st.offer.take() else { return };
                let wanted = st.files.contains(&o.id());
                st.files.retain(|f| *f != o.id());
                let Some((mut r, w)) = std::io::pipe().ok().filter(|_| wanted) else {
                    o.destroy();
                    return;
                };
                o.receive(MIME.into(), w.as_fd());
                let _ = st.conn.flush();
                drop(w);
                let (tx, ctx, conn) = (st.tx.clone(), st.ctx.clone(), st.conn.clone());
                std::thread::spawn(move || {
                    let mut text = String::new();
                    if r.read_to_string(&mut text).is_ok() {
                        let _ = tx.send(Ev::Dropped(parse_uris(&text)));
                        ctx.request_repaint();
                    }
                    o.finish();
                    o.destroy();
                    let _ = conn.flush();
                });
            }
            _ => {}
        }
    }
    event_created_child!(St, wl_data_device::WlDataDevice, [
        wl_data_device::EVT_DATA_OFFER_OPCODE => (wl_data_offer::WlDataOffer, ()),
    ]);
}

impl Dispatch<wl_data_offer::WlDataOffer, ()> for St {
    fn event(st: &mut Self, o: &wl_data_offer::WlDataOffer, e: wl_data_offer::Event, _: &(), _: &Connection, _: &QueueHandle<Self>) {
        if let wl_data_offer::Event::Offer { mime_type } = e {
            if mime_type == MIME && !st.files.contains(&o.id()) {
                st.files.push(o.id());
            }
        }
    }
}

macro_rules! ignore {
    ($($t:ty => $d:ty),* $(,)?) => {$(
        impl Dispatch<$t, $d> for St {
            fn event(_: &mut Self, _: &$t, _: <$t as Proxy>::Event, _: &$d, _: &Connection, _: &QueueHandle<Self>) {}
        }
    )*};
}
ignore!(
    wl_registry::WlRegistry => GlobalListContents,
    wl_seat::WlSeat => (),
    gestures::ZwpPointerGesturesV1 => (),
    ddm::WlDataDeviceManager => (),
);

#[cfg(test)]
mod tests {
    #[test]
    fn dropped_uris() {
        let t = "# comment\r\nfile:///home/u/Scan%20data%20S%C3%BCd.e57\r\nhttps://x/y\r\nfile://host/a.toml\r\n";
        let got: Vec<String> = super::parse_uris(t).iter().map(|p| p.display().to_string()).collect();
        assert_eq!(got, ["/home/u/Scan data Süd.e57", "/a.toml"]);
    }
}
