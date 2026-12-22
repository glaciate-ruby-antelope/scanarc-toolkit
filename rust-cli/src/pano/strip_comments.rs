//! Removes the comments from the page files of a web export. The sources in
//! `resources/web` keep theirs: they explain rules that came from real bugs.
//!
//! Only comments go: strings, template literals and regular expressions are
//! recognised, so a `//` or a quote inside one is left alone.

use std::ops::Range;

/// Position just after `needle`, searched from `from` (end of text if absent).
fn after(s: &str, from: usize, needle: &str) -> usize {
    s[from..].find(needle).map_or(s.len(), |i| from + i + needle.len())
}

/// Position just after the quoted string that starts at `i`.
fn skip_string(b: &[u8], i: usize) -> usize {
    let mut j = i + 1;
    while j < b.len() && b[j] != b[i] {
        j += if b[j] == b'\\' { 2 } else { 1 };
    }
    (j + 1).min(b.len())
}

/// Position just after the regular expression that starts at `i`.
fn skip_regex(b: &[u8], i: usize) -> usize {
    let (mut j, mut class) = (i + 1, false);
    while j < b.len() && b[j] != b'\n' {
        match b[j] {
            b'\\' => j += 1,
            b'[' => class = true,
            b']' => class = false,
            b'/' if !class => return j + 1,
            _ => {}
        }
        j += 1;
    }
    j.min(b.len())
}

/// Text of a template literal from `i`: the position after its closing
/// backquote, or after a `${` (then `true`: code follows).
fn skip_template(b: &[u8], i: usize) -> (usize, bool) {
    let mut j = i;
    while j < b.len() {
        match b[j] {
            b'\\' => j += 1,
            b'`' => return (j + 1, false),
            b'$' if b.get(j + 1) == Some(&b'{') => return (j + 2, true),
            _ => {}
        }
        j += 1;
    }
    (b.len(), false)
}

/// Whether a `/` after this code starts a regular expression (else: division).
fn regex_allowed(before: &str) -> bool {
    let word = before.rsplit(|c: char| !(c.is_alphanumeric() || c == '_' || c == '$')).next().unwrap_or("");
    match before.chars().last() {
        None => true,
        Some(_) if !word.is_empty() => matches!(word, "return" | "typeof" | "case" | "in" | "of" | "delete" | "void" | "throw" | "else" | "do"),
        Some(c) => !matches!(c, ')' | ']' | '"' | '\'' | '`'),
    }
}

fn js_comments(s: &str) -> Vec<Range<usize>> {
    let b = s.as_bytes();
    let mut found = Vec::new();
    // open braces inside each `${ }` we are in
    let mut templates: Vec<usize> = Vec::new();
    // end of the last code that is neither blank nor comment
    let mut code_end = 0;
    let mut i = 0;
    while i < b.len() {
        let next = b.get(i + 1).copied();
        let start = i;
        match b[i] {
            b'/' if next == Some(b'/') => {
                i = s[i..].find('\n').map_or(s.len(), |n| i + n);
                found.push(start..i);
                continue;
            }
            b'/' if next == Some(b'*') => {
                i = after(s, i + 2, "*/");
                found.push(start..i);
                continue;
            }
            b'/' if regex_allowed(&s[..code_end]) => i = skip_regex(b, i),
            b'"' | b'\'' => i = skip_string(b, i),
            c @ (b'`' | b'}') if c == b'`' || templates.last() == Some(&0) => {
                if c == b'}' {
                    templates.pop();
                }
                let (end, code) = skip_template(b, i + 1);
                if code {
                    templates.push(0);
                }
                i = end;
            }
            c => {
                if let Some(depth) = templates.last_mut() {
                    match c {
                        b'{' => *depth += 1,
                        b'}' => *depth -= 1,
                        _ => {}
                    }
                }
                i += 1;
                if c.is_ascii_whitespace() || !s.is_char_boundary(i) {
                    continue;
                }
            }
        }
        code_end = i;
    }
    found
}

fn css_comments(s: &str) -> Vec<Range<usize>> {
    let b = s.as_bytes();
    let mut found = Vec::new();
    let mut i = 0;
    while i < b.len() {
        match b[i] {
            b'"' | b'\'' => i = skip_string(b, i),
            b'/' if b.get(i + 1) == Some(&b'*') => {
                let end = after(s, i + 2, "*/");
                found.push(i..end);
                i = end;
            }
            _ => i += 1,
        }
    }
    found
}

