//! Read-only data projection for the four benchmark sections of `top --once`.
use super::{render, wide, Item, Section};
use crate::{db, delegate, now, py, text, Delegate};
use rusqlite::{Connection, OpenFlags, OptionalExtension, Params, Row};
use std::collections::{BTreeSet, HashMap};
use std::time::Duration;

type Result<T> = std::result::Result<T, Delegate>;

fn rows<T>(
    conn: &Connection,
    sql: &str,
    params: impl Params,
    read: impl FnMut(&Row<'_>) -> rusqlite::Result<T>,
) -> rusqlite::Result<Vec<T>> {
    let mut stmt = conn.prepare(sql)?;
    let mapped = stmt.query_map(params, read)?;
    mapped.collect()
}

fn tr(en: bool, ko: &'static str, english: &'static str) -> &'static str {
    if en {
        english
    } else {
        ko
    }
}

fn ago(timestamp: f64, now: f64, en: bool) -> String {
    let age = now - timestamp;
    for (key, size) in [
        ("ago.days", 86400.0),
        ("ago.hours", 3600.0),
        ("ago.minutes", 60.0),
    ] {
        if age >= size {
            return text::text(key, en, &[("n", &(age / size).floor().to_string())]);
        }
    }
    text::text("ago.now", en, &[])
}

fn wait_duration(age: f64, en: bool) -> String {
    for (unit, size) in [
        (tr(en, "일", "d"), 86400.0),
        (tr(en, "시간", "h"), 3600.0),
        (tr(en, "분", "m"), 60.0),
    ] {
        if age >= size {
            return format!("{}{unit}", (age / size).floor());
        }
    }
    tr(en, "방금", "just now").into()
}

fn cells<const N: usize>(items: [String; N]) -> Item {
    Item {
        text: items
            .into_iter()
            .filter(|value| !value.is_empty())
            .collect::<Vec<_>>()
            .join("  "),
        sub: None,
    }
}

fn section(title: String, mut items: Vec<Item>, en: bool) -> Section {
    if items.is_empty() {
        items.push(cells([tr(en, "없음", "none").into()]));
    }
    Section { title, items }
}

fn display_fit(text: &str, cols: usize) -> String {
    let mut used = 0;
    text.chars()
        .take_while(|ch| {
            used += wide::width(*ch);
            used <= cols
        })
        .collect()
}

fn setting(conn: &Connection, key: &str, default: f64) -> Result<f64> {
    Ok(db::get_setting(conn, key)?
        .and_then(|s| s.trim().parse::<f64>().ok())
        .unwrap_or(default))
}

#[derive(Debug)]
struct Touch {
    path: String,
    seen: f64,
    worked: bool,
}

#[derive(Debug)]
struct Session {
    id: String,
    agent: String,
    title: Option<String>,
    version: Option<String>,
    env: Option<String>,
    role: Option<String>,
    pid: Option<i64>,
    seen: f64,
    ended: bool,
    active: bool,
    continued: bool,
    start_turn: Option<f64>,
    end_turn: Option<f64>,
    wait: Option<(String, Option<f64>)>,
    touches: Vec<Touch>,
}

