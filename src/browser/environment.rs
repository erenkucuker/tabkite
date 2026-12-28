use super::{Dormer, Result};
use serde_json::{Value, json};
use std::{
    collections::HashMap,
    env, fs,
    ops::RangeInclusive,
    os::unix::fs::DirBuilderExt,
    time::{SystemTime, UNIX_EPOCH},
};

pub(super) const COMMANDS: &[&str] = &[
    "cookies",
    "storage",
    "set",
    "screenshot",
    "events",
    "console",
    "errors",
    "network",
    "pushstate",
];

pub(super) fn run(d: &mut Dormer, tab: &str, op: &str, args: &[String]) -> Result<String> {
    match op {
        "set" => {
            let args = match args {
                [dash, rest @ ..] if dash == "--" => rest,
                _ => args,
            };
            let (w, h) = match args {
                [setting, w, h] if setting == "viewport" => (w, h),
                _ => return Err("WebKit supports set viewport WIDTH HEIGHT (no scale)".into()),
            };
            let dimension = |n: &str| {
                n.parse::<u32>()
                    .ok()
                    .filter(|n| (1..=4096).contains(n))
                    .ok_or("viewport dimensions must be integers in 1..4096")
            };
            d.call(
                tab,
                "resize",
                json!({"width":dimension(w)?,"height":dimension(h)?}),
            )?;
            Ok("OK".into())
        }
        "screenshot" => screenshot(d, tab, args),
        "events" if args.is_empty() => {
            let reply = d.call(tab, "events", json!({}))?;
            Ok(serde_json::to_string(
                reply["events"].as_array().ok_or("missing WebKit events")?,
            )?)
        }
        "events" => Err("events takes no arguments".into()),
        "cookies" => cookies(d, tab, args),
        "console" | "errors" | "network" => trace(d, tab, op, args),
        "storage" | "pushstate" => script(d, tab, op, args).map(display),
        _ => unreachable!(),
    }
}

fn display(value: Value) -> String {
    match value {
        Value::String(s) => s,
        _ => value.to_string(),
    }
}

fn script(d: &mut Dormer, tab: &str, op: &str, args: &[String]) -> Result<Value> {
    let js = include_str!("environment.js");
    d.eval(tab, &format!("({js})({}, {})", json!(op), json!(args)))
}

#[derive(Default)]
struct Screenshot {
    path: Option<usize>,
    full_page: bool,
    clip: Option<[f64; 4]>,
}

fn screenshot_options(mut args: &[String]) -> Result<Screenshot> {
    let mut options = Screenshot::default();
    let count = args.len();
    while let Some((flag, rest)) = args.split_first() {
        match flag.as_str() {
            "--full-page" if !options.full_page => options.full_page = true,
            "--clip" if options.clip.is_none() && rest.len() >= 4 => {
                let mut clip = [0.0_f64; 4];
                for (n, arg) in clip.iter_mut().zip(rest) {
                    *n = arg.parse()?;
                    if !n.is_finite() || *n < 0.0 {
                        return Err("expected nonnegative finite screenshot coordinates".into());
                    }
                }
                if clip[2] == 0.0 || clip[3] == 0.0 {
                    return Err("expected positive screenshot width and height".into());
                }
                options.clip = Some(clip);
                args = &rest[4..];
                continue;
            }
            "--" if rest.len() == 1 && !rest[0].is_empty() => options.path = Some(count - 1),
            path if rest.is_empty() && !path.is_empty() && !path.starts_with('-') => {
                options.path = Some(count - 1)
            }
            _ => return Err("screenshot [--full-page] [--clip X Y W H] [--] [PATH]".into()),
        }
        if options.path.is_some() {
            break;
        }
        args = rest;
    }
    Ok(options)
}

// CLI path normalization and MCP policy must use the same grammar as capture.
pub(crate) fn screenshot_path_index(args: &[String]) -> Option<usize> {
    screenshot_options(args).ok()?.path
}

