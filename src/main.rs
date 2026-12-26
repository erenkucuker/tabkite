mod backend;
mod batch;
mod browser;
mod mcp;
mod view;

use browser::Browser;
use std::env;
use std::fs::{self, DirBuilder, File};
use std::io::{self, BufRead, BufReader, IsTerminal, Read, Write};
use std::os::fd::{AsRawFd, FromRawFd, OwnedFd};
use std::os::unix::{
    fs::{DirBuilderExt, MetadataExt, OpenOptionsExt, PermissionsExt},
    net::{UnixListener, UnixStream},
};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::time::Duration;

type Result<T, E = Box<dyn std::error::Error>> = std::result::Result<T, E>;
const MAX_REQUEST: usize = 1024 * 1024;
const HELP: &str = "tabkite [--session NAME] [--tab NAME] COMMAND
  open [URL] [--upload-root DIR] | back | forward | reload | pushstate URL
  tab [list|new [--label NAME] [URL]|tN|NAME|close [tN|NAME]]
  snapshot [-i] [-c] [-s CSS] [-d N] [--delta]   Controls only: -i
    rows[N]{columns}: and cards[N]{columns}: have comma-separated fields.
  text [CSS] | read [--outline|--filter TEXT] | eval SCRIPT
  get FIELD [SEL] | is STATE SEL | find LOCATOR VALUE ACTION | wait CONDITION
  click|dblclick|hover|focus|check|uncheck|scrollintoview SEL | scroll DIR [PX]
  fill|type SEL TEXT | press KEY | keyboard type TEXT | select SEL VALUE | upload SEL FILE
    Use CSS or @eN. Append --observe to an action for changed lines.
  screenshot [PATH] | set viewport WIDTH HEIGHT | console | errors | network requests
  cookies | storage local|session | batch [--bail] [--json] [--omit-command] [--last] CMD...
  close                              Close session, or just the named --tab
  mcp [--allow-files]                Serve a private stdio MCP session
    --allow-files enables --upload-root and explicit screenshot paths in MCP.
WebKit is the default. Use eval --stdin or pipe JSON string arrays to batch.
WebKit requests are limited to 1 MiB. Sessions expire after five idle minutes.
Set TABKITE_DORMER to override the bundled tabkite-dormer or system dormer.

Full agent-browser CLI and MCP (requires agent-browser):
  tabkite --backend agent-browser --help
  tabkite --backend agent-browser mcp --tools all
Put --backend first on every command, or export TABKITE_BACKEND=agent-browser.
Use --backend webkit to switch back. Backends do not share pages or references.
Default agent-browser namespace: tabkite. Override with --namespace or AGENT_BROWSER_NAMESPACE.
TABKITE_AGENT_BROWSER selects the executable. Upstream config, providers and policies apply.";

fn main() {
    if let Err(e) = run() {
        let _ = write_line(&mut io::stderr().lock(), &format!("tabkite: {e}"));
        std::process::exit(1);
    }
}

// Keep piped data intact. JSON-style escapes also preserve JSON strings on a TTY.
fn write_line(out: &mut (impl Write + IsTerminal), text: &str) -> io::Result<()> {
    let mut start = 0;
    if out.is_terminal() {
        for (i, c) in text.char_indices() {
            if c.is_control() && !matches!(c, '\n' | '\t') {
                out.write_all(&text.as_bytes()[start..i])?;
                write!(out, "\\u{:04x}", c as u32)?;
                start = i + c.len_utf8();
            }
        }
    }
    writeln!(out, "{}", &text[start..])
}

fn check_request(size: usize) -> Result<()> {
    if size > MAX_REQUEST {
        return Err(format!("request too large (maximum {MAX_REQUEST} bytes)").into());
    }
    Ok(())
}

fn read_stdin() -> Result<Vec<u8>> {
    let mut data = Vec::new();
    io::stdin()
        .lock()
        .take((MAX_REQUEST + 1) as u64)
        .read_to_end(&mut data)?;
    check_request(data.len())?;
    Ok(data)
}