fn sessions(conn: &Connection) -> Result<Vec<Session>> {
    let mut all = rows(conn,
        "SELECT s.session_id,s.agent,s.title,s.agent_version,s.env_stack,r.role,s.pid,
                s.last_seen_at,s.ended_at IS NOT NULL,s.continued_in IS NOT NULL,
                COALESCE(s.last_prompt_at,CASE WHEN sw.session_id IS NOT NULL THEN s.started_at END),
                s.turn_ended_at,w.reason,w.since
         FROM agent_session s
         LEFT JOIN session_role r ON r.session_id=s.session_id
         LEFT JOIN spawned_work sw ON sw.session_id=s.session_id
         LEFT JOIN session_wait w ON w.session_id=s.session_id AND w.cleared_at IS NULL", [], |r| {
        let reason: Option<String> = r.get(12)?;
        Ok(Session {
            id:r.get(0)?, agent:r.get(1)?, title:r.get(2)?, version:r.get(3)?, env:r.get(4)?,
            role:r.get(5)?, pid:r.get(6)?, seen:r.get(7)?, ended:r.get(8)?, active:false,
            continued:r.get(9)?, start_turn:r.get(10)?, end_turn:r.get(11)?,
            wait: reason.map(|reason| r.get(13).map(|since| (reason, since))).transpose()?,
            touches:vec![],
        })
    })?;
    let mut touches: HashMap<String, Vec<Touch>> = HashMap::new();
    for (sid, touch) in rows(conn,
        "SELECT session_id,worktree_path,last_seen_at,worked_at IS NOT NULL FROM session_worktree ORDER BY rowid",
        [], |r| Ok((r.get(0)?, Touch { path:r.get(1)?, seen:r.get(2)?, worked:r.get(3)? })))? {
        touches.entry(sid).or_default().push(touch);
    }
    for s in &mut all {
        let alive = db::alive(s.pid);
        if matches!(s.agent.as_str(), "claude" | "codex") && (!s.ended || alive) {
            return delegate("native core does not resolve live Claude/Codex session identities");
        }
        s.active = !s.ended && alive;
        s.touches = touches.remove(&s.id).unwrap_or_default();
        if s.continued && s.touches.is_empty() {
            s.active = false;
        }
    }
    Ok(all)
}

fn session_section(
    all: &[Session],
    work_tags: &HashMap<String, Vec<String>>,
    units_by_path: &HashMap<String, String>,
    root: &str,
    now: f64,
    en: bool,
) -> Section {
    let mut active = all
        .iter()
        .filter(|s| s.active)
        .map(|s| {
            (
                s,
                s.touches
                    .iter()
                    .map(|t| t.seen)
                    .reduce(f64::max)
                    .unwrap_or(s.seen),
            )
        })
        .collect::<Vec<_>>();
    active.sort_by(|a, b| b.1.total_cmp(&a.1));
    let count = active.len();
    let items = active
        .into_iter()
        .take(12)
        .map(|(s, seen)| {
            let paths = s
                .touches
                .iter()
                .filter(|t| t.worked)
                .map(|t| t.path.as_str())
                .collect::<BTreeSet<_>>();
            let tags = paths
                .iter()
                .filter_map(|path| units_by_path.get(*path))
                .filter_map(|unit| work_tags.get(unit))
                .flatten()
                .map(String::as_str)
                .collect::<BTreeSet<_>>();
            let mut touched = paths
                .into_iter()
                .map(|path| path.strip_prefix(root).unwrap_or(path))
                .collect::<Vec<_>>()
                .join(", ");
            if touched.is_empty() {
                touched.push('-');
            }
            let looked = s.touches.iter().filter(|t| !t.worked).count();
            if looked != 0 {
                touched.push_str(&if en {
                    format!("  (looked at {looked})")
                } else {
                    format!("  (참고 {looked}곳)")
                });
            }
            let role = s
                .role
                .as_ref()
                .map_or(String::new(), |role| format!("[{role}] "));
            let tag_suffix = tags
                .into_iter()
                .map(|name| format!(" #{name}"))
                .collect::<String>();
            let title = format!("{role}{}{tag_suffix}", nonempty(s.title.as_deref(), "-"));
            cells([
                s.id.chars().take(8).collect(),
                s.agent.clone(),
                display_fit(&title, 36),
                nonempty(s.version.as_deref(), "?").into(),
                nonempty(s.env.as_deref(), "-").into(),
                ago(seen, now, en),
                touched,
            ])
        })
        .collect();
    section(
        if en {
            format!("Live sessions {count}")
        } else {
            format!("살아 있는 세션 {count}")
        },
        items,
        en,
    )
}

fn nonempty<'a>(value: Option<&'a str>, default: &'a str) -> &'a str {
    value.filter(|s| !s.is_empty()).unwrap_or(default)
}

