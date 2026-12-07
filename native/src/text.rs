//! 문구·MCP 도구 정의. 정본은 Python 패키지의 src/stoner/shared/*.json (stoner.shared 가 같은 파일을 읽음).
//! 표시 언어는 i18n.lang 과 같은 규칙: STONER_LANG(ko·en 일 때, 매번 확인) > DB setting lang(처음 한 번 읽어 고정) > ko.
use rusqlite::{Connection, OptionalExtension};
use serde_json::{Map, Value};
use std::sync::OnceLock;

const STRINGS_JSON: &str = include_str!("../../src/stoner/shared/strings.json");
const MCP_TOOLS_JSON: &str = include_str!("../../src/stoner/shared/mcp_tools.json");
const FEATURES_JSON: &str = include_str!("../../src/stoner/shared/features.json");

fn strings() -> &'static Map<String, Value> {
    static S: OnceLock<Map<String, Value>> = OnceLock::new();
    S.get_or_init(|| serde_json::from_str(STRINGS_JSON).expect("shared/strings.json"))
}

static DB_LANG: OnceLock<bool> = OnceLock::new();

/// DB 를 못 읽으면 고정하지 않고 ko (다음에 다시 시도) — i18n.lang 과 같음
pub fn is_en(conn: Option<&Connection>) -> bool {
    match std::env::var("STONER_LANG").as_deref() {
        Ok("en") => return true,
        Ok("ko") => return false,
        _ => {}
    }
    if let Some(en) = DB_LANG.get() {
        return *en;
    }
    let Some(conn) = conn else { return false };
    match conn
        .query_row("SELECT value FROM setting WHERE key = 'lang'", [], |r| {
            r.get::<_, String>(0)
        })
        .optional()
    {
        Ok(found) => *DB_LANG.get_or_init(|| found.as_deref() == Some("en")),
        Err(_) => false,
    }
}

/// shared.text: 문구 ID → 현재 언어 문구, `{name}` 자리를 채움 (str.format 처럼 한 번만 훑음).
/// 없는 ID 는 프로그램 오류라 panic (비교 테스트가 잡음)
pub fn text(key: &str, en: bool, kw: &[(&str, &str)]) -> String {
    let entry = strings()
        .get(key)
        .unwrap_or_else(|| panic!("shared/strings.json 에 {key} 없음"));
    let pick = |lang: &str| entry.get(lang).and_then(Value::as_str);
    let template = (if en { pick("en") } else { None })
        .or_else(|| pick("ko"))
        .expect("ko 문구");
    if kw.is_empty() {
        return template.to_string();
    }
    let mut out = String::new();
    let mut rest = template;
    while let Some(start) = rest.find('{') {
        out.push_str(&rest[..start]);
        let after = &rest[start + 1..];
        match after.find('}') {
            Some(end) => {
                let name = &after[..end];
                match kw.iter().find(|(k, _)| *k == name) {
                    Some((_, v)) => out.push_str(v),
                    None => out.push_str(&rest[start..start + end + 2]),
                }
                rest = &after[end + 1..];
            }
            None => {
                out.push('{');
                rest = after;
            }
        }
    }
    out.push_str(rest);
    out
}

fn localize(v: &Value, en: bool) -> Value {
    match v {
        Value::Object(m) if m.len() == 1 && m.get("text").is_some_and(Value::is_string) => {
            Value::String(text(m["text"].as_str().unwrap_or_default(), en, &[]))
        }
        Value::Object(m) => Value::Object(
            m.iter()
                .map(|(k, x)| (k.clone(), localize(x, en)))
                .collect(),
        ),
        Value::Array(a) => Value::Array(a.iter().map(|x| localize(x, en)).collect()),
        other => other.clone(),
    }
}

/// shared.mcp_tools: tools/list 결과
pub fn mcp_tools(en: bool) -> Value {
    let raw: Value = serde_json::from_str(MCP_TOOLS_JSON).expect("shared/mcp_tools.json");
    localize(&raw, en)
}

/// features.visible_tools: 꺼진 확장(L1 프리셋)의 도구를 뺀 tools/list 결과.
/// setting features 가 없으면(프리셋 전 설치) 모두 켜짐. 도구 → 확장 이름은 shared/features.json
pub fn visible_mcp_tools(conn: &Connection, en: bool) -> rusqlite::Result<Value> {
    let tools = mcp_tools(en);
    let chosen: Option<String> = conn
        .query_row("SELECT value FROM setting WHERE key = 'features'", [], |r| r.get(0))
        .optional()?;
    let Some(chosen) = chosen else { return Ok(tools) };
    let on: Vec<&str> = chosen.split(',').map(str::trim).filter(|n| !n.is_empty()).collect();
    let map: Value = serde_json::from_str(FEATURES_JSON).expect("shared/features.json");
    let owner = |name: &str| map["tools"].get(name).and_then(Value::as_str).map(str::to_string);
    Ok(match tools {
        Value::Array(items) => Value::Array(
            items
                .into_iter()
                .filter(|t| match t.get("name").and_then(Value::as_str).and_then(owner) {
                    Some(feature) => on.contains(&feature.as_str()),
                    None => true,
                })
                .collect(),
        ),
        other => other,
    })
}

/// report.ago
pub fn ago(ts: Option<f64>, now: f64, en: bool) -> String {
    let Some(ts) = ts else { return "-".into() };
    let sec = (now - ts).max(0.0);
    for (key, size) in [
        ("ago.days", 86400.0),
        ("ago.hours", 3600.0),
        ("ago.minutes", 60.0),
    ] {
        if sec >= size {
            return text(
                key,
                en,
                &[("n", &((sec / size).floor() as i64).to_string())],
            );
        }
    }
    text("ago.now", en, &[])
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn every_tool_text_id_exists() {
        for en in [false, true] {
            let tools = mcp_tools(en);
            assert!(!serde_json::to_string(&tools).unwrap().contains("\"text\":"));
        }
    }

    #[test]
    fn format_fills_named_fields() {
        assert_eq!(text("mcp.sent", false, &[("id", "ab12")]), "보냄 #ab12");
        assert_eq!(text("mcp.sent", true, &[("id", "ab12")]), "sent #ab12");
        assert!(text("hook.codex_session", true, &[("session_id", "x")])
            .starts_with("[stoner] 이 세션 ID: x"));
    }
}
