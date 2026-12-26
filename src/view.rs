use crate::Result;
use serde_json::Value;
use std::fmt::Write;

#[derive(Clone, Default, PartialEq)]
pub struct Filter {
    pub interactive: bool,
    pub selector: Option<String>,
    pub depth: Option<u16>,
}

impl Filter {
    pub fn parse(args: &[String], previous: &Self) -> Result<(Self, bool)> {
        let mut filter = Self::default();
        let mut delta = false;
        let mut flags = args.iter();
        while let Some(flag) = flags.next() {
            match flag.as_str() {
                "--delta" => delta = true,
                "-c" | "--compact" => {} // Hybrid snapshots are already compact.
                "-i" | "--interactive" => filter.interactive = true,
                "-s" | "--selector" => {
                    filter.selector = Some(
                        flags
                            .next()
                            .filter(|s| !s.is_empty())
                            .ok_or("missing CSS selector")?
                            .clone(),
                    )
                }
                "-d" | "--depth" => {
                    filter.depth = Some(flags.next().ok_or("missing depth")?.parse()?)
                }
                _ => return Err(format!("unknown snapshot option: {flag}").into()),
            }
        }
        if delta && filter == Self::default() {
            filter = previous.clone();
        }
        Ok((filter, delta))
    }
}

#[derive(Default)]
pub struct View {
    pub filter: Filter,
    document: Option<String>,
    text: String,
}

impl View {
    pub fn reset(&mut self) {
        *self = Self::default();
    }
    pub fn render(&mut self, mut page: Value, filter: Filter, delta: bool) -> Result<String> {
        let (Value::String(document), Value::String(text)) =
            (page["document"].take(), page["text"].take())
        else {
            return Err("invalid snapshot".into());
        };
        let diff = if delta && self.document.as_ref() == Some(&document) && self.filter == filter {
            splice(&self.text, &text)
        } else {
            None
        };
        *self = Self {
            document: Some(document),
            filter,
            text,
        };
        Ok(diff.unwrap_or_else(|| {
            if self.text.is_empty() {
                "(empty)".into()
            } else {
                self.text.clone()
            }
        }))
    }
}

const MULTI: &str = "delta (apply in listed order, highest row first)";
const MAX_EDITS: usize = 128;
type Point = (usize, usize); // consumed rows in (before, after)

// Myers' frontier at distance d is indexed by the number of deletions (0..=d).
// Choose the predecessor that reaches furthest along this diagonal.
fn step(frontier: &[Point], deletes: usize) -> (usize, Point) {
    if deletes == 0 || (deletes < frontier.len() && frontier[deletes - 1].0 < frontier[deletes].0) {
        let (x, y) = frontier[deletes];
        (deletes, (x, y + 1))
    } else {
        let (x, y) = frontier[deletes - 1];
        (deletes - 1, (x + 1, y))
    }
}

// Common ends have already been stripped. Bound both the trace and the cost of
// comparing repeated rows, falling back to a single splice on extensive rewrites.
fn hunks(old: &[&str], new: &[&str]) -> Option<Vec<(Point, Point)>> {
    let mut budget: usize = 8 * 1024 * 1024;
    let mut trace = vec![vec![(0, 0)]];
    for distance in 1..=MAX_EDITS {
        let mut frontier = Vec::with_capacity(distance + 1);
        for deletes in 0..=distance {
            let (_, (mut x, mut y)) = step(&trace[distance - 1], deletes);
            while x < old.len() && y < new.len() {
                budget = budget.checked_sub(old[x].len().min(new[y].len()) + 1)?;
                if old[x] != new[y] {
                    break;
                }
                x += 1;
                y += 1;
            }
            if (x, y) == (old.len(), new.len()) {
                // Backtracking gives application order: later rows first, so
                // insertions and deletions cannot shift any remaining offsets.
                let mut edits: Vec<(Point, Point)> = Vec::new();
                let mut k = deletes;
                for previous in trace.iter().rev() {
                    let (index, end) = step(previous, k);
                    let start = previous[index];
                    // Keep a gap cheaper than even the shortest extra header.
                    if let Some((next, _)) = edits.last_mut()
                        && row_bytes(&new[end.1..next.1]) <= "\ndelta 1 -1 +1".len()
                    {
                        *next = start;
                    } else {
                        edits.push((start, end));
                    }
                    k = index;
                }
                return Some(edits);
            }
            frontier.push((x, y));
        }
        trace.push(frontier);
    }
    None
}

fn row_bytes(rows: &[&str]) -> usize {
    rows.iter().map(|s| s.len() + 1).sum()
}

fn multiple(prefix: usize, old: &[&str], new: &[&str], limit: usize) -> Option<String> {
    let edits = hunks(old, new)?;
    if edits.len() < 2 {
        return None;
    }
    let mut patch = MULTI.to_owned();
    for ((x, y), (end_x, end_y)) in edits {
        write!(
            patch,
            "\ndelta {} -{} +{}",
            prefix + x + 1,
            end_x - x,
            end_y - y
        )
        .unwrap();
        let rows = &new[y..end_y];
        if patch.len() + row_bytes(rows) >= limit {
            return None;
        }
        for row in rows {
            patch.push('\n');
            patch.push_str(row);
        }
    }
    Some(patch)
}

