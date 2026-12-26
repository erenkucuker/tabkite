use crate::Result;
use std::{env, ffi::OsString, os::unix::process::CommandExt, process::Command};

// Select before parsing any native options. Everything after the selector belongs to
// that engine, including `--`, stdin, MCP protocol traffic, and non-UTF8 pathnames.
pub fn arguments() -> Result<Vec<String>> {
    let mut args = env::args_os().skip(1).peekable();
    let backend = match args.peek().and_then(|s| s.to_str()) {
        Some("--backend") => {
            args.next();
            args.next()
                .ok_or("expected --backend webkit|agent-browser")?
        }
        Some(s) if s.starts_with("--backend=") => {
            let value = OsString::from(&s[10..]);
            args.next();
            value
        }
        _ => env::var_os("TABKITE_BACKEND").unwrap_or_else(|| "webkit".into()),
    };
    if backend == "agent-browser" {
        let bin = env::var_os("TABKITE_AGENT_BROWSER").unwrap_or_else(|| "agent-browser".into());
        let mut cmd = Command::new(&bin);
        cmd.args(args).env_remove("TABKITE_BACKEND");
        // Don't accidentally drive the standalone agent-browser default session.
        // Explicit --namespace or AGENT_BROWSER_NAMESPACE still takes precedence.
        if env::var_os("AGENT_BROWSER_NAMESPACE").is_none() {
            cmd.env("AGENT_BROWSER_NAMESPACE", "tabkite");
        }
        let error = cmd.exec();
        return Err(format!(
            "cannot start {bin:?}: {error}; install agent-browser or set TABKITE_AGENT_BROWSER"
        )
        .into());
    }
    if backend != "webkit" {
        return Err("expected --backend webkit|agent-browser".into());
    }
    args.map(|a| {
        a.into_string()
            .map_err(|_| "expected UTF-8 arguments".into())
    })
    .collect()
}
