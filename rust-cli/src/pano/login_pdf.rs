//! The one-page client login PDF for a
//! password-protected Export > Web bundle (the client's name and address at
//! the top left, the office's letterhead at the top right, export date,
//! project code, then URL / username / password), in the office's language.
//!
//! Content and order follow `docs/TemplateWebLogin.odt`; margins are 3.5 cm left
//! (hole punching), 2 cm elsewhere. Drawn directly with the
//! PDF standard fonts Helvetica / Helvetica-Bold (nothing embedded, no system
//! dependency). The URL is a real clickable link annotation.

use pdf_writer::types::{ActionType, AnnotationType, BorderType};
use pdf_writer::{Content, Finish, Name, Pdf, Rect, Ref, Str, TextStr};
use rand::Rng;

use crate::pano::helvetica_widths::{HELVETICA, HELVETICA_BOLD};

/// No visually ambiguous characters (0/O, 1/l/I): the client copies this by hand.
const PASSWORD_ALPHABET: &[u8] = b"ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789";

/// Intro, then the labels for address, user name and password.
fn texts(language: &str) -> [&'static str; 4] {
    match language {
        "de" => ["Der Zugang zum Online-Panorama-Viewer ist durch die folgenden Anmeldedaten geschützt.",
                 "Internetadresse", "Benutzername", "Passwort"],
        "fr" => ["L'accès au visualiseur de panoramas en ligne est protégé par les identifiants suivants.",
                 "Adresse internet", "Nom d'utilisateur", "Mot de passe"],
        "it" => ["L'accesso al visualizzatore di panorami online è protetto dalle seguenti credenziali.",
                 "Indirizzo internet", "Nome utente", "Password"],
        _ => ["Access to the online panorama viewer is protected by the following login details.",
              "Web address", "User name", "Password"],
    }
}

/// A random 14-character client-facing password (OS randomness).
pub fn generate_password() -> String {
    let mut rng = rand::rng();
    (0..14)
        .map(|_| PASSWORD_ALPHABET[rng.random_range(0..PASSWORD_ALPHABET.len())] as char)
        .collect()
}

const CM: f32 = 72.0 / 2.54;
const PAGE_W: f32 = 595.2756;
const PAGE_H: f32 = 841.8898;
/// Extra padding inside the margins.
const FRAME_PAD: f32 = 6.0;

#[derive(Clone, Copy)]
enum Font {
    Regular,
    Bold,
}

impl Font {
    fn name(self) -> Name<'static> {
        match self {
            Font::Regular => Name(b"F1"),
            Font::Bold => Name(b"F2"),
        }
    }
    fn widths(self) -> &'static [u16; 224] {
        match self {
            Font::Regular => &HELVETICA,
            Font::Bold => &HELVETICA_BOLD,
        }
    }
}

/// Text as WinAnsi bytes (Latin-1 for everything used here; anything else -> '?').
fn win_ansi(s: &str) -> Vec<u8> {
    s.chars().map(|c| if (c as u32) < 256 { c as u8 } else { b'?' }).collect()
}

fn text_width(s: &str, font: Font, size: f32) -> f32 {
    let w = font.widths();
    win_ansi(s)
        .iter()
        .map(|&b| if b >= 32 { w[(b - 32) as usize] as f32 } else { 0.0 })
        .sum::<f32>()
        * size
        / 1000.0
}

/// Greedy word wrap.
fn wrap(s: &str, font: Font, size: f32, max_w: f32) -> Vec<String> {
    let mut lines = Vec::new();
    let mut cur = String::new();
    for word in s.split_whitespace() {
        let cand = if cur.is_empty() { word.to_string() } else { format!("{cur} {word}") };
        if !cur.is_empty() && text_width(&cand, font, size) > max_w {
            lines.push(std::mem::replace(&mut cur, word.to_string()));
        } else {
            cur = cand;
        }
    }
    if !cur.is_empty() {
        lines.push(cur);
    }
    lines
}

struct Writer {
    content: Content,
}

impl Writer {
    fn text(&mut self, x: f32, baseline: f32, s: &str, font: Font, size: f32) {
        self.content.begin_text();
        self.content.set_font(font.name(), size);
        self.content.next_line(x, baseline);
        self.content.show(Str(&win_ansi(s)));
        self.content.end_text();
    }
}

