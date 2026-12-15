//! End-to-end tests: run the VM binary on the compiled programs in `tests/e2e/programs`
//! and compare its behaviour with the expectations in the `.test` files next to them.
//!
//! Every `<name>.test` belongs to a `<name>.cl0` (and is documented by `<name>.pl0` or
//! `<name>.cl0asm`). Each `=== case` in a `.test` file becomes its own test, named
//! `<dir>/<name> :: <case>`, so you can filter with e.g. `cargo test --test e2e -- beck/`.
//!
//! The file format is described in `tests/e2e/README.md`.
//! Set `PL0_VM=/path/to/vm` to run the tests against another VM binary.

use libtest_mimic::{Arguments, Failed, Trial};
use std::collections::BTreeMap;
use std::fs;
use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::thread;
use std::time::{Duration, Instant};

const DEFAULT_TIMEOUT_SECS: u64 = 10;
/// stdout/stderr beyond this size is discarded (protects against endless output loops)
const MAX_CAPTURE: usize = 1 << 20;

fn programs_dir() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/e2e/programs")
}

fn vm_binary() -> PathBuf {
    std::env::var_os("PL0_VM")
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from(env!("CARGO_BIN_EXE_pl0_vm_rs")))
}

// ------------------------------------------------------------------------------------
// .test file format
// ------------------------------------------------------------------------------------

#[derive(Debug, Clone, Default)]
struct Case {
    name: String,
    meta: BTreeMap<String, String>,
    blocks: BTreeMap<String, String>,
}

#[derive(Debug, Clone)]
struct TestFile {
    header: BTreeMap<String, String>,
    cases: Vec<Case>,
}

const KNOWN_HEADER_KEYS: &[&str] = &["description", "source", "compile", "r24"];
const KNOWN_CASE_KEYS: &[&str] = &["args", "exit", "timeout", "stdin-no-newline", "r24"];
const KNOWN_BLOCKS: &[&str] = &[
    "stdin",
    "stdout",
    "stdout-prefix",
    "stdout-contains",
    "stdout-not-contains",
];

fn parse_test_file(text: &str) -> Result<TestFile, String> {
    let mut header = BTreeMap::new();
    let mut cases: Vec<Case> = Vec::new();
    // (block name, lines, explicitly terminated by `--- end`)
    let mut block: Option<String> = None;
    let mut block_lines: BTreeMap<String, Vec<String>> = BTreeMap::new();
    let mut explicit_end: Vec<String> = Vec::new();

    fn finish(case: &mut Case, lines: &mut BTreeMap<String, Vec<String>>, explicit: &mut Vec<String>) {
        for (name, mut l) in std::mem::take(lines) {
            if !explicit.contains(&name) {
                while l.last().is_some_and(|s| s.trim().is_empty()) {
                    l.pop();
                }
            }
            case.blocks.insert(name, l.iter().map(|s| format!("{s}\n")).collect());
        }
        explicit.clear();
    }

    for (i, line) in text.lines().enumerate() {
        let lineno = i + 1;
        if let Some(name) = line.strip_prefix("=== ") {
            if let Some(c) = cases.last_mut() {
                finish(c, &mut block_lines, &mut explicit_end);
            }
            cases.push(Case { name: name.trim().to_string(), ..Default::default() });
            block = None;
        } else if line.trim() == "--- end" && !cases.is_empty() {
            if let Some(b) = block.take() {
                explicit_end.push(b);
            }
        } else if let (Some(name), false) = (line.strip_prefix("--- "), cases.is_empty()) {
            let name = name.trim().to_string();
            if !KNOWN_BLOCKS.contains(&name.as_str()) {
                return Err(format!("line {lineno}: unknown block `--- {name}`"));
            }
            block_lines.insert(name.clone(), Vec::new());
            block = Some(name);
        } else if let Some(b) = &block {
            block_lines.get_mut(b).unwrap().push(line.to_string());
        } else if line.starts_with('#') || line.trim().is_empty() {
            continue;
        } else {
            let Some((key, value)) = line.split_once(':') else {
                return Err(format!("line {lineno}: expected `key: value`, got `{line}`"));
            };
            let (key, value) = (key.trim().to_string(), value.trim().to_string());
            match cases.last_mut() {
                None if KNOWN_HEADER_KEYS.contains(&key.as_str()) => {
                    header.insert(key, value);
                }
                Some(c) if KNOWN_CASE_KEYS.contains(&key.as_str()) => {
                    c.meta.insert(key, value);
                }
                _ => return Err(format!("line {lineno}: unknown key `{key}`")),
            }
        }
    }
    if let Some(c) = cases.last_mut() {
        finish(c, &mut block_lines, &mut explicit_end);
    }
    if cases.is_empty() {
        return Err("no `=== case` in file".into());
    }
    Ok(TestFile { header, cases })
}

