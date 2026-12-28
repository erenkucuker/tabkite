use super::{Dormer, Result};
use serde_json::{Value, json};

pub(super) const COMMANDS: &[&str] = &[
    "click",
    "dblclick",
    "type",
    "fill",
    "press",
    "keyboard",
    "mouse",
    "hover",
    "focus",
    "check",
    "uncheck",
    "select",
    "scroll",
    "scrollintoview",
    "tap",
    "highlight",
    "upload",
];

fn act(d: &mut Dormer, tab: &str, locator: Option<&str>, mut args: Value) -> Result<()> {
    if let Some(locator) = locator {
        args["locator"] = locator.into();
    }
    args["timeoutMs"] = 1000.into();
    d.call(tab, "act", args)?;
    Ok(())
}

fn element(d: &mut Dormer, tab: &str, target: &str, op: &str, data: Value) -> Result<Value> {
    d.with_element(tab, target, |d, selector| {
        let input =
            json!({"op":op,"selector":selector,"marked":target.starts_with("@e"),"data":data});
        d.eval(tab, &format!("({})({input})", include_str!("interact.js")))
    })
}

fn send(d: &mut Dormer, tab: &str, target: &str, pointer: bool, action: Value) -> Result<()> {
    // Raw CSS bypasses the reference resolver's hit test. Dormer would
    // otherwise dispatch the pointer to an overlay at the target's center.
    if pointer && !target.starts_with("@e") {
        element(d, tab, target, "hit", Value::Null)?;
    }
    d.with_target(tab, target, pointer, |d, locator| {
        act(d, tab, Some(locator), action)
    })
}

fn keyboard(d: &mut Dormer, tab: &str, mode: &str, text: &str) -> Result<()> {
    let mut input = json!({"mode":mode});
    if mode == "press" {
        let mut key = text;
        let mut modifiers = String::new();
        while key != "+"
            && let Some((name, rest)) = key.split_once('+')
        {
            let modifier = match name.to_ascii_lowercase().as_str() {
                "ctrl" | "control" => "Control",
                "cmd" | "command" | "meta" => "Command",
                "shift" => "Shift",
                "alt" | "option" => "Option",
                _ => return Err("unknown key modifier".into()),
            };
            if !modifiers.is_empty() {
                modifiers.push('+');
            }
            modifiers.push_str(modifier);
            key = rest;
        }
        // Only these keys have a native responder mapping in Dormer.
        if matches!(
            key,
            "Enter"
                | "Tab"
                | "Escape"
                | "Space"
                | "ArrowUp"
                | "ArrowDown"
                | "ArrowLeft"
                | "ArrowRight"
        ) {
            let mut args = json!({"action":"press_key","key":key});
            if !modifiers.is_empty() {
                args["modifiers"] = modifiers.into();
            }
            return act(d, tab, None, args);
        }
        input["modifiers"] = modifiers.into();
        input["text"] = key.into();
    } else {
        input["text"] = text.into();
    }
    d.eval(
        tab,
        &format!("({})({input})", include_str!("interact_keyboard.js")),
    )?;
    Ok(())
}

fn scroll(d: &mut Dormer, tab: &str, args: &[&str], selector: Option<&str>) -> Result<()> {
    let amount = match args {
        [] | [_] => 300,
        [_, px] => px.parse::<i32>().map_err(|_| "expected scroll pixels")?,
        _ => return Err("scroll [direction] [pixels] [--selector target]".into()),
    };
    let (x, y) = match args.first().copied().unwrap_or("down") {
        "up" => (0, -i64::from(amount)),
        "down" => (0, i64::from(amount)),
        "left" => (-i64::from(amount), 0),
        "right" => (i64::from(amount), 0),
        _ => return Err("expected up, down, left or right".into()),
    };
    let action = json!({"action":"scroll","deltaX":x,"deltaY":y});
    match selector {
        None => act(d, tab, None, action),
        Some(sel) => d.with_target(tab, sel, false, |d, locator| {
            act(d, tab, Some(locator), action)
        }),
    }
}

