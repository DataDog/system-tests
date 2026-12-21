//! The pytest side of a run: one `./run.sh PARAMETRIC` process (one library container) serving every case of a
//! property through two FIFOs, `cases` (one JSON case per line) and `verdicts` (one JSON verdict per line).

use std::fs::{File, OpenOptions};
use std::io::{BufRead, BufReader, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, exit};
use std::sync::mpsc;
use std::thread;
use std::time::{Duration, Instant};

use ephyra::TestResult;
use serde_json::Value;

pub fn repo_root() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("../../..").canonicalize().expect("repo root")
}

/// The test file of a property, relative to the repo root.
fn test_file(property: &str) -> String {
    format!("tests/parametric/ephyra/test_{property}.py")
}

fn infra_problem(child: &mut Child, log: &Path, what: &str) -> ! {
    let _ = child.kill();
    let text = std::fs::read_to_string(log).unwrap_or_default();
    let tail: Vec<&str> = text.lines().rev().take(40).collect();
    eprintln!("{}", tail.into_iter().rev().collect::<Vec<_>>().join("\n"));
    eprintln!("ephyra_parametric: infra problem: {what} (pytest log: {}), stopping", log.display());
    exit(2);
}

/// Open `path` on a thread (opening a FIFO blocks until the other side opens it) while watching pytest.
fn open_fifo(child: &mut Child, log: &Path, path: PathBuf, write: bool) -> File {
    let (tx, rx) = mpsc::channel();
    thread::spawn(move || tx.send(OpenOptions::new().read(!write).write(write).open(path)));
    loop {
        match rx.recv_timeout(Duration::from_millis(200)) {
            Ok(file) => return file.expect("open fifo"),
            Err(mpsc::RecvTimeoutError::Timeout) => {
                if let Ok(Some(status)) = child.try_wait() {
                    infra_problem(child, log, &format!("pytest exited ({status}) before serving cases"));
                }
            },
            Err(e) => panic!("fifo opener: {e}"),
        }
    }
}

/// The running pytest process and its two FIFOs.
pub struct Server {
    child: Child,
    dir: PathBuf,
    log: PathBuf,
    cases: File,
    verdicts: BufReader<File>,
    started: Instant,
    startup: Duration,
    evaluated: u32,
    evaluating: Duration,
}

impl Server {
    /// Start `./run.sh PARAMETRIC` on the test file of `property` (TEST_LIBRARY, python by default) and wait until
    /// the test opens the FIFOs.
    pub fn start(property: &str) -> Server {
        let dir = std::env::temp_dir().join(format!("ephyra_parametric.{}", std::process::id()));
        std::fs::create_dir_all(&dir).expect("temp dir");
        for name in ["cases", "verdicts"] {
            let status = Command::new("mkfifo").arg(dir.join(name)).status().expect("mkfifo");
            assert!(status.success(), "mkfifo failed");
        }
        let log = dir.join("pytest.log");

        let started = Instant::now();
        let mut skip_build = vec![];
        if std::env::var_os("SKIP_PARAMETRIC_BUILD").is_some() {
            skip_build.push("--skip-parametric-build");
        }
        let library = std::env::var("TEST_LIBRARY").unwrap_or_else(|_| "python".to_string());
        let mut child = Command::new("./run.sh")
            .arg("PARAMETRIC")
            .args(&skip_build)
            .args([test_file(property).as_str(), "-n0", "--color=no"])
            .env("TEST_LIBRARY", &library)
            .env("EPHYRA_PARAMETRIC_LIBRARY_ENV", std::env::var("LIBRARY_ENV").unwrap_or_else(|_| "{}".into()))
            .env("EPHYRA_PARAMETRIC_PIPE", &dir)
            .stdout(File::create(&log).expect("log"))
            .stderr(File::create(dir.join("pytest.stderr.log")).expect("log"))
            .current_dir(repo_root())
            .spawn()
            .expect("spawn ./run.sh");
        let cases = open_fifo(&mut child, &log, dir.join("cases"), true);
        let verdicts = BufReader::new(open_fifo(&mut child, &log, dir.join("verdicts"), false));
        let startup = started.elapsed();
        eprintln!("ephyra_parametric: {library} library ready after {startup:.1?}, property {property}");
        Server { child, dir, log, cases, verdicts, started, startup, evaluated: 0, evaluating: Duration::ZERO }
    }

    /// Send one case and turn the verdict into a TestResult. I/O and protocol errors stop the run (exit 2): Ephyra
    /// would take a panic for a property failure and shrink it.
    pub fn evaluate(&mut self, case: Value) -> TestResult {
        let t = Instant::now();
        let line = case.to_string();
        if let Err(e) = writeln!(self.cases, "{line}").and_then(|()| self.cases.flush()) {
            infra_problem(&mut self.child, &self.log, &format!("writing case {line}: {e}"));
        }
        let mut verdict = String::new();
        match self.verdicts.read_line(&mut verdict) {
            Ok(0) => infra_problem(&mut self.child, &self.log, "pytest closed the verdicts pipe"),
            Ok(_) => {},
            Err(e) => infra_problem(&mut self.child, &self.log, &format!("reading verdict: {e}")),
        }
        self.evaluated += 1;
        self.evaluating += t.elapsed();
        let verdict: Value = serde_json::from_str(&verdict)
            .unwrap_or_else(|e| infra_problem(&mut self.child, &self.log, &format!("bad verdict {verdict:?}: {e}")));
        if let Some(reason) = verdict.get("discard").and_then(Value::as_str) {
            return TestResult::discard(reason);
        }
        match verdict.get("ok").and_then(Value::as_bool) {
            Some(true) => TestResult::Pass,
            Some(false) => {
                eprintln!("ephyra_parametric: {line} FAILED: {}", verdict["message"].as_str().unwrap_or(""));
                // the constant kind is the message: failures of one kind share one shrink signature
                TestResult::fail(verdict["kind"].as_str().unwrap_or("property failed"))
            },
            None => infra_problem(&mut self.child, &self.log, &format!("case {line} raised {}", verdict["error"])),
        }
    }

    /// Close the cases FIFO (EOF: the test returns and pytest exits), print the timings and exit: 0 if the
    /// property `passed`, 1 if not, 2 if pytest failed.
    pub fn finish(self, passed: bool) -> ! {
        let Server { mut child, dir, log, cases, started, startup, evaluated, evaluating, .. } = self;
        drop(cases);
        let status = child.wait().expect("wait pytest");
        println!(
            "timings: startup {startup:.1?}, {evaluated} cases in {evaluating:.1?} ({:.1?} per case), total {:.1?}",
            evaluating / evaluated.max(1),
            started.elapsed()
        );
        if !status.success() {
            eprintln!("ephyra_parametric: pytest exited with {status} (log: {})", log.display());
            exit(2);
        }
        let _ = std::fs::remove_dir_all(&dir);
        exit(if passed { 0 } else { 1 });
    }
}