// ------------------------------------------------------------------------------------
// running the VM
// ------------------------------------------------------------------------------------

struct Outcome {
    stdout: String,
    stderr: String,
    /// None = killed by signal
    code: Option<i32>,
    timed_out: bool,
}

fn read_capped(mut r: impl Read + Send + 'static) -> thread::JoinHandle<Vec<u8>> {
    thread::spawn(move || {
        let mut out = Vec::new();
        let mut buf = [0u8; 8192];
        while let Ok(n) = r.read(&mut buf) {
            if n == 0 {
                break;
            }
            if out.len() < MAX_CAPTURE {
                out.extend_from_slice(&buf[..n]);
            }
        }
        out
    })
}

fn run_vm(args: &[String], stdin: Vec<u8>, timeout: Duration) -> Result<Outcome, String> {
    let mut child = Command::new(vm_binary())
        .args(args)
        // messages of the VM in a fixed language
        .env("LANG", "en_US.UTF-8")
        .env("LC_ALL", "en_US.UTF-8")
        .env_remove("RUST_BACKTRACE")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|e| format!("could not start VM {}: {e}", vm_binary().display()))?;

    let mut child_stdin = child.stdin.take().unwrap();
    // the VM may exit without reading everything -> ignore write errors (broken pipe)
    let writer = thread::spawn(move || {
        let _ = child_stdin.write_all(&stdin);
    });
    let out = read_capped(child.stdout.take().unwrap());
    let err = read_capped(child.stderr.take().unwrap());

    let deadline = Instant::now() + timeout;
    let mut timed_out = false;
    let status = loop {
        if let Some(status) = child.try_wait().map_err(|e| e.to_string())? {
            break status;
        }
        if Instant::now() >= deadline {
            timed_out = true;
            let _ = child.kill();
            break child.wait().map_err(|e| e.to_string())?;
        }
        thread::sleep(Duration::from_millis(5));
    };
    let _ = writer.join();
    Ok(Outcome {
        stdout: String::from_utf8_lossy(&out.join().unwrap()).into_owned(),
        stderr: String::from_utf8_lossy(&err.join().unwrap()).into_owned(),
        code: status.code(),
        timed_out,
    })
}

// ------------------------------------------------------------------------------------
// checking a case
// ------------------------------------------------------------------------------------

fn show(s: &str) -> String {
    const MAX: usize = 3000;
    if s.len() > MAX {
        let mut end = MAX;
        while !s.is_char_boundary(end) {
            end -= 1;
        }
        format!("{}\n... ({} bytes total)", &s[..end], s.len())
    } else {
        s.to_string()
    }
}

fn line_diff(expected: &str, actual: &str) -> String {
    let (e, a): (Vec<_>, Vec<_>) = (expected.lines().collect(), actual.lines().collect());
    let mut out = String::new();
    for i in 0..e.len().max(a.len()) {
        let (el, al) = (e.get(i), a.get(i));
        if el != al {
            out += &format!(
                "first difference in line {}:\n  expected: {}\n  actual:   {}\n",
                i + 1,
                el.map_or("<end of output>".into(), |s| format!("{s:?}")),
                al.map_or("<end of output>".into(), |s| format!("{s:?}")),
            );
            break;
        }
    }
    if out.is_empty() && expected != actual {
        out = "difference only in trailing newline / line endings\n".into();
    }
    out
}

