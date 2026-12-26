use super::{Dormer, Result, interact};
use base64::{Engine, engine::general_purpose::STANDARD};
use serde_json::{Value, json};
use std::{
    thread,
    time::{Duration, Instant},
};

pub(super) const COMMANDS: &[&str] = &["get", "is", "wait", "eval", "read", "find"];

pub(super) fn run(
    d: &mut Dormer,
    tab: &str,
    op: &str,
    args: &[String],
    observe: &mut bool,
) -> Result<String> {
    match op {
        "get" | "is" => inspect(d, tab, op, args),
        "wait" => wait(d, tab, args, observe),
        "eval" => {
            let decoded;
            let script = match args {
                [script] if !matches!(script.as_str(), "-b" | "--base64" | "--stdin") => script,
                [flag, source] if matches!(flag.as_str(), "-b" | "--base64") => {
                    decoded = String::from_utf8(STANDARD.decode(source.trim())?)?;
                    &decoded
                }
                _ => return Err("eval [-b|--base64] SCRIPT".into()),
            };
            output(d.eval(tab, &javascript(script, false))?)
        }
        "read" => read(d, tab, args),
        "find" => find(d, tab, args, observe),
        _ => unreachable!(),
    }
}

fn output(value: Value) -> Result<String> {
    match value {
        Value::String(s) => Ok(s),
        Value::Bool(_) | Value::Number(_) => Ok(value.to_string()),
        _ => Err("unexpected browser result".into()),
    }
}

fn javascript(script: &str, wait: bool) -> String {
    // Indirect eval accepts a program, including declarations and a final expression.
    // Serialize in the page so undefined, BigInt and nonfinite numbers survive WebKit.
    format!(
        r#"(async () => {{
            const v = await (0, eval)({});
            if ({wait} && !v) return null;
            if (typeof v === 'bigint') return v + 'n';
            if (typeof v === 'number' && !Number.isFinite(v)) return String(v);
            if (Object.is(v, -0)) return '-0';
            return JSON.stringify(v, null, 2) ?? (v === undefined ? 'undefined' : 'null');
        }})()"#,
        json!(script)
    )
}

fn element_query(kind: &str, selector: &str, arg: Option<&str>, nested: bool) -> String {
    let query = json!({"kind":kind,"selector":selector,"arg":arg,"nested":nested});
    format!("({})({query})", include_str!("inspect.js"))
}

fn inspect(d: &mut Dormer, tab: &str, op: &str, args: &[String]) -> Result<String> {
    let kind = args.first().map(String::as_str).unwrap_or_default();
    match (op, kind, args.len()) {
        ("get", "title", 1) => return output(d.eval(tab, "document.title")?),
        ("get", "url", 1) => return output(d.eval(tab, "location.href")?),
        ("get", "text" | "html" | "value" | "count" | "box" | "styles", 2)
        | ("get", "attr", 3)
        | ("is", "visible" | "enabled" | "checked", 2) => {}
        ("get", _, _) => {
            return Err("get title|url, get text|html|value|count|box|styles SELECTOR, or get attr SELECTOR NAME".into());
        }
        _ => return Err("is visible|enabled|checked SELECTOR".into()),
    }
    let selector = &args[1];
    d.with_element(tab, selector, |d, css| {
        let query = element_query(kind, css, args.get(2).map(String::as_str), css != selector);
        output(d.eval(tab, &query)?)
    })
}

fn read(d: &mut Dormer, tab: &str, mut args: &[String]) -> Result<String> {
    let mut mode = "page";
    let mut filter = None;
    while let Some((option, rest)) = args.split_first() {
        args = rest;
        match option.as_str() {
            "--outline" | "--raw" if mode == "page" => mode = option,
            "--filter" if filter.is_none() => {
                let (text, rest) = args.split_first().ok_or("--filter requires text")?;
                filter = Some(text);
                args = rest;
            }
            _ => return Err("read [--outline] [--filter TEXT] or read --raw (current tab)".into()),
        }
    }
    if mode == "--raw" {
        if filter.is_some() {
            return Err("--filter requires a page or outline, not --raw".into());
        }
        return output(d.eval(tab, "document.documentElement.outerHTML")?);
    }
    let options = json!({"outline":mode=="--outline","filter":filter});
    output(d.eval(
        tab,
        &format!("({})({options})", include_str!("inspect_read.js")),
    )?)
}

