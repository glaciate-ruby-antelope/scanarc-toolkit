//! `c2s` -- cloud2section CLI in Rust (stage 2, in progress; not shipped).
//!
//! Subcommands implemented so far are the ones whose output is proven
//! identical to the Python CLI by tests/test_rust_cli_*.py:
//!
//!   c2s dump-project <toml>   load the project, print it + derived rules as JSON

use std::path::PathBuf;
use std::process::ExitCode;

fn main() -> ExitCode {
    let args: Vec<String> = std::env::args().skip(1).collect();
    match args.first().map(String::as_str) {
        Some("dump-project") if args.len() == 2 => match c2s::project::load_project(&PathBuf::from(&args[1])) {
            Ok(p) => {
                println!("{}", serde_json::to_string_pretty(&c2s::project::dump(&p)).unwrap());
                ExitCode::SUCCESS
            }
            Err(e) => {
                println!("{}", serde_json::json!({"error": e.to_string()}));
                ExitCode::from(1)
            }
        },
        _ => {
            eprintln!("usage: c2s dump-project <project.toml>");
            ExitCode::from(2)
        }
    }
}
