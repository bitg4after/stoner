//! Text renderer for the experimental one-shot dashboard. Python supplies the existing dashboard frame.
use crate::{delegate, python, Delegate};

mod core;
mod wide;
use serde::Deserialize;
use std::collections::HashSet;
use std::fmt::Write;

pub struct Once<'a> {
    root: &'a str,
    cols: usize,
    native_core: bool,
}

impl<'a> Once<'a> {
    pub fn parse(mut args: &[&'a str]) -> Option<Self> {
        let (mut once, mut root, mut cols, mut native_core) = (false, None, None, false);
        while let Some((flag, rest)) = args.split_first() {
            args = match (*flag, rest) {
                ("--once", _) if !once => {
                    once = true;
                    rest
                }
                ("--native-core", _) if !native_core => {
                    native_core = true;
                    rest
                }
                ("--root", [value, tail @ ..]) if root.is_none() && !value.starts_with('-') => {
                    root = Some(*value);
                    tail
                }
                ("--cols", [value, tail @ ..]) if cols.is_none() => {
                    let width: i32 = value.parse().ok()?;
                    if width > 16_384 {
                        return None;
                    }
                    cols = Some(width.max(0) as usize);
                    tail
                }
                _ => return None,
            };
        }
        once.then_some(Self {
            root: root.unwrap_or(""),
            cols: cols.unwrap_or(160),
            native_core,
        })
    }

    pub fn run(&self) -> Result<String, Delegate> {
        if self.native_core {
            return core::run(self.root, self.cols);
        }
        let Some(mut command) = python::command(&["-m", "stoner.top_snapshot", self.root]) else {
            return delegate("Python frame provider unavailable");
        };
        let output = command.output().map_err(|err| Delegate(err.to_string()))?;
        if !output.status.success() {
            return delegate("Python frame provider failed");
        }
        let frame: Frame =
            serde_json::from_slice(&output.stdout).map_err(|err| Delegate(err.to_string()))?;
        if !output.stderr.is_empty() {
            std::io::Write::write_all(&mut std::io::stderr().lock(), &output.stderr)
                .map_err(|err| Delegate(err.to_string()))?;
        }
        Ok(frame.render(self.cols))
    }
}

#[derive(Deserialize)]
struct Frame {
    wide: String,
    sections: Vec<Section>,
}

#[derive(Deserialize)]
struct Section {
    title: String,
    items: Vec<Item>,
}

#[derive(Deserialize)]
struct Item {
    text: String,
    sub: Option<String>,
}

impl Frame {
    fn render(&self, cols: usize) -> String {
        let wide: HashSet<char> = self.wide.chars().collect();
        render(
            &self.sections,
            cols,
            |ch| if wide.contains(&ch) { 2 } else { 1 },
        )
    }
}

fn render(sections: &[Section], cols: usize, width: impl Fn(char) -> usize + Copy) -> String {
    let mut out = String::new();
    for section in sections {
        let heading_width = section.title.chars().map(width).sum::<usize>();
        let fill = cols.saturating_sub(heading_width + 4);
        let _ = writeln!(out, "── {} {}", section.title, "─".repeat(fill));
        for item in &section.items {
            write_line(&mut out, "", &item.text, cols, width);
            if let Some(sub) = &item.sub {
                write_line(&mut out, "    └ ", sub, cols, width);
            }
        }
    }
    if out.is_empty() {
        out.push('\n'); // print(render_text([]))
    }
    out
}

fn write_line(
    out: &mut String,
    prefix: &str,
    content: &str,
    mut available: usize,
    width: impl Fn(char) -> usize,
) {
    for ch in prefix.chars().chain(content.chars()) {
        let size = width(ch);
        let Some(left) = available.checked_sub(size) else {
            break;
        };
        available = left;
        out.push(ch);
    }
    out.push('\n');
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn clips_at_display_columns_and_indents_continuation() {
        let frame: Frame = serde_json::from_str(
            r#"{"wide":"한글Ａ🧪","sections":[{"title":"한글","items":[{"text":"1234567한글","sub":"Ａ🧪"}]}]}"#,
        )
        .unwrap();
        assert_eq!(frame.render(9), "── 한글 ─\n1234567한\n    └ Ａ\n");
        assert_eq!(frame.render(1), "── 한글 \n1\n \n");
    }
}