#[derive(Default)]
struct WorktreeGroup {
    last: f64,
    is_work: bool,
    touched: bool,
    worked: bool,
    tiers: Vec<(String, usize)>,
}

fn worktrees(
    conn: &Connection,
    all: &[Session],
) -> Result<(HashMap<String, WorktreeGroup>, HashMap<String, String>)> {
    let mut live_paths = HashMap::new();
    for t in all.iter().filter(|s| s.active).flat_map(|s| &s.touches) {
        *live_paths.entry(t.path.as_str()).or_insert(false) |= t.worked;
    }
    let mut groups = HashMap::<String, WorktreeGroup>::new();
    let mut paths = HashMap::new();
    for (path, unit, tier, last, base) in rows(
        conn,
        "SELECT path,work_unit_id,tier,COALESCE(last_active_at,0),is_base FROM worktree
         WHERE removed_at IS NULL ORDER BY rowid",
        [],
        |r| {
            Ok((
                r.get::<_, String>(0)?,
                r.get::<_, String>(1)?,
                r.get::<_, Option<String>>(2)?,
                r.get::<_, f64>(3)?,
                r.get::<_, bool>(4)?,
            ))
        },
    )? {
        let group = groups.entry(unit.clone()).or_default();
        group.last = group.last.max(last);
        group.is_work |= !base;
        if let Some(worked) = live_paths.get(path.as_str()) {
            group.touched = true;
            group.worked |= *worked;
        }
        let tier = tier.unwrap_or_else(|| "None".into());
        if let Some((_, count)) = group.tiers.iter_mut().find(|(name, _)| *name == tier) {
            *count += 1;
        } else {
            group.tiers.push((tier, 1));
        }
        if !base {
            paths.insert(path, unit);
        }
    }
    Ok((groups, paths))
}

fn work_section(
    conn: &Connection,
    groups: &HashMap<String, WorktreeGroup>,
    tags: &HashMap<String, Vec<String>>,
    root: &str,
    now: f64,
    en: bool,
) -> Result<Section> {
    let mut units = Vec::new();
    for (id, ticket, title, status, closed) in rows(conn,
        "SELECT id,ticket_key,title,jira_status,COALESCE(jira_category='done',0) FROM work_unit ORDER BY rowid",
        [], |r| Ok((r.get::<_,String>(0)?, r.get::<_,Option<String>>(1)?, r.get::<_,Option<String>>(2)?,
                    r.get::<_,Option<String>>(3)?, r.get::<_,bool>(4)?)))? {
        if let Some(g) = groups.get(&id).filter(|g| g.is_work && (g.touched || g.last >= now - 7.0*86400.0)) {
            units.push((id,ticket,title,status,closed,g));
        }
    }
    units.sort_by(|a, b| {
        (a.4, !(a.5.worked && !a.4))
            .cmp(&(b.4, !(b.5.worked && !b.4)))
            .then_with(|| b.5.last.total_cmp(&a.5.last))
    });
    let count = units.len();
    let mut items = vec![];
    for (id, ticket, title, status, closed, g) in units.into_iter().take(15) {
        let key = id.strip_prefix("untracked:").unwrap_or(&id);
        let title = nonempty(title.as_deref(), key.strip_prefix(root).unwrap_or(key));
        let tag_suffix = tags
            .get(&id)
            .map_or(String::new(), |names| format!("  {}", tags_label(names)));
        let tier_text = g
            .tiers
            .iter()
            .map(|(tier, n)| {
                let tier = if en {
                    match tier.as_str() {
                        "진행중" => "active",
                        "자동정리" => "auto-clean",
                        "확인필요" => "needs review",
                        "보호" => "protected",
                        other => other,
                    }
                } else {
                    tier
                };
                format!("{tier}{n}")
            })
            .collect::<Vec<_>>()
            .join(" ");
        let mut prs = rows(
            conn,
            "SELECT number,base,state FROM pull_request WHERE work_unit_id=?
                                 ORDER BY number DESC LIMIT 4",
            [&id],
            |r| {
                let n: i64 = r.get(0)?;
                let base: String = r.get(1)?;
                let state: String = r.get(2)?;
                let mark = match state.as_str() {
                    "OPEN" => "○",
                    "MERGED" => "✓",
                    "CLOSED" => "✗",
                    _ => "?",
                };
                Ok(format!("#{n}{mark}{base}"))
            },
        )?;
        prs.reverse();
        items.push(cells([
            if g.worked && !closed { "●" } else { " " }.into(),
            nonempty(ticket.as_deref(), tr(en, "(티켓없음)", "(no ticket)")).into(),
            nonempty(status.as_deref(), "-").into(),
            ago(g.last, now, en),
            format!("wt{}", g.tiers.iter().map(|(_, n)| n).sum::<usize>()),
            tier_text,
            format!("{title}{tag_suffix}"),
            if prs.is_empty() {
                "-".into()
            } else {
                prs.join(" ")
            },
        ]));
    }
    Ok(section(
        if en {
            format!("Work (● live session) {count}")
        } else {
            format!("작업 (● 활성 세션) {count}")
        },
        items,
        en,
    ))
}

