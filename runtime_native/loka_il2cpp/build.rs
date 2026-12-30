use std::env;
use std::path::PathBuf;

fn main() {
    println!("cargo:rerun-if-changed=exports.def");
    let target = env::var("TARGET").unwrap_or_default();
    if target.contains("windows-msvc") {
        let dir = PathBuf::from(env::var("CARGO_MANIFEST_DIR").unwrap());
        let def = dir.join("exports.def");
        println!("cargo:rustc-cdylib-link-arg=/DEF:{}", def.display());
    }
}