fn wait(d: &mut Dormer, tab: &str, mut args: &[String], observe: &mut bool) -> Result<String> {
    let mut state = None;
    let mut timeout = None;
    let mut mode = None;
    while let Some((option, rest)) = args.split_first() {
        args = rest;
        let key = option.as_str();
        if matches!(
            key,
            "--timeout" | "--state" | "--url" | "--load" | "--fn" | "--text"
        ) {
            let (value, rest) = args
                .split_first()
                .ok_or_else(|| format!("missing value for {key}"))?;
            args = rest;
            if value.is_empty() {
                return Err(format!("empty value for {key}").into());
            }
            match key {
                "--timeout" if timeout.is_none() => timeout = Some(milliseconds(value)?),
                "--state" if state.is_none() => state = Some(value.as_str()),
                "--url" | "--load" | "--fn" | "--text" if mode.is_none() => {
                    mode = Some((key, value.as_str()));
                }
                _ => return Err("duplicate or conflicting wait options".into()),
            }
        } else if key == "--observe" && args.is_empty() {
            *observe = true;
        } else if key.starts_with("--") || mode.is_some() || key.is_empty() {
            return Err("expected one selector, delay, --url, --load, --fn or --text".into());
        } else if key.bytes().all(|c| c.is_ascii_digit()) {
            mode = Some(("delay", key));
        } else {
            mode = Some(("selector", key));
        }
    }
    let (key, value) = mode.ok_or("missing wait condition")?;
    if state.is_some() && key != "selector" {
        return Err("--state applies only to selector waits".into());
    }
    if key == "delay" {
        if timeout.is_some() {
            return Err("--timeout does not apply to a fixed delay".into());
        }
        thread::sleep(Duration::from_millis(milliseconds(value)?));
        return Ok("OK".into());
    }
    let ms = timeout.unwrap_or(10_000);
    match key {
        "selector" => {
            let state = state.unwrap_or("visible");
            if !matches!(state, "visible" | "hidden" | "attached" | "detached") {
                return Err("--state must be visible, hidden, attached or detached".into());
            }
            d.with_element(tab, value, |d, css| {
                let query = element_query("wait", css, Some(state), css != value);
                poll(d, tab, &query, ms, false)
            })
        }
        "--load" if value == "networkidle" => {
            d.call(
                tab,
                "wait_for",
                json!({"condition":"network_idle","timeoutMs":ms}),
            )?;
            Ok("OK".into())
        }
        "--load" => {
            let condition = match value {
                "load" => "document.readyState === 'complete'",
                "domcontentloaded" => "document.readyState !== 'loading'",
                _ => return Err("--load must be load, domcontentloaded or networkidle".into()),
            };
            poll(d, tab, condition, ms, false)
        }
        "--fn" => poll(d, tab, &javascript(value, true), ms, true),
        "--text" => {
            let text = json!(value);
            let condition = format!("document.body?.innerText.includes({text}) ? {text} : null");
            poll(d, tab, &condition, ms, false)
        }
        "--url" => {
            // A plain string is a substring; with stars the pattern spans the
            // whole URL. Match literal pieces without regexp backtracking.
            let query = format!("({})({})", include_str!("inspect_url.js"), json!(value));
            poll(d, tab, &query, ms, false)
        }
        _ => unreachable!(),
    }
}

fn milliseconds(value: &str) -> Result<u64> {
    value
        .parse()
        .ok()
        .filter(|&n| n <= 60_000)
        .ok_or_else(|| "expected milliseconds in 0..60000".into())
}

