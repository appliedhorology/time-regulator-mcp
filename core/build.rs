// Generates the index of embedded calendar JSON files (one include_str! each),
// so the engine parses only the calendar a request asks for. Exchange aliases
// and the list of codes are resolved here, so lookups never parse a file.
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

/// Exchange files with their aliases, plus the text used in "supported" messages.
fn exchanges() -> String {
    let root = PathBuf::from(env::var("CARGO_MANIFEST_DIR").unwrap()).join("data/calendars/exchanges");
    let mut files: Vec<_> = fs::read_dir(&root)
        .unwrap_or_else(|e| panic!("{}: {e}", root.display()))
        .map(|e| e.unwrap().path())
        .filter(|p| p.extension().map_or(false, |x| x == "json"))
        .collect();
    files.sort();
    let mut table = String::from("pub static EXCHANGE_FILES: &[(&str, &[&str], &str)] = &[\n");
    let mut codes = Vec::new();
    for f in files {
        let mic = f.file_stem().unwrap().to_str().unwrap().to_string();
        let v: serde_json::Value = serde_json::from_str(&fs::read_to_string(&f).unwrap()).unwrap();
        let aliases: Vec<String> = v["aliases"].as_array().unwrap().iter().map(|a| a.as_str().unwrap().to_string()).collect();
        table += &format!("    ({mic:?}, &{aliases:?}, include_str!({:?})),\n", f.display().to_string());
        codes.push(if aliases.is_empty() { mic } else { format!("{mic} ({})", aliases.join(", ")) });
    }
    table + "];\n" + &format!("pub static EXCHANGE_CODES: &str = {:?};\n", codes.join(", "))
}

fn main() {
    let out = PathBuf::from(env::var("OUT_DIR").unwrap()).join("calendar_index.rs");
    fs::write(out, index("holidays", "HOLIDAY_FILES") + &exchanges()).unwrap();
    println!("cargo:rerun-if-changed=build.rs");
}
