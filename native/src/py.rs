//! Python 과 같은 결과를 내기 위한 작은 도구 (json.dumps 구분자, str 공백·줄 판정, 참/거짓, pathlib 정규화, expanduser).
use serde_json::ser::Formatter;
use serde_json::Value;
use std::ffi::{CStr, CString};
use std::io;

/// json.dumps(ensure_ascii=False) 와 같은 구분자(", " · ": ")
struct PyFormatter;

impl Formatter for PyFormatter {
    fn begin_array_value<W: ?Sized + io::Write>(
        &mut self,
        w: &mut W,
        first: bool,
    ) -> io::Result<()> {
        if first {
            Ok(())
        } else {
            w.write_all(b", ")
        }
    }
    fn begin_object_key<W: ?Sized + io::Write>(
        &mut self,
        w: &mut W,
        first: bool,
    ) -> io::Result<()> {
        if first {
            Ok(())
        } else {
            w.write_all(b", ")
        }
    }
    fn begin_object_value<W: ?Sized + io::Write>(&mut self, w: &mut W) -> io::Result<()> {
        w.write_all(b": ")
    }
}

pub fn dumps(v: &Value) -> String {
    let mut buf = Vec::new();
    let mut ser = serde_json::Serializer::with_formatter(&mut buf, PyFormatter);
    serde::Serialize::serialize(v, &mut ser).expect("serialize");
    String::from_utf8(buf).expect("utf8")
}

/// json.dumps(list_of_str) 기본값(ensure_ascii=True). message.refs 컬럼에 저장되는 모양
pub fn dumps_ascii_list(items: &[&str]) -> String {
    let mut out = String::from("[");
    for (i, s) in items.iter().enumerate() {
        if i > 0 {
            out.push_str(", ");
        }
        out.push('"');
        for c in s.chars() {
            match c {
                '"' => out.push_str("\\\""),
                '\\' => out.push_str("\\\\"),
                '\n' => out.push_str("\\n"),
                '\r' => out.push_str("\\r"),
                '\t' => out.push_str("\\t"),
                '\u{8}' => out.push_str("\\b"),
                '\u{c}' => out.push_str("\\f"),
                ' '..='~' => out.push(c),
                _ => {
                    let mut units = [0u16; 2];
                    for u in c.encode_utf16(&mut units) {
                        out.push_str(&format!("\\u{u:04x}"));
                    }
                }
            }
        }
        out.push('"');
    }
    out.push(']');
    out
}

/// str.isspace() — Rust 의 유니코드 공백에 \x1c-\x1f(Python 은 구분 문자도 공백으로 봄)를 더함
pub fn isspace(c: char) -> bool {
    c.is_whitespace() || ('\x1c'..='\x1f').contains(&c)
}

pub fn strip(s: &str) -> &str {
    s.trim_matches(isspace)
}

/// str.splitlines()
pub fn splitlines(s: &str) -> Vec<&str> {
    let mut lines = Vec::new();
    let mut start = 0;
    let mut it = s.char_indices().peekable();
    while let Some((i, c)) = it.next() {
        if matches!(
            c,
            '\n' | '\r'
                | '\x0b'
                | '\x0c'
                | '\x1c'
                | '\x1d'
                | '\x1e'
                | '\u{85}'
                | '\u{2028}'
                | '\u{2029}'
        ) {
            lines.push(&s[start..i]);
            start = i + c.len_utf8();
            if c == '\r' && matches!(it.peek(), Some((_, '\n'))) {
                it.next();
                start += 1;
            }
        }
    }
    if start < s.len() {
        lines.push(&s[start..]);
    }
    lines
}

/// bool(value) — JSON 값의 Python 참/거짓
pub fn truthy(v: &Value) -> bool {
    match v {
        Value::Null => false,
        Value::Bool(b) => *b,
        Value::Number(n) => n.as_f64().is_some_and(|f| f != 0.0),
        Value::String(s) => !s.is_empty(),
        Value::Array(a) => !a.is_empty(),
        Value::Object(o) => !o.is_empty(),
    }
}

fn pw_dir(pw: *mut libc::passwd) -> Option<String> {
    if pw.is_null() {
        return None;
    }
    // SAFETY: getpwnam·getpwuid 가 돌려준 non-null 구조체의 pw_dir 은 NUL 로 끝나는 문자열
    Some(
        unsafe { CStr::from_ptr((*pw).pw_dir) }
            .to_string_lossy()
            .into_owned(),
    )
}

