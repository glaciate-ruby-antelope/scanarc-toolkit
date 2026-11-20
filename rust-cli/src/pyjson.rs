//! Python `json` semantics: `json.dumps(v, indent=2, ensure_ascii=False)`
//! byte for byte (floats via `repr`), and `==` on loaded JSON (1 == 1.0).

use crate::pyval::py_float_repr;
use serde_json::Value as J;

fn esc(s: &str, out: &mut String) {
    out.push('"');
    for c in s.chars() {
        match c {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            '\u{8}' => out.push_str("\\b"),
            '\u{c}' => out.push_str("\\f"),
            c if (c as u32) < 0x20 => out.push_str(&format!("\\u{:04x}", c as u32)),
            c => out.push(c),
        }
    }
    out.push('"');
}

fn num(n: &serde_json::Number) -> String {
    if n.is_f64() {
        let f = n.as_f64().unwrap();
        if f.is_nan() {
            "NaN".into()
        } else if f.is_infinite() {
            if f > 0.0 { "Infinity".into() } else { "-Infinity".into() }
        } else {
            py_float_repr(f)
        }
    } else {
        n.to_string()
    }
}

fn dump(v: &J, level: usize, out: &mut String) {
    let pad = |l: usize| "  ".repeat(l);
    match v {
        J::Null => out.push_str("null"),
        J::Bool(b) => out.push_str(if *b { "true" } else { "false" }),
        J::Number(n) => out.push_str(&num(n)),
        J::String(s) => esc(s, out),
        J::Array(a) if a.is_empty() => out.push_str("[]"),
        J::Object(o) if o.is_empty() => out.push_str("{}"),
        J::Array(a) => {
            out.push_str("[\n");
            for (i, x) in a.iter().enumerate() {
                if i > 0 {
                    out.push_str(",\n");
                }
                out.push_str(&pad(level + 1));
                dump(x, level + 1, out);
            }
            out.push('\n');
            out.push_str(&pad(level));
            out.push(']');
        }
        J::Object(o) => {
            out.push_str("{\n");
            for (i, (k, x)) in o.iter().enumerate() {
                if i > 0 {
                    out.push_str(",\n");
                }
                out.push_str(&pad(level + 1));
                esc(k, out);
                out.push_str(": ");
                dump(x, level + 1, out);
            }
            out.push('\n');
            out.push_str(&pad(level));
            out.push('}');
        }
    }
}

/// `json.dumps(v, indent=2, ensure_ascii=False)`.
pub fn dumps_indent2(v: &J) -> String {
    let mut out = String::new();
    dump(v, 0, &mut out);
    out
}

/// Python `==` between two loaded JSON values (numbers compare by value,
/// so `1 == 1.0`; bools are NOT numbers in JSON-loaded data here because
/// Python's `True == 1` would only matter for hand-edited files).
pub fn py_eq(a: &J, b: &J) -> bool {
    match (a, b) {
        (J::Number(x), J::Number(y)) => match (x.as_i64(), y.as_i64(), x.as_u64(), y.as_u64()) {
            (Some(p), Some(q), _, _) => p == q,
            (_, _, Some(p), Some(q)) => p == q,
            _ => x.as_f64() == y.as_f64(),
        },
        (J::Bool(x), J::Number(_)) | (J::Number(_), J::Bool(x)) => {
            let n = if let J::Number(n) = if matches!(a, J::Number(_)) { a } else { b } { n.as_f64() } else { None };
            n == Some(if *x { 1.0 } else { 0.0 })
        }
        (J::Array(x), J::Array(y)) => x.len() == y.len() && x.iter().zip(y).all(|(p, q)| py_eq(p, q)),
        (J::Object(x), J::Object(y)) => x.len() == y.len() && x.iter().all(|(k, v)| y.get(k).is_some_and(|w| py_eq(v, w))),
        _ => a == b,
    }
}
