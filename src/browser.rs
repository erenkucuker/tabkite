mod environment;
mod inspect;
mod interact;

pub(crate) use environment::screenshot_path_index;

use crate::{
    Result, option,
    view::{Filter, View},
};
use serde_json::{Value, json};
use std::{
    env, fmt,
    io::{BufReader, Write},
    os::unix::process::CommandExt,
    path::PathBuf,
    process::{Child, ChildStdout, Command, Stdio},
};

// Fixed when a session starts: the CLI daemon's first request, or MCP startup.
#[derive(Clone, Copy, Default, PartialEq, Eq)]
pub(crate) struct Options {
    reduced_motion: bool,
    no_images: bool,
    no_video: bool,
    scale: bool,
    system_drawing: bool,
    background_tabs: bool,
}

impl Options {
    /// Consumes one session option at the front of `args`; returns how many tokens it used.
    pub(crate) fn take(&mut self, args: &[String]) -> Result<usize> {
        match args.first().map(String::as_str) {
            Some("--lite") => {
                self.reduced_motion = true;
                self.no_images = true;
                self.no_video = true;
            }
            Some("--reduced-motion") => self.reduced_motion = true,
            Some("--no-images") => self.no_images = true,
            Some("--no-video") => self.no_video = true,
            Some("--system-drawing") => self.system_drawing = true,
            Some("--background-tabs") => self.background_tabs = true,
            Some("--scale") => {
                if args.get(1).is_none_or(|v| v != "1") {
                    return Err("expected --scale 1 (native scale is the default)".into());
                }
                self.scale = true;
                return Ok(2);
            }
            _ => return Ok(0),
        }
        Ok(1)
    }

    /// Canonical flags, in a form `take` accepts back.
    pub(crate) fn flags(self) -> impl Iterator<Item = &'static str> {
        [
            (self.reduced_motion, "--reduced-motion"),
            (self.no_images, "--no-images"),
            (self.no_video, "--no-video"),
            (self.scale, "--scale"),
            (self.scale, "1"),
            (self.system_drawing, "--system-drawing"),
            (self.background_tabs, "--background-tabs"),
        ]
        .into_iter()
        .filter_map(|(on, flag)| on.then_some(flag))
    }

    // Every option except system drawing needs a native helper that reports it applied them.
    fn native(self) -> bool {
        Self {
            system_drawing: false,
            ..self
        } != Self::default()
    }
}

impl fmt::Display for Options {
    fn fmt(&self, f: &mut fmt::Formatter) -> fmt::Result {
        let lite = self.reduced_motion && self.no_images && self.no_video;
        let rest = Self {
            reduced_motion: self.reduced_motion && !lite,
            no_images: self.no_images && !lite,
            no_video: self.no_video && !lite,
            ..*self
        };
        let flags: Vec<_> = lite
            .then_some("--lite")
            .into_iter()
            .chain(rest.flags())
            .collect();
        if flags.is_empty() {
            f.write_str("no session options")
        } else {
            f.write_str(&flags.join(" "))
        }
    }
}

struct Dormer {
    child: Child,
    replies: BufReader<ChildStdout>,
    logs: environment::Logs,
    // Most recently promoted tab: the foreground window when background tabs are on.
    front: String,
}

impl Dormer {
    fn executable() -> Result<PathBuf> {
        if let Some(path) = env::var_os("TABKITE_DORMER") {
            return Ok(path.into());
        }
        let bundled = env::current_exe()?.with_file_name("tabkite-dormer");
        if bundled.try_exists()? {
            return Ok(bundled);
        }
        Ok("dormer".into())
    }

    fn start(options: Options) -> Result<Self> {
        let mut command = Command::new(Self::executable()?);
        // Options come only from the session contract, never from an inherited environment.
        for (on, key) in [
            (options.no_images, "TABKITE_NO_IMAGES"),
            (options.no_video, "TABKITE_NO_VIDEO"),
            (options.reduced_motion, "TABKITE_REDUCED_MOTION"),
            (options.scale, "TABKITE_SCALE"),
            (options.background_tabs, "TABKITE_BACKGROUND_TABS"),
        ] {
            if on {
                command.env(key, "1");
            } else {
                command.env_remove(key);
            }
        }
        if options.system_drawing {
            command.env("DORMER_SYSTEM_DRAWING", "1");
        }
        // SAFETY: umask is async-signal-safe. Restrict screenshots and temporary
        // files from creation, without changing the CLI/MCP host's own umask.
        unsafe {
            command.pre_exec(|| {
                libc::umask(0o077);
                Ok(())
            });
        }
        let mut child = command
            .arg("session")
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .spawn()
            .map_err(|e| format!("cannot start dormer session: {e}"))?;
        let replies = BufReader::new(child.stdout.take().unwrap());
        Ok(Self {
            child,
            replies,
            logs: Default::default(),
            front: String::new(),
        })
    }