fn screenshot(d: &mut Dormer, tab: &str, args: &[String]) -> Result<String> {
    let options = screenshot_options(args)?;
    let path = match options.path {
        Some(i) => std::path::absolute(&args[i])?,
        None => {
            // Dormer writes exclusively but with the process umask. Keep automatic captures private.
            let id = SystemTime::now().duration_since(UNIX_EPOCH)?.as_nanos();
            let dir = env::temp_dir().join(format!("tabkite-{}-{id}", std::process::id()));
            fs::DirBuilder::new().mode(0o700).create(&dir)?;
            dir.join("screenshot.png")
        }
    };
    let mut params = json!({"output":path});
    if options.full_page {
        params["fullPage"] = true.into();
    }
    if let Some(clip) = options.clip {
        params["clip"] = json!(clip);
    }
    let capture = d.call(tab, "capture", params);
    if capture.is_err() && options.path.is_none() {
        let _ = fs::remove_dir(path.parent().unwrap());
    }
    let output = capture?;
    Ok(output["screenshotPath"]
        .as_str()
        .ok_or("no screenshot path")?
        .into())
}

fn cookie_store(d: &mut Dormer, tab: &str) -> Result<Vec<Value>> {
    let mut reply = d.call(tab, "cookies", json!({}))?;
    match reply["cookies"].take() {
        Value::Array(cookies) => Ok(cookies),
        _ => Err("missing WebKit cookie store".into()),
    }
}

fn cookies(d: &mut Dormer, tab: &str, args: &[String]) -> Result<String> {
    let (op, args) = args
        .split_first()
        .map_or(("get", &[][..]), |(op, args)| (op.as_str(), args));
    match op {
        "get" if args.is_empty() => return Ok(serde_json::to_string(&cookie_store(d, tab)?)?),
        "set" => {
            let expected = script(d, tab, "cookies", args)?;
            let found = cookie_store(d, tab)?.into_iter().find(|c| {
                c["name"] == expected["name"]
                    && c["path"] == expected["path"]
                    && c["domain"]
                        .as_str()
                        .is_some_and(|s| s.trim_start_matches('.') == expected["host"])
            });
            let ok = match found {
                None => expected["expired"] == true,
                Some(c) => {
                    expected["expired"] == false
                        && c["httpOnly"] == false
                        && c["value"] == expected["value"]
                        && c["secure"] == expected["secure"]
                }
            };
            if !ok {
                return Err(
                    "WebKit rejected the cookie; only script-writable cookies are supported".into(),
                );
            }
        }
        "clear" if args.is_empty() => {
            let store = cookie_store(d, tab)?;
            if store.is_empty() {
                return Ok("OK".into());
            }
            let host = d.eval(tab, "location.hostname")?;
            let mut deletes = Vec::with_capacity(store.len());
            // Never feed other hosts' data, HttpOnly cookies or stored values to the page.
            for c in store {
                let name = c["name"].as_str().ok_or("missing cookie name")?;
                let path = c["path"].as_str().ok_or("missing cookie path")?;
                let domain = c["domain"].as_str().ok_or("missing cookie domain")?;
                if c["httpOnly"] != false || domain.trim_start_matches('.') != host {
                    return Err("WebKit cannot clear HttpOnly or other-host cookies; close the tab to discard its store".into());
                }
                if name.contains([';', '=', '\r', '\n']) || path.contains([';', '\r', '\n']) {
                    return Err("invalid cookie name or path for document.cookie".into());
                }
                let mut delete = format!("{name}=; Max-Age=0; Path={path}");
                if domain.starts_with('.') {
                    delete.push_str("; Domain=");
                    delete.push_str(domain);
                }
                if c["secure"] == true {
                    delete.push_str("; Secure");
                }
                deletes.push(delete);
            }
            script(d, tab, "clearCookies", &deletes)?;
            if !cookie_store(d, tab)?.is_empty() {
                return Err("WebKit could not clear every cookie; inspect cookies get".into());
            }
        }
        _ => return Err("cookies [get | set NAME VALUE [options] | clear]".into()),
    }
    Ok("OK".into())
}

// Dormer only clears an entire trace. On explicit clears preserve the other streams,
// including independent read positions in the shared console/error buffer.
pub(super) type Logs = HashMap<String, Saved>;

#[derive(Default)]
pub(super) struct Saved {
    console: Vec<Value>,
    messages_from: usize,
    errors_from: usize,
    requests: Vec<Value>,
}

impl Saved {
    fn clear(&mut self, op: &str, messages: &mut Vec<Value>, requests: &mut Vec<Value>) {
        self.console.append(messages);
        match op {
            "console" => self.messages_from = self.console.len(),
            "errors" => self.errors_from = self.console.len(),
            _ => (),
        }
        let drop = self
            .messages_from
            .min(self.errors_from)
            .max(self.console.len().saturating_sub(1000));
        self.console.drain(..drop);
        self.messages_from = self.messages_from.saturating_sub(drop);
        self.errors_from = self.errors_from.saturating_sub(drop);
        if op == "network" {
            self.requests.clear();
        } else {
            self.requests.append(requests);
            self.requests
                .drain(..self.requests.len().saturating_sub(1000));
        }
    }
}

