//! The desktop's light/dark setting, live, on GNOME and KDE: both publish it
//! through the same xdg-desktop-portal key (readable inside the Flatpak).

use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;

const NS: &str = "org.freedesktop.appearance";
const KEY: &str = "color-scheme";

pub struct SystemTheme(Arc<AtomicBool>);

impl SystemTheme {
    pub fn fixed(dark: bool) -> Self {
        SystemTheme(Arc::new(AtomicBool::new(dark)))
    }

    pub fn dark(&self) -> bool {
        self.0.load(Ordering::Relaxed)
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

fn follow(flag: &AtomicBool, wake: &dyn Fn()) -> zbus::Result<()> {
    let con = zbus::blocking::Connection::session()?;
    let p = zbus::blocking::Proxy::new(
        &con, "org.freedesktop.portal.Desktop", "/org/freedesktop/portal/desktop", "org.freedesktop.portal.Settings",
    )?;
    let set = |v: u32| {
        flag.store(v == 1, Ordering::Relaxed);
        wake();
    };
    let changes = p.receive_signal("SettingChanged")?;
    let now: zbus::Result<zbus::zvariant::OwnedValue> = p.call("ReadOne", &(NS, KEY));
    if let Some(v) = now.ok().and_then(|v| u32::try_from(v).ok()) {
        set(v);
    }
    for m in changes {
        if let Ok((ns, key, v)) = m.body().deserialize::<(String, String, zbus::zvariant::OwnedValue)>() {
            if ns == NS && key == KEY {
                if let Ok(v) = u32::try_from(v) {
                    set(v);
                }
            }
        }
    }
    Ok(())
}