fn tags_label(names: &[String]) -> String {
    names
        .iter()
        .map(|name| format!("#{name}"))
        .collect::<Vec<_>>()
        .join(" ")
}

struct Handoff {
    state: String,
    recipient: String,
    acked: Option<f64>,
    created: f64,
}

fn handoff(conn: &Connection, id: &str) -> Result<Option<Handoff>> {
    Ok(conn
        .query_row(
            "SELECT state,to_value,state_ack_at,created_at FROM message
         WHERE id=? AND kind='handoff' AND to_type='session' AND to_value IS NOT NULL",
            [id],
            |r| {
                Ok(Handoff {
                    state: r.get(0)?,
                    recipient: r.get(1)?,
                    acked: r.get(2)?,
                    created: r.get(3)?,
                })
            },
        )
        .optional()?)
}

fn reply_note(
    conn: &Connection,
    owner: Option<&str>,
    handoff: Option<&str>,
    source: Option<&str>,
    note: Option<String>,
) -> Result<Option<String>> {
    if let Some(id) = handoff {
        return Ok(conn
            .query_row(
                "SELECT body FROM message WHERE kind='reply' AND reply_to=? AND sender=?
             ORDER BY created_at DESC,rowid DESC LIMIT 1",
                rusqlite::params![id, owner],
                |r| r.get(0),
            )
            .optional()?);
    }
    if let Some(id) = source {
        let sql = "SELECT body FROM message WHERE kind='reply' AND reply_to=?
                           AND (sender=? OR sender IN (SELECT session_id FROM spawned_session
                             UNION SELECT session_id FROM session_role WHERE role='dispatcher'))
                           ORDER BY created_at DESC,rowid DESC LIMIT 1";
        let reply = conn
            .query_row(sql, rusqlite::params![id, owner], |r| r.get(0))
            .optional()?;
        return Ok(reply.or(note));
    }
    Ok(note)
}