#[derive(Default)]
struct Query<'a> {
    clear: bool,
    url: Option<&'a str>,
    types: Option<&'a str>,
    status: Option<RangeInclusive<u64>>,
}

impl<'a> Query<'a> {
    fn parse(op: &str, args: &'a [String]) -> Result<Self> {
        let mut query = Self::default();
        let mut args = args.iter().map(String::as_str);
        if op == "network" && args.next() != Some("requests") {
            return Err("WebKit supports network requests only".into());
        }
        while let Some(flag) = args.next() {
            let mut value = || {
                args.next()
                    .filter(|s| !s.is_empty() && !s.starts_with("--"))
                    .ok_or_else(|| format!("missing value for {flag}"))
            };
            match flag {
                "--clear" if !query.clear => query.clear = true,
                "--filter" if op == "network" && query.url.is_none() => query.url = Some(value()?),
                "--type" if op == "network" && query.types.is_none() => {
                    query.types = Some(value()?)
                }
                "--status" if op == "network" && query.status.is_none() => {
                    query.status = Some(status_range(value()?)?)
                }
                "--method" if op == "network" => {
                    return Err("WebKit trace has no HTTP method".into());
                }
                "--" if args.len() == 0 => break,
                _ => return Err(format!("unsupported or repeated {op} option: {flag}").into()),
            }
        }
        if query.clear && (query.url.is_some() || query.types.is_some() || query.status.is_some()) {
            return Err("network requests --clear takes no filters".into());
        }
        Ok(query)
    }

    fn matches(&self, entry: &Value) -> bool {
        self.url
            .is_none_or(|s| entry["url"].as_str().is_some_and(|url| url.contains(s)))
            && self.types.is_none_or(|types| {
                types.split(',').any(|t| {
                    entry["type"]
                        == match t.trim() {
                            "xhr" => "xmlhttprequest",
                            "document" => "navigation",
                            "image" => "img",
                            other => other,
                        }
                })
            })
            && self
                .status
                .as_ref()
                .is_none_or(|range| entry["status"].as_u64().is_some_and(|s| range.contains(&s)))
    }
}

fn status_range(value: &str) -> Result<RangeInclusive<u64>> {
    let err = "expected HTTP status, class or range (200, 2xx, 400-499)";
    let code = |s: &str| {
        s.parse::<u64>()
            .ok()
            .filter(|n| s.len() == 3 && (100..=599).contains(n))
            .ok_or(err)
    };
    if let Some(class) = value.strip_suffix("xx") {
        let start = code(&format!("{class}00"))?;
        return Ok(start..=start + 99);
    }
    let (lo, hi) = value.split_once('-').unwrap_or((value, value));
    let range = code(lo)?..=code(hi)?;
    if range.is_empty() {
        return Err(err.into());
    }
    Ok(range)
}

fn trace(d: &mut Dormer, tab: &str, op: &str, args: &[String]) -> Result<String> {
    let query = Query::parse(op, args)?;
    let mut reply = d.call(tab, "trace", json!({"clear":query.clear}))?;
    let (Value::Array(mut console), Value::Array(mut requests)) = (
        reply["consoleEntries"].take(),
        reply["networkEntries"].take(),
    ) else {
        return Err("missing WebKit trace".into());
    };
    if query.clear {
        d.logs
            .entry(tab.into())
            .or_default()
            .clear(op, &mut console, &mut requests);
        return Ok("OK".into());
    }
    let empty = Saved::default();
    let saved = d.logs.get(tab).unwrap_or(&empty);
    let (prior, current) = match op {
        "network" => (&saved.requests[..], requests),
        "console" => (&saved.console[saved.messages_from..], console),
        _ => (&saved.console[saved.errors_from..], console),
    };
    let entries: Vec<_> = prior
        .iter()
        .chain(&current)
        .filter(|entry| match op {
            "network" => query.matches(entry),
            "errors" => entry["level"] == "error",
            _ => true,
        })
        .collect();
    Ok(serde_json::to_string(&entries)?)
}