pub(super) fn run(
    d: &mut Dormer,
    tab: &str,
    op: &str,
    args: &[String],
    observe: &mut bool,
) -> Result<String> {
    let mut by = None;
    let mut clear = op == "fill";
    let mut selector = None;
    let mut operands = Vec::with_capacity(args.len());
    let mut it = args.iter().map(String::as_str);
    while let Some(arg) = it.next() {
        match arg {
            "--" => {
                operands.extend(it);
                break;
            }
            "--by" if op == "select" && by.is_none() => match it.next() {
                Some(mode @ ("value" | "label")) => by = Some(mode),
                _ => return Err("select --by value|label".into()),
            },
            "--clear" if op == "type" && !clear => clear = true,
            "--observe" if it.len() == 0 => *observe = true,
            "-s" | "--selector" if op == "scroll" && selector.is_none() => {
                selector = Some(it.next().ok_or("missing scroll selector")?);
            }
            flag if flag.starts_with("--") => {
                return Err(format!("unexpected {op} option: {flag}").into());
            }
            value => operands.push(value),
        }
    }
    match (op, operands.as_slice()) {
        ("scroll", args) => scroll(d, tab, args, selector)?,
        ("mouse", [phase, x, y, button, count, modifiers, dx, dy]) => {
            act(
                d,
                tab,
                None,
                json!({
                    "action":"mouse", "native":true, "key":phase, "value":button,
                    "x":x.parse::<f64>()?, "y":y.parse::<f64>()?,
                    "text":count.parse::<u32>()?.to_string(), "modifiers":modifiers,
                    "deltaX":dx.parse::<f64>()?, "deltaY":dy.parse::<f64>()?
                }),
            )?;
        }
        // The private test adapter stages flat, opaque basenames. The native
        // picker, not a pointer hit test, targets the resolved file input.
        ("upload", [target, "files", manifest]) if std::env::var_os("TABKITE_EVENTS").is_some() => {
            d.call(
                tab,
                "act",
                json!({"action":"upload_files","locator":target,"path":manifest}),
            )?;
        }
        ("press", [key]) => keyboard(d, tab, "press", key)?,
        ("keyboard", [mode @ ("type" | "inserttext"), text]) => keyboard(d, tab, mode, text)?,
        ("keyboard", _) => return Err("keyboard type|inserttext TEXT".into()),
        ("press", _) => return Err("press KEY".into()),
        ("focus" | "scrollintoview" | "highlight", [target]) => {
            element(d, tab, target, op, Value::Null)?;
        }
        ("check" | "uncheck", [target]) => {
            let checked = op == "check";
            if element(d, tab, target, op, Value::Null)? != checked {
                send(d, tab, target, true, json!({"action":"click"}))?;
                if element(d, tab, target, op, Value::Null)? != checked {
                    return Err("click did not change checked state".into());
                }
            }
        }
        ("select", [target, values @ ..]) if !values.is_empty() => {
            let value = if values.len() == 1 && by != Some("label") {
                json!(values[0])
            } else {
                element(d, tab, target, op, json!({"by":by,"values":values}))?
            };
            if values.len() == 1 {
                send(
                    d,
                    tab,
                    target,
                    false,
                    json!({"action":"select_option","value":value}),
                )?;
            }
        }
        ("type" | "fill", [target, text]) => {
            send(
                d,
                tab,
                target,
                false,
                json!({"action":"type","text":text,"clear":clear}),
            )?;
        }
        (_, [target, values @ ..]) => {
            let action = match (op, values) {
                ("click" | "tap", []) => json!({"action":"click"}),
                ("dblclick", []) => json!({"action":"double_click"}),
                ("hover", []) => json!({"action":"hover"}),
                ("upload", [path]) => json!({"action":"upload_file","path":path}),
                _ => return Err(format!("invalid arguments for {op}").into()),
            };
            send(d, tab, target, true, action)?;
        }
        _ => return Err(format!("{op} requires a selector or @eN").into()),
    }
    Ok("OK".into())
}
