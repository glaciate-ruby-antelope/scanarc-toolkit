//! The desktop's light/dark setting and interface font, live, on GNOME and KDE: both publish it
//! through the same xdg-desktop-portal key (readable inside the Flatpak).

use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};

const NS: &str = "org.freedesktop.appearance";
const KEY: &str = "color-scheme";

const GNOME: &str = "org.gnome.desktop.interface";

#[derive(Default)]
struct Shared {
    dark: AtomicBool,
    /// ("Adwaita Sans 11", text scaling)
    font: Mutex<(String, f64)>,
}

pub struct SystemTheme(Arc<Shared>);

impl SystemTheme {
    pub fn fixed(dark: bool) -> Self {
        SystemTheme(Arc::new(Shared { dark: AtomicBool::new(dark), font: Mutex::new((String::new(), 1.0)) }))
    }

    pub fn dark(&self) -> bool {
        self.0.dark.load(Ordering::Relaxed)
    }

    /// The desktop's interface font: family and size in pixels.
    pub fn font(&self) -> Option<(String, f32)> {
        let f = self.0.font.lock().ok()?;
        crate::style::parse_font(&f.0, f.1 as f32)
    }

    /// Ask once, then follow changes on a thread; `wake` repaints the app.
    pub fn watch(wake: impl Fn() + Send + 'static) -> Self {
        let t = SystemTheme::fixed(false);
        let flag = t.0.clone();
        std::thread::spawn(move || {
            let _ = follow(&flag, &wake);
        });
        t
    }
}

fn follow(shared: &Shared, wake: &dyn Fn()) -> zbus::Result<()> {
    use zbus::zvariant::OwnedValue;
    let con = zbus::blocking::Connection::session()?;
    let p = zbus::blocking::Proxy::new(
        &con, "org.freedesktop.portal.Desktop", "/org/freedesktop/portal/desktop", "org.freedesktop.portal.Settings",
    )?;
    let set = |ns: &str, key: &str, v: OwnedValue| {
        match (ns, key) {
            (NS, KEY) => {
                if let Ok(v) = u32::try_from(v) {
                    shared.dark.store(v == 1, Ordering::Relaxed);
                }
            }
            (GNOME, "font-name") => {
                if let (Ok(v), Ok(mut f)) = (String::try_from(v), shared.font.lock()) {
                    f.0 = v;
                }
            }
            (GNOME, "text-scaling-factor") => {
                if let (Ok(v), Ok(mut f)) = (f64::try_from(v), shared.font.lock()) {
                    f.1 = v;
                }
            }
            _ => return,
        }
        wake();
    };
    let changes = p.receive_signal("SettingChanged")?;
    for (ns, key) in [(GNOME, "text-scaling-factor"), (GNOME, "font-name"), (NS, KEY)] {
        let now: zbus::Result<OwnedValue> = p.call("ReadOne", &(ns, key));
        if let Ok(v) = now {
            set(ns, key, v);
        }
    }
    for m in changes {
        if let Ok((ns, key, v)) = m.body().deserialize::<(String, String, OwnedValue)>() {
            set(&ns, &key, v);
        }
    }
    Ok(())
}