    fn call(&mut self, tab: &str, op: &str, mut args: Value) -> Result<Value> {
        args["tabId"] = tab.into();
        let request = json!({"name":format!("preview_{op}"),"arguments":args}).to_string();
        if request.len() >= 1_048_576 {
            return Err("Dormer request too large".into());
        }
        writeln!(self.child.stdin.as_mut().unwrap(), "{request}")?;
        // Responses include untrusted page content. Drain an oversized reply
        // before accepting another command so the stream stays synchronized.
        let line = crate::read_frame(&mut self.replies, 64 * 1024 * 1024)?
            .ok_or("Dormer exited; check state before retrying")?;
        let reply: Value = serde_json::from_str(&line)?;
        if let Some(error) = reply["error"].as_str() {
            return Err(error.into());
        }
        // Mirrors the native helper: every operation except these promotes its window.
        if !matches!(op, "status" | "close" | "events") && self.front != tab {
            self.front.clear();
            self.front.push_str(tab);
        }
        Ok(reply)
    }

    fn page(&mut self, tab: &str, input: Value) -> Result<Value> {
        let expression = format!("({})({input})", include_str!("page.js"));
        let mut result = self.call(tab, "evaluate", json!({"expression":expression}))?;
        let value = result["value"].take();
        if let Some(err) = value["error"].as_str() {
            return Err(err.into());
        }
        Ok(value)
    }

    fn eval(&mut self, tab: &str, expression: &str) -> Result<Value> {
        let mut response = self.call(tab, "evaluate", json!({"expression":expression}))?;
        Ok(response["value"].take())
    }

    fn with_target<T>(
        &mut self,
        tab: &str,
        selector: &str,
        click: bool,
        action: impl FnOnce(&mut Self, &str) -> Result<T>,
    ) -> Result<T> {
        self.marked(tab, selector, click, false, action)
    }

    fn with_element<T>(
        &mut self,
        tab: &str,
        selector: &str,
        read: impl FnOnce(&mut Self, &str) -> Result<T>,
    ) -> Result<T> {
        self.marked(tab, selector, false, true, read)
    }

    fn marked<T>(
        &mut self,
        tab: &str,
        selector: &str,
        click: bool,
        element_only: bool,
        dispatch: impl FnOnce(&mut Self, &str) -> Result<T>,
    ) -> Result<T> {
        let Some(raw) = selector.strip_prefix("@e") else {
            return dispatch(self, selector);
        };
        let id = raw
            .parse::<u64>()
            .map_err(|_| "expected @eN from snapshot")?;
        let marker = self.page(
            tab,
            json!({"op":"target","id":id,"click":click,"elementOnly":element_only}),
        )?;
        let nested = marker.is_object();
        let token = (if nested {
            marker["nested"].as_str()
        } else {
            marker.as_str()
        })
        .filter(|s| s.len() == 32 && s.bytes().all(|b| b.is_ascii_hexdigit()))
        .ok_or("invalid target")?;
        let release =
            json!({"op":"release","token":token,"id":id,"click":click,"elementOnly":element_only});
        if nested {
            // A CSS selector cannot cross a document or shadow boundary. Resolve the
            // temporary unique name to Dormer's exact node ref, then restore before acting.
            let snapshot = self.call(tab, "snapshot", json!({}));
            let restored = self.page(tab, release)?;
            if restored != true {
                return Err("nested target changed before action".into());
            }
            let snapshot = snapshot?;
            let mut matches = snapshot["interactiveElements"]
                .as_array()
                .ok_or("missing interactive elements")?
                .iter()
                .filter(|el| el["name"] == token);
            let locator = matches
                .next()
                .and_then(|el| el["locator"].as_str())
                .filter(|s| s.starts_with("aria-ref="))
                .ok_or("unresolved nested element; snapshot again")?;
            if matches.next().is_some() {
                return Err("ambiguous nested target".into());
            }
            return dispatch(self, locator);
        }
        let result = dispatch(self, &format!("[data-tabkite-{token}]"));
        // A successful action can have destroyed the old document.
        let _ = self.page(tab, release);
        result
    }
}