fn html_comments(s: &str) -> Vec<Range<usize>> {
    let mut found = Vec::new();
    let mut i = 0;
    while let Some(n) = s[i..].find('<') {
        i += n;
        let rest = &s[i..];
        if rest.starts_with("<!--") {
            let end = after(s, i + 4, "-->");
            found.push(i..end);
            i = end;
            continue;
        }
        let (close, scan): (&str, fn(&str) -> Vec<Range<usize>>) = if rest.starts_with("<script") {
            ("</script>", js_comments)
        } else if rest.starts_with("<style") {
            ("</style>", css_comments)
        } else {
            i += 1;
            continue;
        };
        let body = after(s, i, ">");
        let end = s[body..].find(close).map_or(s.len(), |n| body + n);
        found.extend(scan(&s[body..end]).into_iter().map(|r| body + r.start..body + r.end));
        i = end;
    }
    found
}

/// Cuts the comments out. A line that held nothing else goes entirely; a
/// comment between code leaves a blank (or a line break, if it had one).
fn cut(s: &str, comments: &[Range<usize>]) -> String {
    let mut out = String::with_capacity(s.len());
    let mut pos = 0;
    for c in comments {
        out.push_str(&s[pos..c.start]);
        pos = c.end;
        let rest = &s[c.end..];
        let line_end = rest.find('\n').unwrap_or(rest.len());
        if rest[..line_end].trim().is_empty() {
            out.truncate(out.trim_end_matches([' ', '\t']).len());
            pos += line_end;
            if (out.is_empty() || out.ends_with('\n')) && pos < s.len() {
                pos += 1;
            }
        } else if s[c.clone()].contains('\n') {
            out.push('\n');
        } else if !out.ends_with([' ', '\t', '\n']) && !rest.starts_with(' ') {
            out.push(' ');
        }
    }
    out.push_str(&s[pos..]);
    out
}

/// The JavaScript without its comments.
pub fn js(s: &str) -> String {
    cut(s, &js_comments(s))
}

/// The page without its comments, those of its scripts and styles included.
pub fn html(s: &str) -> String {
    cut(s, &html_comments(s))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn js_keeps_everything_but_comments() {
        assert_eq!(js("// top\na = 1; // end\n  // own line\nb = 2;\n"), "a = 1;\nb = 2;\n");
        assert_eq!(js("f(a /* x */, b);\n/* one\n two */\nc();"), "f(a , b);\nc();");
        assert_eq!(js("a/**/b"), "a b");
        assert_eq!(js("return /* x\n */ 1"), "return \n 1");
        for same in [
            r#"u = "https://x/y"; v = 'it\'s // no';"#,
            r#"t.replace(/['\s]/g, "") // 2"#.trim_end_matches(" // 2"),
            "t.split(/[/*]+/); x = a / b / c;",
            "s = `http://${a ? `//${b}` : { c: '//' }.c}/*no*/`;",
            "if (x) return /\\/\\/'/.test(y);",
            "é = 1; ü = é / 2;",
        ] {
            assert_eq!(js(same), same);
        }
        assert_eq!(js("`${a /* x */}//` // y"), "`${a }//`");
    }

    #[test]
    fn html_with_style_and_script() {
        let page = "<!-- a\n b -->\n<style>\n/* c */\np { x: \"/*\"; } /* d */\n</style>\n<p>http://x // y</p>\n<script>\n// e\nf(\"<!-- g -->\");\n</script>\n";
        let want = "<style>\np { x: \"/*\"; }\n</style>\n<p>http://x // y</p>\n<script>\nf(\"<!-- g -->\");\n</script>\n";
        assert_eq!(html(page), want);
    }

    /// The real page: no comment left, and the places the export fills in are
    /// still there. `C2S_STRIPPED=<folder>` saves the results for a look.
    #[test]
    fn the_real_page() {
        let web = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../resources/web");
        let read = |f: &str| std::fs::read_to_string(web.join(f)).unwrap();
        let (page, viewer) = (html(&read("index.html")), js(&read("viewer.js")));
        if let Some(dir) = std::env::var_os("C2S_STRIPPED") {
            let dir = std::path::Path::new(&dir);
            std::fs::write(dir.join("index.html"), &page).unwrap();
            std::fs::write(dir.join("viewer.js"), &viewer).unwrap();
        }
        for place in ["<title>Pano Viewer</title>", "<div id=\"brand\" hidden></div>", "</head>"] {
            assert_eq!(page.matches(place).count(), 1, "{place}");
        }
        for text in [&page, &viewer] {
            for mark in ["<!--", "/*", "*/", "// "] {
                assert!(!text.contains(mark), "{mark} left");
            }
        }
    }
}