fn task_section(conn: &Connection, sessions: &[Session], now: f64, en: bool) -> Result<Section> {
    let quiet = setting(conn, "task_stale_min", 30.0)?.max(1.0) * 60.0;
    let idle = setting(conn, "lane_idle_after_sec", 30.0)?.max(0.0);
    let stuck = setting(conn, "lane_stuck_sec", 600.0)?.max(0.0);
    let mut groups: [Vec<(f64, i64, Item)>; 7] = Default::default();
    for (id, title, saved_owner, mut state, next, note, mut updated, mut done, handoff_id, source_id, manual_state) in rows(
        conn,
        "SELECT id,title,owner,state,next_step,note,updated_at,done_at,handoff_id,source_id,manual_state_at FROM task
         WHERE state IN ('working','review','waiting-user','waiting-session') OR done_at>=?",
        [now - 86400.0],
        |r| {
            Ok((
                r.get::<_, i64>(0)?,
                r.get::<_, String>(1)?,
                r.get::<_, Option<String>>(2)?,
                r.get::<_, String>(3)?,
                r.get::<_, Option<String>>(4)?,
                r.get::<_, Option<String>>(5)?,
                r.get::<_, f64>(6)?,
                r.get::<_, Option<f64>>(7)?,
                r.get::<_, Option<String>>(8)?,
                r.get::<_, Option<String>>(9)?,
                r.get::<_, Option<f64>>(10)?,
            ))
        },
    )? {
        let owner = saved_owner.as_deref().map(|owner| db::resolve_session(conn, owner)).transpose()?;
        let mut done_by: Option<f64> = None;
        if matches!(state.as_str(), "working"|"review"|"waiting-session"|"waiting-user") {
            if let (Some(id), Some(owner)) = (handoff_id.as_deref(), owner.as_deref()) {
                if let Some(handoff) = handoff(conn, id)? {
                    let finished = match handoff.state.as_str() {
                        "completed" => Some("done"), "failed"=>Some("failed"), "declined"=>Some("declined"), _=>None
                    };
                    if let Some(finished) = finished.filter(|_| !handoff.recipient.is_empty()) {
                        if db::resolve_session(conn, &handoff.recipient)? == owner {
                            if let Some(ack) = handoff.acked.filter(|ack| manual_state.is_none_or(|manual| *ack > manual)) {
                                state = finished.into();
                                done = Some(ack);
                                updated = updated.max(ack);
                            } else if handoff.acked.is_none() && manual_state.is_none()
                                && saved_owner.as_deref() != Some(owner) && state == "working" && updated == handoff.created {
                                done_by = conn.query_row(
                                    "SELECT acked_at FROM delivery WHERE message_id=? AND session_id=?
                                     AND delivered_at>=? AND acked_at>=delivered_at",
                                    rusqlite::params![id, owner, handoff.created], |r| r.get(0),
                                ).optional()?;
                                if done_by.is_some() { state = finished.into(); }
                            }
                        }
                    }
                }
            }
        }
        let note = reply_note(conn, owner.as_deref(), handoff_id.as_deref(), source_id.as_deref(), note)?;
        let session = owner
            .as_ref()
            .and_then(|id| sessions.iter().find(|s| s.id == *id));
        let mut rank = match state.as_str() {
            "waiting-user" => 0,
            "working" => 3,
            "review" => 4,
            "waiting-session" => 5,
            "done" | "failed" | "declined" => 6,
            _ => return delegate("unknown task state"),
        };
        if rank == 6 && done_by.or(done).is_none_or(|when| when < now - 86400.0) {
            continue;
        }
        let mut flag = String::new();
        if rank != 6 {
            if session.is_some_and(|s| {
                s.ended
                    || (s.agent != "codex" && s.pid.is_some_and(|p| p != 0) && !db::alive(s.pid))
            }) {
                rank = 1;
                flag = tr(en, "⚠ 세션 끝남", "⚠ session ended").into();
            } else if let Some((reason, since)) = session
                .and_then(|s| s.wait.as_ref())
                .filter(|(reason, _)| !reason.is_empty())
            {
                rank = 0;
                let label = match reason.as_str() {
                    "permission" => tr(en, "권한 확인", "permission"),
                    "question" => tr(en, "질문", "question"),
                    "ask-text" => tr(en, "질문 글", "question text"),
                    "ask-reply" => tr(en, "회신 질문", "question in reply"),
                    other => other,
                };
                let duration =
                    wait_duration(now - since.filter(|value| *value != 0.0).unwrap_or(now), en);
                flag = if en {
                    format!("{label} wait {duration}")
                } else {
                    format!("{label} 대기 {duration}")
                };
            } else {
                let last = updated.max(session.map_or(0.0, |s| s.seen));
                if now - last >= quiet {
                    let age = wait_duration(now - last, en);
                    flag = if en {
                        format!("⚠ quiet {age}")
                    } else {
                        format!("⚠ {age} 조용")
                    };
                }
                if rank == 3
                    && session.is_some_and(|s| {
                        s.start_turn.filter(|t| *t != 0.0).is_some_and(|start| {
                            !(start > s.end_turn.unwrap_or(0.0) && now - s.seen < stuck)
                                && now - s.end_turn.filter(|t| *t >= start).unwrap_or(s.seen)
                                    >= idle
                        })
                    })
                {
                    rank = 2;
                }
            }
        }
        let owner_display = owner
            .as_deref()
            .unwrap_or("-")
            .chars()
            .take(8)
            .collect::<String>();
        let owner_title = nonempty(session.and_then(|s| s.title.as_deref()), &owner_display);
        let names = rows(
            conn,
            "SELECT tag FROM task_tag WHERE task_id=? AND removed_at IS NULL ORDER BY tag",
            [id],
            |r| r.get::<_, String>(0),
        )?;
        let title = if names.is_empty() {
            title
        } else {
            format!("{title}  {}", tags_label(&names))
        };
        let mark = match state.as_str() {
            "done" => "✓ ",
            "failed" => "✗ ",
            "declined" => "– ",
            _ => "",
        };
        let mut item = cells([
            format!("{mark}#{id}"),
            title,
            display_fit(owner_title, 24),
            match (rank, done_by, done) {
                (6, Some(when), _) => {
                    let age = ago(when, now, en);
                    if en { format!("by {age}") } else { format!("{age}까지") }
                }
                (6, None, Some(when)) => ago(when, now, en),
                _ => ago(updated, now, en),
            },
            flag,
        ]);
        let note = note
            .as_deref()
            .and_then(|note| {
                py::splitlines(note)
                    .into_iter()
                    .map(py::strip)
                    .find(|line| !line.is_empty())
            })
            .unwrap_or("");
        let note = if note.chars().count() > 80 {
            note.chars().take(79).collect::<String>() + "…"
        } else {
            note.into()
        };
        item.sub = next
            .filter(|value| !value.is_empty())
            .map(|step| format!("{}{step}", tr(en, "다음: ", "next: ")))
            .or_else(|| {
                (!note.is_empty()).then(|| format!("{}{note}", tr(en, "회신: ", "reply: ")))
            })
            .map(|sub| sub.replace('\n', " "));
        groups[rank].push((done_by.unwrap_or(updated), id, item));
    }
    let count = groups[..6].iter().map(Vec::len).sum::<usize>();
    let labels = [
        tr(en, "선택 대기", "waiting"),
        tr(en, "세션 끝남 · 확인 필요", "session ended · check"),
        tr(en, "유휴", "idle"),
        tr(en, "진행 중", "running"),
        tr(en, "리뷰", "review"),
        tr(en, "다른 세션 대기", "waiting for session"),
        tr(en, "최근 완료", "recently finished"),
    ];
    let mut items = vec![];
    for (rank, (label, mut group)) in labels.into_iter().zip(groups).enumerate() {
        group.sort_by(|a, b| b.0.total_cmp(&a.0).then_with(|| b.1.cmp(&a.1)));
        if rank == 6 {
            group.truncate(5);
        }
        let size = group.len();
        for (i, (_, _, mut item)) in group.into_iter().enumerate() {
            if i == 0 {
                item.text = format!("{label} {size}  {}", item.text);
            }
            items.push(item);
        }
    }
    Ok(section(
        if en {
            format!("Requested tasks {count}")
        } else {
            format!("요청 할 일 {count}")
        },
        items,
        en,
    ))
}