impl Drop for Dormer {
    fn drop(&mut self) {
        drop(self.child.stdin.take());
        let _ = self.child.wait();
    }
}

struct Tab {
    id: String,
    label: Option<String>,
    view: View,
}

#[derive(Default)]
pub struct Browser {
    engine: Option<Dormer>,
    options: Options,
    restrict_files: bool,
    restrict_proxy: bool,
    tabs: Vec<Tab>,
    active: usize,
    last_tab: u64,
    next: u64,
}

impl Browser {
    pub(crate) fn mcp(allow_files: bool, allow_proxy: bool, options: Options) -> Self {
        Self {
            restrict_files: !allow_files,
            restrict_proxy: !allow_proxy,
            options,
            ..Self::default()
        }
    }

    pub fn is_empty(&self) -> bool {
        self.tabs.is_empty()
    }

    /// A new session takes the request's options; a live one rejects an explicit, different set.
    pub(crate) fn configure(&mut self, options: Options, explicit: bool) -> Result<()> {
        if self.is_empty() {
            self.options = options;
        } else if explicit && options != self.options {
            return Err(format!(
                "this session runs with {}; close it before using {options}",
                self.options
            )
            .into());
        }
        Ok(())
    }

    // Native background tabs only promote a window that receives an operation.
    // Evaluating `true` is a side-effect-free operation on the default tab.
    fn promote(&mut self) -> Result<()> {
        if self.options.background_tabs
            && let Some(tab) = self.tabs.get(self.active)
        {
            self.engine.as_mut().unwrap().call(
                &tab.id,
                "evaluate",
                json!({"expression":"true"}),
            )?;
        }
        Ok(())
    }

    pub fn execute(&mut self, argv: &[String]) -> Result<String> {
        let (named, cmd) = option(argv, "--tab")?;
        if let Some((op, args)) = cmd.split_first()
            && op == "batch"
        {
            return crate::batch::run(self, named, args);
        }
        self.command(named, cmd)
    }

    fn index(&self, name: Option<&str>) -> Option<usize> {
        match name {
            None => (!self.tabs.is_empty()).then_some(self.active),
            Some(name) => self
                .tabs
                .iter()
                .position(|t| t.id == name || t.label.as_deref() == Some(name)),
        }
    }

    fn open(
        &mut self,
        index: Option<usize>,
        label: Option<&str>,
        url: &str,
        root: Option<&str>,
        proxy: Option<u16>,
    ) -> Result<String> {
        if proxy.is_some() && self.restrict_proxy {
            return Err("HTTP proxy requires starting tabkite mcp --allow-proxy".into());
        }
        if proxy.is_some() && index.is_some() {
            return Err("--http-proxy-port requires a new tab".into());
        }
        if root.is_some() && self.restrict_files {
            return Err("upload roots require starting tabkite mcp --allow-files".into());
        }
        if !(url.starts_with("https://") || url.starts_with("http://") || url == "about:blank") {
            return Err("expected http(s) URL or about:blank".into());
        }
        if let Some(label) = label
            && label
                .strip_prefix(['t', 'T'])
                .is_some_and(|s| !s.is_empty() && s.bytes().all(|b| b.is_ascii_digit()))
        {
            return Err("tN is reserved for tab IDs".into());
        }
        if self.engine.is_none() {
            self.engine = Some(Dormer::start(self.options)?);
        }
        let d = self.engine.as_mut().unwrap();
        if let Some(i) = index {
            if root.is_some() {
                return Err("--upload-root requires a new tab".into());
            }
            self.tabs[i].view.reset();
            return Ok(title(&d.call(
                &self.tabs[i].id,
                "navigate",
                json!({"url":url}),
            )?));
        }
        self.last_tab += 1;
        let id = format!("t{}", self.last_tab);
        let mut settings =
            json!({"url":url,"offscreen":true,"backend":"wk","width":1280,"height":720});
        if let Some(root) = root {
            if url == "about:blank" || root.is_empty() {
                return Err("--upload-root needs a directory and an HTTP(S) URL".into());
            }
            settings["uploadRoot"] = root.into();
            settings["lockOrigin"] = true.into();
        }
        if let Some(port) = proxy {
            settings["httpProxyPort"] = port.into();
        }
        let status = d.call(&id, "open", settings)?;
        if self.options.native() && status["tabkiteOptions"] != true {
            let _ = d.call(&id, "close", json!({}));
            if self.tabs.is_empty() {
                self.engine = None;
            }
            return Err(format!(
                "this Dormer helper cannot apply {}; rebuild and reinstall tabkite-dormer, or start the session without them",
                self.options
            )
            .into());
        }
        self.tabs.push(Tab {
            id,
            label: label.map(str::to_owned),
            view: View::default(),
        });
        Ok(title(&status))
    }

