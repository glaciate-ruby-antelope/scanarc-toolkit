//! Look: the desktop's own font and size, roomy controls, light/dark palettes.

use eframe::egui::{
    self, Color32, CornerRadius, FontData, FontDefinitions, FontFamily, FontId, Frame, Margin, RichText, Shadow, Stroke, TextStyle, Theme, Ui, Visuals,
};
use std::process::Command;
use std::sync::Arc;

pub const ACCENT: Color32 = Color32::from_rgb(53, 132, 228);
pub const RED: Color32 = Color32::from_rgb(224, 60, 60);
/// Measurements only (points, lines, the distance), in the app and the web
/// page: nothing else is yellow, so a measurement is what stands out.
pub const SURVEY: Color32 = Color32::from_rgb(242, 194, 48);
pub const ROW: f32 = 32.0;
/// MIT and Bitstream Vera licences: assets/Hack-Regular.txt.
const HACK: &[u8] = include_bytes!("../assets/Hack-Regular.ttf");

fn bold() -> FontFamily {
    FontFamily::Name("bold".into())
}

/// Family and size (pixels) from GNOME's "Adwaita Sans 11".
pub fn parse_font(s: &str, scale: f32) -> Option<(String, f32)> {
    let (family, pt) = s.trim().trim_matches('\'').rsplit_once(' ')?;
    let pt: f32 = pt.parse().ok()?;
    let family = family.trim_end_matches(" Regular").trim_end_matches(" @wght=400").trim_end_matches(',');
    (!family.is_empty()).then(|| (family.to_string(), (pt * 96.0 / 72.0 * scale).clamp(13.0, 26.0)))
}

/// The file of a font family, through fontconfig (present on the desktop and
/// in the Flatpak runtime).
fn font_file(family: &str) -> Option<(Vec<u8>, u32)> {
    let o = Command::new("fc-match").args(["-f", "%{file}\n%{index}", &format!("{family}:style=Regular")]).output().ok()?;
    let text = String::from_utf8(o.stdout).ok()?;
    let (file, index) = text.split_once('\n')?;
    // fontconfig puts a variable font's named instance in the upper half
    let index = index.trim().parse::<u32>().unwrap_or(0) & 0xFFFF;
    Some((std::fs::read(file).ok()?, index))
}

pub fn apply(ctx: &egui::Context, font: Option<(String, f32)>) {
    let (family, size) = font.unwrap_or_else(|| ("system-ui".into(), 15.0));
    // Not egui's own fonts: their Ubuntu font's licence (UFL) is disputed as free,
    // and the app takes only plainly open-source parts.
    // Hack is the fixed-width font and what is left when nothing else has a
    // character (or no desktop font is found).
    let mut defs = FontDefinitions::empty();
    defs.font_data.insert("hack".into(), Arc::new(FontData::from_static(HACK)));
    let fallback = vec!["hack".to_string()];
    defs.families.insert(FontFamily::Proportional, fallback.clone());
    defs.families.insert(FontFamily::Monospace, fallback.clone());
    let mut bold_list = fallback;
    if let Some((bytes, index)) = font_file(&family) {
        let mut regular = FontData::from_owned(bytes.clone());
        regular.index = index;
        let mut heavy = FontData::from_owned(bytes);
        heavy.index = index;
        heavy.tweak.coords = egui::epaint::text::VariationCoords::new([(b"wght", 650.0)]);
        defs.font_data.insert("ui".into(), Arc::new(regular));
        defs.font_data.insert("ui-bold".into(), Arc::new(heavy));
        defs.families.get_mut(&FontFamily::Proportional).unwrap().insert(0, "ui".into());
        bold_list.insert(0, "ui-bold".into());
    }
    defs.families.insert(bold(), bold_list);
    ctx.set_fonts(defs);

    ctx.all_styles_mut(|s| {
        s.text_styles = [
            (TextStyle::Small, FontId::proportional(size * 0.87)),
            (TextStyle::Body, FontId::proportional(size)),
            (TextStyle::Button, FontId::proportional(size)),
            (TextStyle::Heading, FontId::new(size * 1.25, bold())),
            (TextStyle::Monospace, FontId::monospace(size * 0.93)),
        ].into();
        let sp = &mut s.spacing;
        sp.item_spacing = egui::vec2(8.0, 6.0);
        sp.button_padding = egui::vec2(12.0, 6.0);
        sp.interact_size = egui::vec2(44.0, ROW);
        sp.indent = 20.0;
        sp.icon_width = 20.0;
        sp.icon_width_inner = 12.0;
        sp.icon_spacing = 8.0;
        sp.menu_margin = Margin::same(8);
        sp.window_margin = Margin::same(18);
        sp.combo_height = 320.0;
        sp.tooltip_width = 360.0;
    });
    ctx.set_visuals_of(Theme::Light, palette(false));
    ctx.set_visuals_of(Theme::Dark, palette(true));
}

struct Pal {
    window: Color32,
    card: Color32,
    field: Color32,
    button: Color32,
    hover: Color32,
    press: Color32,
    line: Color32,
    text: Color32,
    weak: Color32,
}