// Count a separator per row, including a virtual one after the last row.
// The same byte counts apply to patch payloads, which start with a newline.
fn common<'a>(pairs: impl Iterator<Item = (&'a str, &'a str)>) -> (usize, usize) {
    pairs
        .take_while(|(a, b)| a == b)
        .fold((0, 0), |(rows, bytes), (row, _)| {
            (rows + 1, bytes + row.len() + 1)
        })
}

fn splice(before: &str, after: &str) -> Option<String> {
    if before == after {
        return Some("unchanged".into());
    }
    if before.is_empty() || after.is_empty() {
        return None;
    }
    let a = before.split('\n');
    let b = after.split('\n');
    let (prefix, start) = common(a.clone().zip(b.clone()));
    let old = a.clone().count() - prefix;
    let new = b.clone().count() - prefix;
    let (suffix, tail) = common(a.clone().rev().zip(b.rev()).take(old.min(new)));
    let (old, new) = (old - suffix, new - suffix);
    let end = after.len() + 1 - tail;
    let mut single = format!("delta {} -{old} +{new}", prefix + 1);
    let cost = single.len() + (end - start);
    let limit = after.len().min(cost);

    // Only index the changed span, and cap the two borrowed row vectors at 4 MiB.
    if old > 0
        && new > 0
        && (4..=262_144).contains(&(old + new))
        && old.abs_diff(new) <= MAX_EDITS
        && limit > MULTI.len() + 2 * "\ndelta 1 -1 +1".len()
    {
        let mut left = Vec::with_capacity(old);
        left.extend(a.skip(prefix).take(old));
        let mut right = Vec::with_capacity(new);
        right.extend(after[start..end - 1].split('\n'));
        if let Some(patch) = multiple(prefix, &left, &right, limit) {
            return Some(patch);
        }
    }
    if cost >= after.len() {
        return None;
    }
    if new > 0 {
        single.reserve(end - start);
        single.push('\n');
        single.push_str(&after[start..end - 1]);
    }
    Some(single)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    // Consume exactly +N payload lines: a payload may itself resemble a header.
    fn reconstruct<'a>(before: &'a str, patch: &'a str) -> String {
        let mut rows: Vec<_> = before.split('\n').collect();
        let mut lines = patch.split('\n').peekable();
        let multi = lines.next_if_eq(&MULTI).is_some();
        let mut limit = usize::MAX;
        let mut count = 0;
        while let Some(header) = lines.next() {
            let mut words = header.split_whitespace();
            assert_eq!(words.next(), Some("delta"));
            let start = words.next().unwrap().parse::<usize>().unwrap() - 1;
            let n = |s: &str, sign| s.strip_prefix(sign).unwrap().parse::<usize>().unwrap();
            let old = n(words.next().unwrap(), '-');
            let new = n(words.next().unwrap(), '+');
            assert!(words.next().is_none());
            assert!(start < limit && start + old <= limit);
            rows.splice(start..start + old, (0..new).map(|_| lines.next().unwrap()));
            limit = start;
            count += 1;
        }
        assert_eq!(count > 1, multi);
        rows.join("\n")
    }

    #[test]
    fn nested_repeats_and_offset_changes_round_trip() {
        let branch = "  : category\n    : item\n    : item\n    @e3 button Choose\n".repeat(6);
        let a = format!(": start\n: remove\n{branch}: old\n{branch}: end");
        let b = format!(": start\n{branch}: new\n: extra\n{branch}: end\ndelta 2 -1 +1\n");
        let patch = splice(&a, &b).unwrap();
        assert_eq!(
            patch,
            format!(
                "{MULTI}\ndelta 53 -0 +2\ndelta 2 -1 +1\n\ndelta 27 -1 +2\n: new\n: extra\ndelta 2 -1 +0"
            )
        );
        assert_eq!(reconstruct(&a, &patch), b);
        let reverse = splice(&b, &a).unwrap();
        assert_eq!(reconstruct(&b, &reverse), a);
    }

    #[test]
    fn separated_changes_at_both_ends_do_not_resend_the_middle() {
        let middle = "  @e7 button Aç\n".repeat(10);
        let a = format!("{middle}: old");
        let b = format!(": new\n{middle}: changed");
        let patch = splice(&a, &b).unwrap();
        assert_eq!(
            patch,
            format!("{MULTI}\ndelta 11 -1 +1\n: changed\ndelta 1 -0 +1\n: new")
        );
        assert_eq!(reconstruct(&a, &patch), b);
    }

    #[test]
    fn prefer_shorter_single_or_full_over_multiple() {
        let a = ": unchanged title and heading\n: old\n: shared separator\n: old";
        let b = format!(
            ": unchanged title and heading\n: new\n: shared separator\n{}",
            "é".repeat(80)
        );
        let patch = splice(a, &b).unwrap();
        assert!(patch.starts_with("delta 2 -3 +3\n"));
        assert_eq!(reconstruct(a, &patch), b);
        assert!(
            splice(
                ": old\n: shared separator\n: old",
                ": new\n: shared separator\n: new"
            )
            .is_none()
        );
    }

    #[test]
    fn repeated_subsequences_round_trip_in_both_directions() {
        // All binary sequences of up to four rows, with ample unchanged context.
        let pages: Vec<_> = (1..32)
            .map(|bits| {
                let mut page = ": common heading ".repeat(8);
                for digit in format!("{bits:b}").chars().skip(1) {
                    page.push('\n');
                    page.push_str(&digit.to_string().repeat(85));
                }
                page
            })
            .collect();
        for a in &pages {
            for b in &pages {
                if a != b {
                    let patch = splice(a, b).unwrap();
                    assert!(patch.len() < b.len());
                    assert_eq!(reconstruct(a, &patch), *b);
                }
            }
        }
    }

    #[test]
    fn broad_rewrite_falls_back_to_one_reconstructable_splice() {
        let a = format!(
            ": common heading and controls\n{}: end",
            ": old\n".repeat(100)
        );
        let b = format!(
            ": common heading and controls\n{}: end",
            ": new\n".repeat(100)
        );
        let patch = splice(&a, &b).unwrap();
        assert_eq!(reconstruct(&a, &patch), b);
    }

    #[test]
    fn subsequent_deltas_start_from_the_last_rendered_view() {
        let mut view = View::default();
        let mut snapshot = |text: &str, selector: &str| {
            let filter = Filter {
                selector: Some(selector.to_owned()),
                ..Default::default()
            };
            view.render(json!({"document":"page","text":text}), filter, true)
                .unwrap()
        };
        let cards = "cards[12]{Name,Price}:\n".to_owned() + &"  Pear,2\n".repeat(12);
        let a = format!(": before\n{cards}: old");
        let b = format!(": after\n{cards}: new");
        let c = format!(": after\n{cards}: sold out");
        assert_eq!(snapshot(&a, "main"), a);
        assert_eq!(reconstruct(&a, &snapshot(&b, "main")), b);
        assert_eq!(snapshot(&c, "main"), "delta 15 -1 +1\n: sold out");
        assert_eq!(snapshot(&c, "#cart"), c);
        assert_eq!(snapshot(&c, "#cart"), "unchanged");
    }

    #[test]
    fn compact_delta_inherits_scope_but_explicit_filters_replace_it() {
        let prev = Filter {
            interactive: true,
            selector: Some("#cart".into()),
            depth: Some(3),
        };
        for flag in ["-c", "--compact"] {
            let (same, delta) = Filter::parse(&[flag.into(), "--delta".into()], &prev).unwrap();
            assert!(delta && same == prev);
            let (changed, delta) = Filter::parse(
                &["--delta".into(), flag.into(), "-d".into(), "2".into()],
                &prev,
            )
            .unwrap();
            assert!(delta && changed.depth == Some(2));
            assert!(!changed.interactive && changed.selector.is_none());
        }
    }

    #[test]
    fn empty_url_and_modal_transitions_replace_the_baseline() {
        let mut view = View::default();
        let scan = |url, modal, text| json!({"document": json!(["same-js-document", url, modal]).to_string(), "text": text});
        for (url, modal, text, expected) in [
            ("/", None, "", "(empty)"),
            ("/", None, "", "unchanged"),
            ("/", None, ": item", ": item"),
            ("/cart", None, ": item", ": item"),
            ("/cart", Some(1), ": item", ": item"),
            ("/cart", Some(1), ": item", "unchanged"),
            ("/cart", Some(2), ": item", ": item"),
            ("/cart", None, ": item", ": item"),
            ("/cart", None, "", "(empty)"),
        ] {
            let result = view
                .render(scan(url, modal, text), Filter::default(), true)
                .unwrap();
            assert_eq!(result, expected);
        }
    }

    #[test]
    fn repeated_rows_do_not_overlap() {
        let a = "@e1 link Example\n: same\n: same\n@e2 button Finish";
        let b = "@e1 link Example\n: same\n@e2 button Finish";
        assert_eq!(splice(a, b).unwrap(), "delta 3 -1 +0");
        assert_eq!(splice(b, a).unwrap(), "delta 3 -0 +1\n: same");
        assert!(splice(b, "").is_none());
    }
    #[test]
    fn changed_document_or_scope_resets_baseline() {
        let mut v = View::default();
        for (doc, interactive, expected) in [
            ("a", false, "item"),
            ("a", false, "unchanged"),
            ("b", false, "item"),
            ("b", true, "item"),
        ] {
            assert_eq!(
                v.render(
                    json!({"document":doc,"text":"item"}),
                    Filter {
                        interactive,
                        ..Default::default()
                    },
                    true
                )
                .unwrap(),
                expected
            );
        }
    }
}