/// os.path.expanduser 와 같은 규칙 (`~`, `~/…`, `~user/…`). 홈을 못 찾으면 그대로
pub fn expanduser(path: &str) -> String {
    if !path.starts_with('~') {
        return path.to_string();
    }
    let i = path[1..].find('/').map_or(path.len(), |n| n + 1);
    let home = if i == 1 {
        match std::env::var_os("HOME") {
            Some(h) => Some(h.to_string_lossy().into_owned()),
            // SAFETY: 인자 없는 libc 호출, 반환 포인터는 pw_dir 에서 null 확인
            None => pw_dir(unsafe { libc::getpwuid(libc::getuid()) }),
        }
    } else {
        CString::new(&path[1..i])
            .ok()
            .and_then(|name| pw_dir(unsafe { libc::getpwnam(name.as_ptr()) }))
    };
    let Some(home) = home else {
        return path.to_string();
    };
    let joined = format!("{}{}", home.trim_end_matches('/'), &path[i..]);
    if joined.is_empty() {
        "/".into()
    } else {
        joined
    }
}

/// Path.home()
pub fn home() -> String {
    expanduser("~")
}

/// pathlib 이 문자열을 정규화한 모양 (중복 `/`·`.` 제거, `..` 은 그대로). 부모·이어 붙이기도 pathlib 과 같게
#[derive(Clone, PartialEq, Eq, PartialOrd, Ord, Debug)]
pub struct PPath {
    pub abs: bool,
    pub comps: Vec<String>,
}

impl PPath {
    pub fn parse(s: &str) -> PPath {
        PPath {
            abs: s.starts_with('/'),
            comps: s
                .split('/')
                .filter(|c| !c.is_empty() && *c != ".")
                .map(String::from)
                .collect(),
        }
    }
    pub fn to_s(&self) -> String {
        if self.abs {
            format!("/{}", self.comps.join("/"))
        } else if self.comps.is_empty() {
            ".".into()
        } else {
            self.comps.join("/")
        }
    }
    pub fn join(&self, other: &PPath) -> PPath {
        if other.abs {
            return other.clone();
        }
        let mut comps = self.comps.clone();
        comps.extend(other.comps.iter().cloned());
        PPath {
            abs: self.abs,
            comps,
        }
    }
    pub fn child(&self, name: &str) -> PPath {
        let mut p = self.clone();
        p.comps.push(name.into());
        p
    }
    pub fn parent(&self) -> PPath {
        let mut p = self.clone();
        p.comps.pop();
        p
    }
    /// p == p.parent (루트 또는 ".")
    pub fn is_top(&self) -> bool {
        self.comps.is_empty()
    }
    pub fn exists(&self) -> bool {
        std::fs::metadata(self.to_s()).is_ok()
    }
    pub fn is_file(&self) -> bool {
        std::fs::metadata(self.to_s()).is_ok_and(|m| m.is_file())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn splitlines_matches_python() {
        assert_eq!(
            splitlines("a\r\nb\rc\n\nd\x0be\u{2028}"),
            vec!["a", "b", "c", "", "d", "e"]
        );
        assert_eq!(splitlines(""), Vec::<&str>::new());
        assert_eq!(splitlines("\n"), vec![""]);
    }

    #[test]
    fn dumps_uses_python_separators() {
        let v = serde_json::json!({"a": [1, "한"], "b": {"c": null}});
        assert_eq!(dumps(&v), r#"{"a": [1, "한"], "b": {"c": null}}"#);
        assert_eq!(
            dumps_ascii_list(&["x", "\u{d55c}", "\u{1f600}"]),
            "[\"x\", \"\\ud55c\", \"\\ud83d\\ude00\"]"
        );
    }

    #[test]
    fn ppath_normalizes_like_pathlib() {
        assert_eq!(PPath::parse("/a//b/./c/").to_s(), "/a/b/c");
        assert_eq!(PPath::parse("a/../b").to_s(), "a/../b");
        assert_eq!(PPath::parse("").to_s(), ".");
        assert!(PPath::parse("/").is_top());
    }
}