fn event_section(conn: &Connection, root: &str, en: bool) -> Result<Section> {
    let sql="WITH recent AS (
        SELECT id,ts,work_unit_id,summary,kind,source,payload,
          kind IN ('jira_status_changed','pr_opened','pr_merged','pr_closed','pr_state_changed','worktree_removed','worktree_gc') AS changed
        FROM event_log WHERE source!='backfill' AND kind NOT LIKE 'health.v1.%' ORDER BY ts DESC,id DESC LIMIT 10)
        SELECT ts,work_unit_id,summary,kind,source,payload,changed FROM recent ORDER BY changed DESC,ts DESC,id DESC";
    let mut items = vec![];
    for (ts, unit, summary, kind, source, payload, changed) in rows(conn, sql, [], |r| {
        Ok((
            r.get::<_, f64>(0)?,
            r.get::<_, Option<String>>(1)?,
            r.get::<_, String>(2)?,
            r.get::<_, String>(3)?,
            r.get::<_, String>(4)?,
            r.get::<_, Option<String>>(5)?,
            r.get::<_, bool>(6)?,
        ))
    })? {
        let data = payload
            .and_then(|p| serde_json::from_str::<serde_json::Value>(&p).ok())
            .unwrap_or_default();
        let label = if source == "listen"
            || !data["approved_by"].is_null()
            || !data["decided_by"].is_null()
        {
            tr(en, "사용자", "User")
        } else if matches!(kind.as_str(), "user_run" | "operation_request") {
            tr(en, "에이전트", "Agent")
        } else if changed {
            tr(en, "변경", "Change")
        } else {
            tr(en, "시스템", "System")
        };
        let unit = nonempty(unit.as_deref(), "-");
        let unit = unit.strip_prefix("untracked:").unwrap_or(unit);
        items.push(cells([
            label.into(),
            summary,
            unit.strip_prefix(root).unwrap_or(unit).into(),
            local_date(ts)?,
        ]));
    }
    Ok(section(
        tr(en, "최근 이벤트", "Recent events").into(),
        items,
        en,
    ))
}

