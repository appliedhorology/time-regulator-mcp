// Generates the index of embedded calendar JSON files (one include_str! each),
// so the engine parses only the calendar a request asks for.
use std::{env, fs, path::PathBuf};

fn index(dir: &str, name: &str) -> String {
    let root = PathBuf::from(env::var("CARGO_MANIFEST_DIR").unwrap()).join("data/calendars").join(dir);
    println!("cargo:rerun-if-changed={}", root.display());
    let mut files: Vec<_> = fs::read_dir(&root)
        .unwrap_or_else(|e| panic!("{}: {e}", root.display()))
        .map(|e| e.unwrap().path())
        .filter(|p| p.extension().map_or(false, |x| x == "json"))
        .collect();
    files.sort();
    let mut s = format!("pub static {name}: &[(&str, &str)] = &[\n");
    for f in files {
        let code = f.file_stem().unwrap().to_str().unwrap();
        s += &format!("    ({code:?}, include_str!({:?})),\n", f.display().to_string());
    }
    s + "];\n"
}

fn main() {
    let out = PathBuf::from(env::var("OUT_DIR").unwrap()).join("calendar_index.rs");
    fs::write(out, index("holidays", "HOLIDAY_FILES") + &index("exchanges", "EXCHANGE_FILES")).unwrap();
    println!("cargo:rerun-if-changed=build.rs");
}
