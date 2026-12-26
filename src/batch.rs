use crate::{Result, browser::Browser, normalize_paths, option};
use serde_json::json;

#[derive(Default)]
struct Flags {
    bail: bool,
    json: bool,
    omit: bool,
    last: bool,
}

fn parse(mut args: &[String]) -> Result<(Flags, &[String])> {
    let mut flags = Flags::default();
    while let Some(arg) = args.first() {
        match arg.as_str() {
            "--bail" => flags.bail = true,
            "--json" => flags.json = true,
            "--omit-command" => flags.omit = true,
            "--last" => flags.last = true,
            "--" => {
                args = &args[1..];
                break;
            }
            _ if arg.starts_with('-') => return Err(format!("invalid batch option: {arg}").into()),
            _ => break,
        }
        args = &args[1..];
    }
    Ok((flags, args))
}

// Read the caller's stdin and resolve paths before crossing the daemon socket.
pub fn prepare(argv: &mut Vec<String>) -> Result<()> {
    let (_, cmd) = option(argv, "--tab")?;
    let (_, items) = parse(&cmd[1..])?;
    let at = argv.len() - items.len();
    let mut commands = if items.is_empty() {
        serde_json::from_slice::<Vec<Vec<String>>>(&crate::read_stdin()?)?
    } else {
        split(items)?
    };
    // A batch can repeat the caller's entire cwd for every relative path.
    let mut bytes = 0;
    for command in &mut commands {
        let (_, args) = option(command, "--tab")?;
        let start = command.len() - args.len();
        normalize_paths(&mut command[start..])?;
        bytes += command.iter().map(String::len).sum::<usize>();
        crate::check_request(bytes)?;
    }
    argv.truncate(at);
    argv.push(serde_json::to_string(&commands)?);
    Ok(())
}

fn split(items: &[String]) -> Result<Vec<Vec<String>>> {
    if let [only] = items
        && only.trim_start().starts_with('[')
    {
        return Ok(serde_json::from_str(only)?);
    }
    items
        .iter()
        .map(|item| shlex::split(item).ok_or_else(|| "unmatched quote in batch".into()))
        .collect()
}

pub fn run(browser: &mut Browser, tab: Option<&str>, args: &[String]) -> Result<String> {
    let (flags, items) = parse(args)?;
    let commands = split(items)?;
    if commands.is_empty() {
        return Err("batch needs at least one command".into());
    }
    // Reject invalid batch structure before executing any side effects.
    for command in &commands {
        let (_, cmd) = option(command, "--tab")?;
        match cmd.first().map(String::as_str) {
            None | Some("" | "batch" | "mcp" | "--backend" | "--session" | "_serve") => {
                return Err("invalid or nested batch command".into());
            }
            _ => {}
        }
    }
    let mut output = Vec::new();
    let mut failed = false;
    for (i, command) in commands.iter().enumerate() {
        let (named, cmd) = option(command, "--tab")?;
        let result = browser.command(named.or(tab), cmd);
        let ok = result.is_ok();
        failed |= !ok;
        if !flags.last || !ok || i + 1 == commands.len() {
            let text = result.unwrap_or_else(|err| err.to_string());
            if flags.json {
                let mut row = if flags.omit {
                    json!({"index":i})
                } else {
                    json!({"command": command})
                };
                row["success"] = ok.into();
                row[if ok { "result" } else { "error" }] = text.into();
                output.push(row.to_string());
            } else if ok {
                output.push(text);
            } else {
                output.push(format!("command {i}: {text}"));
            }
        }
        if flags.bail && !ok {
            break;
        }
    }
    let text = if flags.json {
        format!("[{}]", output.join(","))
    } else {
        output.join("\n\n")
    };
    if failed { Err(text.into()) } else { Ok(text) }
}