// Keep the LF, if present, but don't count it against the payload limit.
// Discard the entire offending frame so the next read starts at a boundary.
fn read_frame(reader: &mut impl BufRead, limit: usize) -> Result<Option<String>> {
    let mut data = Vec::new();
    reader
        .by_ref()
        .take((limit + 1) as u64)
        .read_until(b'\n', &mut data)?;
    if data.is_empty() {
        return Ok(None);
    }
    if data.len() > limit && !data.ends_with(b"\n") {
        reader.skip_until(b'\n')?;
        return Err(format!("frame too large (maximum {limit} bytes)").into());
    }
    Ok(Some(String::from_utf8(data)?))
}

fn run() -> Result<()> {
    let mut argv = backend::arguments()?;
    match argv.first().map(String::as_str) {
        None | Some("help" | "--help" | "-h") => {
            println!("{HELP}");
            return Ok(());
        }
        Some("mcp") => match &argv[1..] {
            [] => return mcp::serve(false),
            [flag] if flag == "--allow-files" => return mcp::serve(true),
            _ => {
                return Err(
                    "use tabkite --backend agent-browser mcp for upstream MCP options".into(),
                );
            }
        },
        Some("--version" | "-V") => {
            println!("tabkite {}", env!("CARGO_PKG_VERSION"));
            return Ok(());
        }
        Some("_serve") => return serve(),
        _ => {}
    }
    let (session, _) = option(&argv, "--session")?;
    let session = session.map(str::to_owned);
    if session.is_some() {
        argv.drain(..2);
    }
    let mut args = argv;
    let mut cmd = args.as_mut_slice();
    if cmd.first().is_some_and(|s| s == "--tab") {
        option(cmd, "--tab")?;
        cmd = &mut cmd[2..];
    }
    match cmd.first().map(String::as_str) {
        Some("eval")
            if cmd.last().is_some_and(|s| s == "--stdin") && !cmd.iter().any(|s| s == "--") =>
        {
            *cmd.last_mut().unwrap() = String::from_utf8(read_stdin()?)?;
        }
        Some("batch") => batch::prepare(&mut args)?,
        Some("session") if cmd.len() == 1 => {
            println!("{}", session.as_deref().unwrap_or("default"));
            return Ok(());
        }
        _ => normalize_paths(cmd)?,
    }
    // JSON escaping and path resolution can expand an otherwise valid stdin request.
    let mut request = serde_json::to_vec(&args)?;
    check_request(request.len())?;
    request.push(b'\n');
    let dir = PathBuf::from(env::var_os("HOME").ok_or("HOME not set")?).join(".tabkite");
    DirBuilder::new().recursive(true).mode(0o700).create(&dir)?;
    let meta = fs::symlink_metadata(&dir)?;
    // SAFETY: geteuid has no arguments or preconditions.
    if !meta.is_dir() || meta.uid() != unsafe { libc::geteuid() } || meta.mode() & 0o077 != 0 {
        return Err("~/.tabkite must be a private directory (0700)".into());
    }
    let key = session.as_deref().unwrap_or("default");
    let lock = File::options()
        .create(true)
        .truncate(false)
        .write(true)
        .mode(0o600)
        .custom_flags(libc::O_NOFOLLOW)
        .open(dir.join(format!("{key}.lock")))?;
    lock.lock()?;
    let path = dir.join(format!("{key}.sock"));
    let (_, command) = option(&args, "--tab")?;
    let mut socket = match UnixStream::connect(&path) {
        Ok(s) => s,
        Err(e)
            if matches!(
                e.kind(),
                io::ErrorKind::NotFound | io::ErrorKind::ConnectionRefused
            ) =>
        {
            if !matches!(
                command.first().map(String::as_str),
                Some("open" | "goto" | "navigate" | "batch" | "read")
            ) && !(command.first().is_some_and(|s| s == "tab")
                && command.get(1).is_some_and(|s| s == "new"))
            {
                return Err("no WebKit session; use open URL first, or --backend agent-browser for the full CLI".into());
            }
            if e.kind() == io::ErrorKind::ConnectionRefused {
                fs::remove_file(&path)?;
            }
            launch(&path)?
        }
        Err(e) => return Err(e.into()),
    };
    socket.set_read_timeout(Some(Duration::from_secs(90)))?;
    socket.write_all(&request)?;
    let mut line = String::new();
    BufReader::new(socket).read_line(&mut line)?;
    if line.is_empty() {
        return Err("session lost; check page state before retrying".into());
    }
    let (ok, text): (bool, String) = serde_json::from_str(&line)?;
    if !ok {
        return Err(text.into());
    }
    Ok(write_line(&mut io::stdout().lock(), &text)?)
}