    fn close_tab(&mut self, i: usize) -> Result<String> {
        let tab = &self.tabs[i].id;
        let d = self.engine.as_mut().unwrap();
        let foreground = d.front == *tab;
        d.call(tab, "close", json!({}))?;
        d.logs.remove(tab);
        self.tabs.remove(i);
        if self.active > i || self.active == self.tabs.len() {
            self.active = self.active.saturating_sub(1);
        }
        if self.is_empty() {
            self.engine = None;
        } else if foreground && let Err(err) = self.promote() {
            // Never report the close itself as failed: a retry would close another tab.
            return Ok(format!(
                "closed; could not foreground {}: {err}",
                self.tabs[self.active].id
            ));
        }
        Ok("closed".into())
    }

    fn tab(&mut self, args: &[String]) -> Result<String> {
        match args.first().map(String::as_str) {
            None | Some("list") if args.len() <= 1 => {
                let mut lines = Vec::new();
                for (i, tab) in self.tabs.iter().enumerate() {
                    let status =
                        self.engine
                            .as_mut()
                            .unwrap()
                            .call(&tab.id, "status", json!({}))?;
                    let active = if i == self.active { "*" } else { " " };
                    lines.push(format!(
                        "{active} {} {} {} {}",
                        tab.id,
                        tab.label.as_deref().unwrap_or("-"),
                        title(&status),
                        status["url"].as_str().unwrap_or("")
                    ));
                }
                Ok(lines.join("\n"))
            }
            Some("new") => {
                let (label, rest) = option(&args[1..], "--label")?;
                if rest.len() > 1 {
                    return Err("tab new [--label NAME] [URL]".into());
                }
                if label.is_some() && self.index(label).is_some() {
                    return Err("tab label already exists".into());
                }
                self.open(
                    None,
                    label,
                    rest.first().map(String::as_str).unwrap_or("about:blank"),
                    None,
                    None,
                )?;
                self.active = self.tabs.len() - 1;
                Ok(self.tabs[self.active].id.clone())
            }
            Some("close") if args.len() <= 2 => {
                let i = self
                    .index(args.get(1).map(String::as_str))
                    .ok_or("unknown tab")?;
                self.close_tab(i)
            }
            Some(name) if args.len() == 1 => {
                self.active = self.index(Some(name)).ok_or("unknown tab")?;
                self.promote()?;
                Ok(self.tabs[self.active].id.clone())
            }
            _ => Err("tab [list|new [--label NAME] [URL]|close [NAME]|NAME]".into()),
        }
    }