fn local_date(ts: f64) -> Result<String> {
    if !ts.is_finite() || ts.abs() >= libc::time_t::MAX as f64 {
        return delegate("event timestamp out of range");
    }
    let ts = ts.floor() as libc::time_t;
    let mut tm = std::mem::MaybeUninit::<libc::tm>::uninit();
    // SAFETY: localtime_r initializes the caller-owned tm when it returns non-null.
    let date = unsafe {
        if libc::localtime_r(&ts, tm.as_mut_ptr()).is_null() {
            return delegate("invalid event timestamp");
        }
        tm.assume_init()
    };
    Ok(format!(
        "{:02}-{:02} {:02}:{:02}",
        date.tm_mon + 1,
        date.tm_mday,
        date.tm_hour,
        date.tm_min
    ))
}

pub(super) fn run(root: &str, cols: usize) -> Result<String> {
    let mut conn = Connection::open_with_flags(
        db::db_path(),
        OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_NO_MUTEX,
    )?;
    conn.busy_timeout(Duration::from_secs(3))?;
    let tx = conn.transaction()?;
    let version: i64 = tx.query_row("PRAGMA user_version", [], |r| r.get(0))?;
    if db::SCHEMA_VERSION.and_then(|v| v.parse().ok()) != Some(version) {
        return delegate("build with the schema version of the initialized database");
    }
    let en = text::is_en(Some(&tx));
    let root = if root.is_empty() {
        db::work_root()
    } else {
        py::expanduser(root)
    };
    let root = format!("{}/", root.trim_end_matches('/'));
    let now = now();
    let all = sessions(&tx)?;
    let (groups, paths) = worktrees(&tx, &all)?;
    let mut tags = HashMap::<String, Vec<String>>::new();
    for (id,name) in rows(&tx,
         "SELECT g.work_unit_id,g.tag FROM work_tag g WHERE g.removed_at IS NULL AND NOT EXISTS
          (SELECT 1 FROM worktree w WHERE 'untracked:' || w.path=g.work_unit_id AND w.work_unit_id<>g.work_unit_id)
          ORDER BY g.tag",[],|r|Ok((r.get::<_,String>(0)?,r.get::<_,String>(1)?)))? {
        tags.entry(id).or_default().push(name);
    }
    let sections = [
        task_section(&tx, &all, now, en)?,
        session_section(&all, &tags, &paths, &root, now, en),
        work_section(&tx, &groups, &tags, &root, now, en)?,
        event_section(&tx, &root, en)?,
    ];
    Ok(render(&sections, cols, wide::width))
}