fn run_case(cl0: &Path, case: &Case) -> Result<(), Failed> {
    let cl0_str = cl0.to_string_lossy().to_string();
    let stem = cl0_str.strip_suffix(".cl0").unwrap_or(&cl0_str).to_string();
    let args: Vec<String> = match case.meta.get("args") {
        Some(a) => a
            .split_whitespace()
            .map(|s| s.replace("{cl0-stem}", &stem).replace("{cl0}", &cl0_str))
            .collect(),
        None => vec![cl0_str.clone()],
    };
    let mut stdin = case.blocks.get("stdin").cloned().unwrap_or_default();
    if case.meta.get("stdin-no-newline").map(String::as_str) == Some("yes") {
        stdin = stdin.strip_suffix('\n').unwrap_or(&stdin).to_string();
    }
    let timeout = case
        .meta
        .get("timeout")
        .map(|t| t.parse::<u64>().map_err(|e| format!("invalid timeout `{t}`: {e}")))
        .transpose()?
        .unwrap_or(DEFAULT_TIMEOUT_SECS);

    let o = run_vm(&args, stdin.into_bytes(), Duration::from_secs(timeout))?;
    let mut problems = Vec::new();

    if o.timed_out {
        problems.push(format!("VM did not terminate within {timeout}s (endless loop?) and was killed"));
    }
    if o.stderr.contains("panicked at") {
        problems.push("VM panicked (crash instead of a proper error)".to_string());
    }
    if !o.timed_out {
        let exit = case.meta.get("exit").map(String::as_str).unwrap_or("success");
        let ok = match (exit, o.code) {
            ("any", _) => true,
            ("success", Some(0)) => true,
            ("failure", Some(c)) => c != 0,
            ("success" | "failure", _) => false,
            (n, c) => {
                let n: i32 = n.parse().map_err(|_| format!("invalid exit `{n}` (success|failure|any|<code>)"))?;
                c == Some(n)
            }
        };
        if !ok {
            let got = o.code.map_or("killed by signal".to_string(), |c| format!("exit code {c}"));
            problems.push(format!("expected exit `{exit}`, got {got}"));
        }
    }
    if let Some(exp) = case.blocks.get("stdout") {
        if &o.stdout != exp {
            problems.push(format!("stdout differs\n{}--- expected stdout\n{}", line_diff(exp, &o.stdout), show(exp)));
        }
    }
    if let Some(prefix) = case.blocks.get("stdout-prefix") {
        if !o.stdout.starts_with(prefix.as_str()) {
            problems.push(format!("stdout does not start with\n{}", show(prefix)));
        }
    }
    for needle in case.blocks.get("stdout-contains").into_iter().flat_map(|b| b.lines()) {
        if !needle.is_empty() && !o.stdout.contains(needle) {
            problems.push(format!("stdout does not contain {needle:?}"));
        }
    }
    for needle in case.blocks.get("stdout-not-contains").into_iter().flat_map(|b| b.lines()) {
        if !needle.is_empty() && o.stdout.lines().any(|l| l.trim() == needle) {
            problems.push(format!("stdout contains the line {needle:?}, which it must not"));
        }
    }

    if problems.is_empty() {
        Ok(())
    } else {
        Err(format!(
            "{}\n\n--- command\n{} {}\n--- actual stdout\n{}--- actual stderr\n{}",
            problems.join("\n"),
            vm_binary().display(),
            args.join(" "),
            show(&o.stdout),
            show(&o.stderr),
        )
        .into())
    }
}

// ------------------------------------------------------------------------------------
// collecting tests
// ------------------------------------------------------------------------------------

fn collect(dir: &Path, out: &mut Vec<PathBuf>) {
    let mut entries: Vec<_> = fs::read_dir(dir).expect("programs dir missing").flatten().map(|e| e.path()).collect();
    entries.sort();
    for p in entries {
        if p.is_dir() {
            collect(&p, out);
        } else {
            out.push(p);
        }
    }
}

fn main() {
    let args = Arguments::from_args();
    let root = programs_dir();
    let mut files = Vec::new();
    collect(&root, &mut files);

    let mut trials = Vec::new();
    let mut structure_errors = Vec::new();

    for f in &files {
        let rel = f.strip_prefix(&root).unwrap().to_string_lossy().replace('\\', "/");
        let name = f.file_name().unwrap().to_string_lossy().to_string();
        let base = f.with_extension("");
        // every source / binary must have a .test file
        if (name.ends_with(".cl0") || name.ends_with(".cl0asm") || name.ends_with(".pl0"))
            && !name.ends_with(".compat.pl0")
            && !base.with_extension("test").exists()
        {
            structure_errors.push(format!("{rel}: no matching .test file"));
        }
        if !name.ends_with(".test") {
            continue;
        }
        let id = rel.strip_suffix(".test").unwrap().to_string();
        let cl0 = base.with_extension("cl0");
        if !cl0.exists() {
            structure_errors.push(format!("{rel}: missing {} (run tests/e2e/tools/pl0test.py build)", id.clone() + ".cl0"));
            continue;
        }
        if !base.with_extension("pl0").exists() && !base.with_extension("cl0asm").exists() {
            structure_errors.push(format!("{rel}: no documented source (.pl0 or .cl0asm)"));
        }
        let parsed = fs::read_to_string(f).map_err(|e| e.to_string()).and_then(|t| parse_test_file(&t));
        let tf = match parsed {
            Ok(tf) => tf,
            Err(e) => {
                structure_errors.push(format!("{rel}: {e}"));
                continue;
            }
        };
        if !tf.header.contains_key("description") {
            structure_errors.push(format!("{rel}: missing `description:`"));
        }
        for case in tf.cases {
            let cl0 = cl0.clone();
            trials.push(Trial::test(format!("{id} :: {}", case.name), move || run_case(&cl0, &case)));
        }
    }

    trials.push(Trial::test("structure :: every program is complete and documented", move || {
        if structure_errors.is_empty() {
            Ok(())
        } else {
            Err(structure_errors.join("\n").into())
        }
    }));

    libtest_mimic::run(&args, trials).exit();
}