    pub(crate) fn command(&mut self, named: Option<&str>, cmd: &[String]) -> Result<String> {
        let (op, mut args) = cmd.split_first().ok_or("expected command")?;
        let op = op.as_str();
        if op == "screenshot" && self.restrict_files && screenshot_path_index(args).is_some() {
            return Err(
                "explicit screenshot paths require starting tabkite mcp --allow-files".into(),
            );
        }
        if op == "tab" {
            return self.tab(args);
        }
        let index = self.index(named);
        if op == "reset" && named.is_none() && args.is_empty() {
            // Keep only the helper. Each subsequent open gets a new nonpersistent
            // WKWebsiteDataStore, web view, controller, and monotonically new tab ID.
            let mut engine = self.engine.take();
            self.active = 0;
            let tabs = std::mem::take(&mut self.tabs);
            if let Some(d) = &mut engine {
                for tab in tabs {
                    // Drop the entire worker on an ambiguous or failed close.
                    let reply = d.call(&tab.id, "close", json!({}))?;
                    if reply["closed"] != tab.id {
                        return Err("WebKit did not confirm tab disposal".into());
                    }
                }
                d.logs.clear();
                d.front.clear();
            }
            self.engine = engine;
            return Ok("reset".into());
        }
        if matches!(op, "close" | "quit" | "exit") && args.is_empty() {
            if named.is_some() {
                return self.close_tab(index.ok_or("unknown tab")?);
            }
            self.tabs.clear();
            self.engine = None;
            self.active = 0;
            return Ok("closed".into());
        }
        if matches!(op, "open" | "goto" | "navigate") {
            let (mut url, mut root, mut proxy) = (None, None, None);
            let mut items = args.iter().map(String::as_str);
            while let Some(item) = items.next() {
                match item {
                    "--upload-root" if root.is_none() => {
                        root = Some(items.next().ok_or("expected upload directory")?);
                    }
                    "--http-proxy-port" if proxy.is_none() => {
                        let port = items.next().and_then(|s| s.parse::<u16>().ok());
                        proxy = Some(port.filter(|p| *p > 0).ok_or("expected port 1-65535")?);
                    }
                    s if !s.starts_with('-') && url.is_none() => url = Some(s),
                    _ => {
                        return Err(
                            "open [URL] [--upload-root DIR] [--http-proxy-port PORT]".into()
                        );
                    }
                }
            }
            return self.open(
                index,
                named.filter(|_| index.is_none()),
                url.unwrap_or("about:blank"),
                root,
                proxy,
            );
        }
        if op == "read"
            && let Some((url, remaining)) = args.split_first()
            && (url.starts_with("http://") || url.starts_with("https://"))
        {
            self.open(index, named.filter(|_| index.is_none()), url, None, None)?;
            args = remaining;
        }
        let i = self.index(named).ok_or("no tab; use open URL first")?;
        let Tab { id: tab, view, .. } = &mut self.tabs[i];
        let d = self.engine.as_mut().unwrap();
        let (filter, delta) = match op {
            "back" | "forward" | "reload" if args.is_empty() => {
                view.reset();
                return Ok(title(&d.call(tab, op, json!({}))?));
            }
            "text" if args.len() <= 1 => {
                return match d.page(tab, json!({"op":"text","selector":args.first()}))? {
                    Value::String(s) => Ok(s),
                    _ => Err("no text".into()),
                };
            }
            "query" if args.len() == 1 => {
                let query: Value = serde_json::from_str(&args[0])?;
                if !query.is_object() {
                    return Err("query expects a JSON object".into());
                }
                let reply = d.call(
                    tab,
                    "evaluate",
                    json!({
                        "expression": &args[0], "tabkiteQuery": true
                    }),
                )?;
                return Ok(serde_json::to_string(&reply["value"])?);
            }
            "snapshot" => Filter::parse(args, &view.filter)?,
            _ => {
                let mut observe = false;
                let output = if inspect::COMMANDS.contains(&op) {
                    inspect::run(d, tab, op, args, &mut observe)?
                } else if interact::COMMANDS.contains(&op) {
                    interact::run(d, tab, op, args, &mut observe)?
                } else if environment::COMMANDS.contains(&op) {
                    if op == "pushstate" && args.len() == 2 && args[1] == "--observe" {
                        observe = true;
                        args = &args[..1];
                    }
                    environment::run(d, tab, op, args)?
                } else {
                    return Err(format!("unknown WebKit command or arguments: {op}; see --help or select --backend agent-browser").into());
                };
                if !observe {
                    return Ok(output);
                }
                (view.filter.clone(), true)
            }
        };
        let page=d.page(tab,json!({"op":"scan","selector":filter.selector,"depth":filter.depth,"interactive":filter.interactive,"next":self.next}))
            .map_err(|err|if op=="snapshot"{err.to_string()}else{format!("action sent; observation failed: {err}; snapshot before retrying")})?;
        self.next = page["next"]
            .as_u64()
            .filter(|n| *n >= self.next)
            .ok_or("invalid snapshot counter")?;
        view.render(page, filter, delta)
    }
}

fn title(status: &Value) -> String {
    status["title"]
        .as_str()
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .unwrap_or("OK")
        .chars()
        .filter(|c| !c.is_control())
        .take(256)
        .collect()
}