fn poll(
    d: &mut Dormer,
    tab: &str,
    expression: &str,
    ms: u64,
    asynchronous: bool,
) -> Result<String> {
    let deadline = Instant::now() + Duration::from_millis(ms);
    loop {
        // An unresolved promise must not monopolize the session beyond this wait.
        let value = if asynchronous {
            let budget = deadline
                .saturating_duration_since(Instant::now())
                .as_millis()
                .max(100) as u64;
            d.call(
                tab,
                "evaluate",
                json!({"expression":expression,"timeoutMs":budget}),
            )?["value"]
                .take()
        } else {
            d.eval(tab, expression)?
        };
        match value {
            Value::Bool(true) => return Ok("OK".into()),
            Value::String(s) => return Ok(s),
            _ => {}
        }
        let remaining = deadline.saturating_duration_since(Instant::now());
        if remaining.is_zero() {
            return Err(format!("wait timed out after {ms}ms").into());
        }
        thread::sleep(remaining.min(Duration::from_millis(50)));
    }
}

fn find(d: &mut Dormer, tab: &str, args: &[String], observe: &mut bool) -> Result<String> {
    let (kind, mut rest) = args.split_first().ok_or("missing find locator")?;
    let index = match kind.as_str() {
        "nth" => {
            let (n, tail) = rest.split_first().ok_or("find nth INDEX SELECTOR")?;
            rest = tail;
            Some(n.parse::<i32>().map_err(|_| "invalid nth index")?)
        }
        "first" => Some(0),
        "last" => Some(-1),
        "role" | "text" | "label" | "placeholder" | "alt" | "title" | "testid" => None,
        _ => return Err("unknown find locator".into()),
    };
    let (value, mut rest) = rest
        .split_first()
        .filter(|(v, _)| !v.is_empty())
        .ok_or("missing find value")?;
    let mut name = None;
    let mut exact = false;
    let mut action = None;
    let mut fill = None;
    while let Some((option, tail)) = rest.split_first() {
        rest = tail;
        match option.as_str() {
            "--name" if kind == "role" && name.is_none() => {
                let (n, tail) = rest.split_first().ok_or("--name requires text")?;
                name = Some(n);
                rest = tail;
            }
            "--exact" if !exact && index.is_none() => exact = true,
            "--observe" if rest.is_empty() => *observe = true,
            "click" | "hover" | "check" | "text" | "fill" if action.is_none() => {
                action = Some(option.as_str());
                if option == "fill" {
                    let (text, tail) = rest.split_first().ok_or("find ... fill requires text")?;
                    fill = Some(text);
                    rest = tail;
                }
            }
            _ => {
                return Err(
                    "find LOCATOR VALUE [click|hover|check|text|fill TEXT] [--name NAME] [--exact]"
                        .into(),
                );
            }
        }
    }
    let action = action.unwrap_or("click");
    let mut perform = |d: &mut Dormer, selector: String| {
        let mut args = vec![selector];
        if let Some(text) = fill {
            args.push("--".into());
            args.push(text.clone());
        }
        interact::run(d, tab, action, &args, observe)
    };
    if let Some(n) = index
        && value.starts_with('@')
    {
        if !matches!(n, -1 | 0) {
            return Err("reference has only one target".into());
        }
        if action == "text" {
            return inspect(d, tab, "get", &["text".into(), value.clone()]);
        }
        return perform(d, value.clone());
    }
    let query = json!({"kind":kind,"value":value,"name":name,"exact":exact,"index":index,"text":action=="text"});
    let result = d.eval(
        tab,
        &format!("({})({query})", include_str!("inspect_find.js")),
    )?;
    if action == "text" {
        return output(result);
    }
    // Do not dispatch to a selector supplied by page code, or re-run a semantic
    // search after a DOM change. Only the selected node receives this marker.
    let token = result
        .as_str()
        .filter(|s| s.len() == 32 && s.bytes().all(|c| c.is_ascii_hexdigit()))
        .ok_or("invalid find target")?;
    let marker = format!("data-tabkite-find-{token}");
    let result = perform(d, format!("[{marker}]"));
    // Navigation after a click may have already destroyed the document.
    let _ = d.eval(
        tab,
        &format!("document.querySelector('[{marker}]')?.removeAttribute('{marker}')"),
    );
    result
}