// Resolve local output paths against the caller's cwd, not the persistent daemon's.
fn normalize_paths(cmd: &mut [String]) -> Result<()> {
    let path = match cmd.first().map(String::as_str) {
        Some("screenshot") => {
            if cmd.get(1).is_some_and(|s| s == "--") {
                cmd.get_mut(2)
            } else {
                cmd.get_mut(1).filter(|s| !s.starts_with('-'))
            }
        }
        Some("open" | "navigate" | "goto") => cmd
            .iter()
            .position(|s| s == "--upload-root")
            .and_then(|i| cmd.get_mut(i + 1)),
        _ => None,
    };
    if let Some(p) = path
        && !p.is_empty()
        && !Path::new(p).is_absolute()
    {
        *p = env::current_dir()?
            .join(&*p)
            .into_os_string()
            .into_string()
            .map_err(|_| "non-UTF8 path")?;
    }
    Ok(())
}

fn option<'a>(args: &'a [String], flag: &str) -> Result<(Option<&'a str>, &'a [String])> {
    if args.first().is_none_or(|v| v != flag) {
        return Ok((None, args));
    }
    let name = args.get(1).ok_or_else(|| format!("missing {flag} name"))?;
    if name.is_empty()
        || name.len() > 32
        || !name
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'-' | b'_'))
    {
        return Err("name must be 1–32 ASCII letters, digits, _ or -".into());
    }
    Ok((Some(name), &args[2..]))
}

// Bind before spawn, so the first connection queues without a startup polling loop.
fn launch(path: &Path) -> Result<UnixStream> {
    let listener: OwnedFd = UnixListener::bind(path)?.into();
    fs::set_permissions(path, fs::Permissions::from_mode(0o600))?;
    Command::new(env::current_exe()?)
        .arg("_serve")
        .env_remove("TABKITE_BACKEND")
        .stdin(Stdio::from(listener))
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn()?;
    Ok(UnixStream::connect(path)?)
}

fn serve() -> Result<()> {
    // SAFETY: launch transfers ownership of the listening Unix socket as fd 0.
    let server = unsafe { UnixListener::from_raw_fd(0) };
    let addr = server.local_addr()?;
    let path = addr.as_pathname().ok_or("unnamed socket")?;
    // SAFETY: detach this child from the terminal of the transient CLI process.
    unsafe {
        libc::setsid();
    }
    let mut browser = Browser::default();
    loop {
        let mut fd = libc::pollfd {
            fd: server.as_raw_fd(),
            events: libc::POLLIN,
            revents: 0,
        };
        // SAFETY: fd is one valid pollfd, with the listener alive throughout.
        let ready = unsafe { libc::poll(&mut fd, 1, 300_000) };
        if ready < 0 && io::Error::last_os_error().kind() == io::ErrorKind::Interrupted {
            continue;
        }
        if ready <= 0 {
            fs::remove_file(path)?;
            return Ok(());
        }
        let (mut client, _) = server.accept()?;
        client.set_read_timeout(Some(Duration::from_secs(5)))?;
        client.set_write_timeout(Some(Duration::from_secs(10)))?;
        let result = read_frame(&mut BufReader::new(&client), MAX_REQUEST).and_then(|line| {
            let line = line
                .filter(|s| s.ends_with('\n'))
                .ok_or("incomplete session request")?;
            let args = serde_json::from_str::<Vec<String>>(&line)?;
            browser.execute(&args)
        });
        let stop = browser.is_empty();
        if stop {
            fs::remove_file(path)?;
        }
        let response = match result {
            Ok(text) => (true, text),
            Err(err) => (false, err.to_string()),
        };
        // A disconnected client must never cause an action to be replayed.
        if serde_json::to_writer(&client, &response).is_ok() {
            let _ = client.write_all(b"\n");
        }
        if stop {
            return Ok(());
        }
    }
}