/// The PDF bytes. `export_date` is preformatted (`DD.MM.YYYY`). `client`:
/// the client's name and address lines (the project's owner; empty lines
/// are left out), in the letterhead's font.
pub fn login_pdf(
    office: &crate::office::Office,
    client: &[&str],
    export_date: &str,
    project_code: &str,
    url: &str,
    username: &str,
    password: &str,
) -> Vec<u8> {
    let left = 3.5 * CM + FRAME_PAD;
    let right = PAGE_W - 2.0 * CM - FRAME_PAD;
    let width = right - left;
    let mut y = PAGE_H - 2.0 * CM - FRAME_PAD; // top of the next flowable
    let mut w = Writer { content: Content::new() };

    // Client at the top left, letterhead at the top right: both 10 pt on
    // 13 pt leading; the page goes on below the longer of the two.
    let top = y;
    let client: Vec<&str> = client.iter().map(|l| l.trim()).filter(|l| !l.is_empty()).collect();
    for (i, line) in client.iter().enumerate() {
        w.text(left, top - 10.0 - 13.0 * i as f32, line, Font::Regular, 10.0);
    }
    let [intro, url_label, user_label, password_label] = texts(office.language());
    for line in office.letterhead() {
        let size = 10.0;
        let baseline = y - size; // first baseline = top - font size
        w.text(right - text_width(line, Font::Regular, size), baseline, line, Font::Regular, size);
        y -= 13.0;
    }
    y = y.min(top - 13.0 * client.len() as f32);
    y -= 1.5 * CM;

    // Date: 11 pt, Normal leading 12, spaceAfter 6.
    w.text(left, y - 11.0, export_date, Font::Regular, 11.0);
    y -= 12.0 + 6.0;

    // Project code heading: Helvetica-Bold 13, leading 14.4, spaceAfter 18.
    w.text(left, y - 13.0, project_code, Font::Bold, 13.0);
    y -= 14.4 + 18.0;

    // Intro: 11 pt on 12 pt leading, wrapped, spaceAfter 14.
    for line in wrap(intro, Font::Regular, 11.0, width) {
        w.text(left, y - 11.0, &line, Font::Regular, 11.0);
        y -= 12.0;
    }
    y -= 14.0;

    // Credentials table: 4 cm + 11 cm columns, centred in the frame,
    // no left padding, 4 pt top/bottom padding, 11 pt text.
    let table_x = left + (width - 15.0 * CM) / 2.0;
    let value_x = table_x + 4.0 * CM;
    let rows: [(&str, &str, f32); 3] =
        [(url_label, url, 14.0), (user_label, username, 13.2), (password_label, password, 13.2)];
    let mut link_rect = None;
    for (i, (label, value, leading)) in rows.iter().enumerate() {
        let baseline = y - 4.0 - 11.0;
        w.text(table_x, baseline, label, Font::Regular, 11.0);
        if i == 0 {
            // Blue, underlined, clickable.
            let tw = text_width(value, Font::Regular, 11.0);
            w.content.set_fill_rgb(0.0, 0.0, 1.0);
            w.text(value_x, baseline, value, Font::Regular, 11.0);
            w.content.set_stroke_rgb(0.0, 0.0, 1.0);
            w.content.set_line_width(0.5);
            w.content.move_to(value_x, baseline - 1.5);
            w.content.line_to(value_x + tw, baseline - 1.5);
            w.content.stroke();
            w.content.set_fill_rgb(0.0, 0.0, 0.0);
            link_rect = Some(Rect::new(value_x, baseline - 3.0, value_x + tw, baseline + 11.0));
        } else {
            w.text(value_x, baseline, value, Font::Regular, 11.0);
        }
        y -= leading + 8.0;
    }

    let mut pdf = Pdf::new();
    let (catalog, pages, page, f1, f2, content_id, annot, info) = (
        Ref::new(1),
        Ref::new(2),
        Ref::new(3),
        Ref::new(4),
        Ref::new(5),
        Ref::new(6),
        Ref::new(7),
        Ref::new(8),
    );
    pdf.catalog(catalog).pages(pages);
    pdf.pages(pages).kids([page]).count(1);
    let mut p = pdf.page(page);
    p.media_box(Rect::new(0.0, 0.0, PAGE_W, PAGE_H));
    p.parent(pages);
    p.contents(content_id);
    p.annotations([annot]);
    {
        let mut res = p.resources();
        let mut fonts = res.fonts();
        fonts.pair(Font::Regular.name(), f1);
        fonts.pair(Font::Bold.name(), f2);
    }
    p.finish();
    let mut a = pdf.annotation(annot);
    a.subtype(AnnotationType::Link);
    a.rect(link_rect.unwrap());
    a.action().action_type(ActionType::Uri).uri(Str(url.as_bytes()));
    a.border_style().width(0.0).style(BorderType::Solid);
    a.finish();
    pdf.type1_font(f1).base_font(Name(b"Helvetica")).encoding_predefined(Name(b"WinAnsiEncoding"));
    pdf.type1_font(f2)
        .base_font(Name(b"Helvetica-Bold"))
        .encoding_predefined(Name(b"WinAnsiEncoding"));
    let title = match office.name.as_str() {
        "" => format!("Pano Viewer – {project_code}"),
        n => format!("{n} Pano Viewer – {project_code}"),
    };
    pdf.document_info(info).title(TextStr(&title));
    pdf.stream(content_id, &w.content.finish());
    pdf.finish()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn password_alphabet() {
        let p = generate_password();
        assert_eq!(p.len(), 14);
        assert!(p.bytes().all(|b| PASSWORD_ALPHABET.contains(&b)));
        assert_ne!(p, generate_password());
    }

    #[test]
    fn text_widths() {
        assert!((text_width("Gäuggelistrasse 37", Font::Regular, 10.0) - 86.15).abs() < 1e-3);
    }

    #[test]
    fn pdf_is_well_formed() {
        let office = crate::office::Office { name: "Muster".into(), company: "Muster AG".into(), language: "fr".into(), ..Default::default() };
        let b = login_pdf(&office, &["Anna Muster", "Musterweg 1", ""], "20.11.2026", "001", "https://example.com/pano/x/", "client", "abc");
        assert!(b.starts_with(b"%PDF-"));
        let s = String::from_utf8_lossy(&b);
        assert!(s.contains("/URI (https://example.com/pano/x/)"));
        assert!(s.contains("Mot de passe") && s.contains("Muster AG"));
        assert!(s.contains("WinAnsiEncoding"));
    }
}