fn pal(dark: bool) -> Pal {
    let g = Color32::from_rgb;
    if dark {
        Pal {
            window: g(34, 34, 38), card: g(46, 46, 50), field: g(30, 30, 33), button: g(62, 62, 67), hover: g(74, 74, 80), press: g(88, 88, 94),
            line: g(66, 66, 72), text: g(240, 240, 242), weak: g(165, 165, 172),
        }
    } else {
        Pal {
            window: g(238, 238, 241), card: g(255, 255, 255), field: g(244, 244, 246), button: g(230, 230, 234), hover: g(220, 220, 225),
            press: g(206, 206, 212), line: g(216, 216, 221), text: g(36, 36, 40), weak: g(108, 108, 116),
        }
    }
}

fn palette(dark: bool) -> Visuals {
    let p = pal(dark);
    let mut v = if dark { Visuals::dark() } else { Visuals::light() };
    // straight corners everywhere (user's wish): no rounding
    let r = CornerRadius::ZERO;
    for (w, fill, text) in [
        (&mut v.widgets.noninteractive, p.card, p.text),
        (&mut v.widgets.inactive, p.button, p.text),
        (&mut v.widgets.hovered, p.hover, p.text),
        (&mut v.widgets.active, p.press, p.text),
        (&mut v.widgets.open, p.hover, p.text),
    ] {
        w.bg_fill = fill;
        w.weak_bg_fill = fill;
        w.bg_stroke = Stroke::NONE;
        w.fg_stroke = Stroke::new(1.2, text);
        w.corner_radius = r;
        w.expansion = 0.0;
    }
    v.widgets.noninteractive.bg_stroke = Stroke::new(1.0, p.line);
    v.weak_text_color = Some(p.weak);
    v.panel_fill = p.window;
    v.window_fill = p.card;
    v.window_stroke = Stroke::new(1.0, p.line);
    v.window_corner_radius = CornerRadius::ZERO;
    v.menu_corner_radius = CornerRadius::ZERO;
    let shadow = Shadow { offset: [0, 4], blur: 24, spread: 0, color: Color32::from_black_alpha(if dark { 120 } else { 50 }) };
    v.window_shadow = shadow;
    v.popup_shadow = shadow;
    v.extreme_bg_color = p.field;
    v.text_edit_bg_color = Some(p.field);
    v.faint_bg_color = p.field;
    v.selection.bg_fill = if dark { Color32::from_rgb(38, 84, 140) } else { Color32::from_rgb(205, 225, 249) };
    v.selection.stroke = Stroke::new(1.2, if dark { Color32::WHITE } else { Color32::from_rgb(18, 72, 140) });
    v.hyperlink_color = ACCENT;
    v.indent_has_left_vline = false;
    v
}

/// A white (dark grey) panel with straight corners.
pub fn card(ui: &Ui) -> Frame {
    let p = pal(ui.visuals().dark_mode);
    Frame::NONE.fill(p.card).inner_margin(Margin::same(12)).stroke(Stroke::new(1.0, p.line))
}

pub fn title(text: &str) -> RichText {
    RichText::new(text).family(bold())
}

/// North sign: radius, and its centre's distance from the view's corner (px).
const NORTH_R: f32 = 18.0;
const NORTH_IN: f32 = 32.0;

/// The one north sign of the app and the web page (`#compass` in index.html,
/// same sizes and colours): a dark disc in the view's top right corner with a
/// red (north) and white (south) needle, no letter. `north` is a unit vector
/// on screen.
pub fn north_sign(painter: &egui::Painter, view: egui::Rect, north: egui::Vec2) {
    let c = view.right_top() + egui::vec2(-NORTH_IN, NORTH_IN);
    painter.circle(c, NORTH_R, Color32::from_black_alpha(191), Stroke::new(1.0, Color32::from_white_alpha(153)));
    let side = egui::vec2(-north.y, north.x) * 5.0;
    for (tip, fill) in [(north * 15.0, Color32::from_rgb(229, 72, 77)), (north * -15.0, Color32::WHITE)] {
        painter.add(egui::Shape::convex_polygon(vec![c + tip, c + side, c - side], fill, Stroke::NONE));
    }
}

/// The button of the action that is meant.
pub fn primary(text: &str) -> egui::Button<'static> {
    egui::Button::new(RichText::new(text.to_string()).color(Color32::WHITE)).fill(ACCENT)
}

#[cfg(test)]
mod tests {
    #[test]
    fn desktop_font_names() {
        let f = |s, k| super::parse_font(s, k).unwrap();
        assert_eq!(f("Adwaita Sans 11", 1.0).0, "Adwaita Sans");
        assert!((f("'Cantarell 11'", 1.0).1 - 14.67).abs() < 0.01);
        assert!((f("Noto Sans 10", 1.5).1 - 20.0).abs() < 0.01);
        assert!(super::parse_font("nonsense", 1.0).is_none());
    }
}
